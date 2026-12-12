#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Noon Egypt Deals Radar
Scans noon.com/egypt-en category pages and alerts a Telegram bot on products
discounted at or above the threshold for their section.

How it reads noon: noon refuses plain `requests` from a server (read timeout)
and resets its own /_vs/ JSON API from a server IP, but the category HTML
answers curl_cffi impersonating Chrome. So every page is fetched with
curl_cffi and the product cards are parsed out of the HTML. No account, no
cookies, no card.

The watch list is SECTIONS below: each section carries its own threshold, and
every section lists the noon category pages it reads. Changing a threshold is
one number in one place.

State lives in sent_noon.json (committed back by the workflow). A per-category
page cursor also lives there, so each round continues deeper into a category
instead of re-reading the same first pages.

Env:
  NOON_TELEGRAM_TOKEN       (required to send) bot token for the noon bot
  NOON_CHAT_ID              comma-separated chat ids (channel + owner chats)
  NOON_OWNER_CHAT_ID        optional; end-of-round summary goes here only
  NOON_MIN_DEVICES          default 30
  NOON_MIN_SNEAKERS         default 50
  NOON_MIN_GROCERY          default 40
  NOON_MIN_CLOTHES          default 50
  NOON_MIN_HOME             default 30
  PAGES_PER_CATEGORY        default 6 (50 products per page)
  MESSAGE_PAUSE             default 3.5 seconds between alerts (Telegram flood limit)
  MAX_RUN_SECONDS           default 780 (scan budget only; sending never stops early)
  NOON_CATEGORIES           optional "label=path,label=path" override
  DRY_RUN                   "1" prints what it would send, sends nothing
"""

import html as htmlmod
import json
import os
import random
import re
import sys
import time
import urllib.parse

try:
    from curl_cffi import requests as cf
except Exception:  # pragma: no cover - the workflow installs it
    print("curl_cffi is missing; install requirements-noon.txt")
    raise

TELEGRAM_TOKEN = (os.environ.get("NOON_TELEGRAM_TOKEN")
                  or os.environ.get("TELEGRAM_TOKEN") or "").strip()
CHAT_ID = (os.environ.get("NOON_CHAT_ID") or os.environ.get("CHAT_ID") or "").strip()
OWNER_CHAT_ID = (os.environ.get("NOON_OWNER_CHAT_ID") or "").strip()
PAGES_PER_CATEGORY = int((os.environ.get("PAGES_PER_CATEGORY") or "3").strip())
MESSAGE_PAUSE = float((os.environ.get("MESSAGE_PAUSE") or "3.5").strip())
# Request volume is what got the runner blocked: keep pages few and pauses real.
PAGE_PAUSE = float((os.environ.get("NOON_PAGE_PAUSE") or "3.0").strip())
COOLDOWN_403 = int((os.environ.get("NOON_403_COOLDOWN") or "120").strip())
# Clothes flood the round. His rule for that section alone: the discount must
# be strictly above CLOTHES_MIN_DISCOUNT and the price under CLOTHES_MAX_PRICE.
CLOTHES_MIN_DISCOUNT = int((os.environ.get("NOON_CLOTHES_MIN") or "60").strip())
CLOTHES_MAX_PRICE = float((os.environ.get("NOON_CLOTHES_MAX_PRICE") or "500").strip())
# If this many sections in a row come back blocked, noon is refusing the whole
# address and the round stops instead of retrying every remaining section.
BLOCK_STREAK_STOP = int((os.environ.get("NOON_BLOCK_STREAK_STOP") or "4").strip())
MAX_RUN_SECONDS = int((os.environ.get("MAX_RUN_SECONDS") or "780").strip())
DRY_RUN = (os.environ.get("DRY_RUN") or "").strip() == "1"

START_TS = time.time()
STATE_FILE = "sent_noon.json"
OUT_DIR = "out"
BASE = "https://www.noon.com"
STATE_TTL_DAYS = 7
SENT_TTL_DAYS = 30            # an offer sent once is not sent again for this long
SENT_MAX = 25000              # hard cap on stored offers; oldest dropped first
SENT_PRICE_EPS = 0.01         # a price must really drop to count as a new offer
CAPTION_NAME_MAX = 180
# Flood accounting: every 429 and the retry_after we waited are counted, so the
# round summary and the committed state can show how hard Telegram pushed back.
FLOOD = {"count": 0, "seconds": 0, "worst": 0}


def env_int(name, default):
    try:
        return int((os.environ.get(name) or str(default)).strip())
    except Exception:
        return int(default)


# His buckets, his numbers. Each section: (section label, threshold, categories)
# and each category: (label, noon path). Every path was opened live and returned
# 50 product cards on page 1.
SECTIONS = [
    ("الأجهزة", env_int("NOON_MIN_DEVICES", 30), [
        ("موبايلات", "/egypt-en/electronics-and-mobiles/mobiles-and-tablets/"),
        ("لابتوبات", "/egypt-en/electronics-and-mobiles/computers-and-accessories/computers-new/laptops/"),
        ("لابتوبات جيمنج", "/egypt-en/eg-gaming-laptops/"),
        ("شاشات كمبيوتر", "/egypt-en/electronics-and-mobiles/computers-and-accessories/computer-accessories/monitor-accessories/monitors-17248/"),
        ("كاميرات", "/egypt-en/electronics-and-mobiles/camera-and-photo-16165/digital-cameras/"),
        ("تابلت", "/egypt-en/electronics-and-mobiles/tablets-and-accessories/"),
        ("تلفزيونات", "/egypt-en/electronics-and-mobiles/television-and-video/televisions/"),
        ("سماعات", "/egypt-en/electronics-and-mobiles/portable-audio-and-video/headphones-24056/"),
        ("ساعات ذكية", "/egypt-en/electronics-and-mobiles/wearable-technology/smart-watches-and-accessories/"),
    ]),
    # Appliances are their own section so the device family can never crowd the
    # summary into one line, and so both get scanned before anything else.
    ("أجهزة البيت والمطبخ", env_int("NOON_MIN_HOME", 30), [
        ("تلاجات", "/egypt-en/home-and-kitchen/home-appliances-31235/large-appliances/refrigerators-and-freezers/"),
        ("غسالات", "/egypt-en/home-and-kitchen/home-appliances-31235/large-appliances/washers-and-dryers/washers-25368/"),
        ("تكييفات", "/egypt-en/home-and-kitchen/home-appliances-31235/large-appliances/heating-cooling-and-air-quality/air-conditioners/"),
        ("غسالات أطباق", "/egypt-en/home-and-kitchen/home-appliances-31235/large-appliances/dishwashers/"),
        ("مراوح", "/egypt-en/home-and-kitchen/home-appliances-31235/large-appliances/heating-cooling-and-air-quality/household-fans/"),
        ("منقيات هواء", "/egypt-en/home-and-kitchen/home-appliances-31235/large-appliances/heating-cooling-and-air-quality/air-purifiers/"),
        ("ميكروويف", "/egypt-en/home-and-kitchen/home-appliances-31235/small-appliances/ovens-and-toasters/solo-microwave-oven/"),
        ("أفران وتوستر", "/egypt-en/home-and-kitchen/home-appliances-31235/small-appliances/ovens-and-toasters/"),
        ("قلايات هوائية", "/egypt-en/home-and-kitchen/home-appliances-31235/small-appliances/fryers/air-fryers/"),
        ("غلايات", "/egypt-en/home-and-kitchen/home-appliances-31235/small-appliances/kettles/"),
        ("مكاوي", "/egypt-en/home-and-kitchen/home-appliances-31235/small-appliances/irons-and-steamers/"),
        ("مكانس كهربائية", "/egypt-en/home-and-kitchen/home-appliances-31235/small-appliances/vacuum-cleaners/"),
        ("طبخ كهربائي", "/egypt-en/home-and-kitchen/home-appliances-31235/small-appliances/electric-cookers/"),
        ("أجهزة مطبخ صغيرة", "/egypt-en/home-and-kitchen/home-appliances-31235/small-appliances/coffee-makers/"),
        ("خلاطات", "/egypt-en/home-and-kitchen/home-appliances-31235/small-appliances/blenders-appliance/"),
    ]),
    ("الكوتشيات", env_int("NOON_MIN_SNEAKERS", 50), [
        ("كوتشي رجالي", "/egypt-en/fashion/men-31225/shoes-17421/fashion-sneakers-20082/"),
        ("كوتشي حريمي", "/egypt-en/fashion/women-31229/shoes-16238/fashion-sneakers-24738/"),
        ("كوتشي أطفال", "/egypt-en/eg-kids-sneakers-fk/"),
    ]),
    ("المواد الغذائية", env_int("NOON_MIN_GROCERY", 40), [
        ("سوبر ماركت", "/egypt-en/grocery-store/"),
        ("ألبان وأجبان", "/egypt-en/grocery-store/dairy-cheese-and-eggs/"),
        ("شوكولاتة وحلويات", "/egypt-en/grocery-store/candy-and-chocolate-16889/"),
        ("مشروبات", "/egypt-en/grocery-store/beverages-16314/"),
        ("سناكس", "/egypt-en/grocery-store/snack-foods/"),
        ("فطار", "/egypt-en/grocery-store/breakfast-foods/"),
    ]),
    ("الملابس", env_int("NOON_MIN_CLOTHES", 60), [
        ("ترينديول", "/egypt-en/trendyol/"),
        ("ديفاكتو", "/egypt-en/defacto/"),
        ("ملابس رجالي", "/egypt-en/fashion/eg-fashion-men-cat/"),
        ("ملابس حريمي", "/egypt-en/fashion/eg-fashion-women-cat/"),
        ("ملابس أطفال", "/egypt-en/fashion/boys-31221/eg-kids-clothing/"),
    ]),
    ("مستلزمات البيت", env_int("NOON_MIN_HOME", 30), [
        ("أدوات مطبخ", "/egypt-en/home-and-kitchen/kitchen-and-dining/"),
        ("مفروشات", "/egypt-en/home-and-kitchen/bedding-16171/"),
        ("حمام", "/egypt-en/home-and-kitchen/bath-16182/"),
        ("مستلزمات منزل", "/egypt-en/home-and-kitchen/household-supplies/"),
    ]),
]


def plan():
    """Flatten SECTIONS into (section, threshold, label, path) work items."""
    raw = (os.environ.get("NOON_CATEGORIES") or "").strip()
    if raw:
        out = []
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            label, path = (part.split("=", 1) if "=" in part else (part, part))
            out.append(("تجربة", env_int("NOON_MIN_DEVICES", 30), label.strip(), path.strip()))
        return out
    return [(s, th, label, path) for s, th, cats in SECTIONS for label, path in cats]


# The scan stops at this share of the round's budget so the sends always get
# their time. A round that spent everything reading and sent nothing is the
# failure that cost the 7:00 round on 2026-12-12.
SCAN_SHARE = float((os.environ.get("SCAN_SHARE") or "0.55").strip())


def time_up(share=1.0):
    return (time.time() - START_TS) > MAX_RUN_SECONDS * share


def esc(s):
    return htmlmod.escape(s or "", quote=False)


def fmt(n):
    if n is None:
        return ""
    return f"{n:,.0f}" if float(n).is_integer() else f"{n:,.2f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------- reading noon

CARD_PRICE = re.compile(r'data-qa="plp-product-box-price".*?_amount_[^"]*">([\d,\.]+)<', re.S)
CARD_OLD = re.compile(r'_oldPrice_[^"]*"[^>]*>([\d,\.]+)<')
CARD_BADGE = re.compile(r'_discount_[^"]*"[^>]*>(\d+)%\s*Off')
CARD_HREF = re.compile(r'<a href="(/egypt-en/[^"]*?/p/)')
# The store name lives in the page's embedded product records, not on the card.
SELLER_ROW = re.compile(r'wishlist_data:\$R\[\d+\]=\{sku_cfg:"([^"]+)"')
CARD_NAME = re.compile(r'data-qa="productImagePLP_([^"]*)"')
CARD_IMG = re.compile(r'https://f\.nooncdn\.com/p/pzsku/[^"\s]+?\.jpg\?width=800')
CARD_ALT = re.compile(r'alt="([^"]+?) - Image 1"')


def num(s):
    try:
        return float(str(s).replace(",", ""))
    except Exception:
        return None


def seller_map(page_html):
    """sku -> store name, read from the page's own embedded product records.

    The product card markup carries no seller, and the delivery badge is not a
    seller, so the store name comes from the product data the page embeds. A
    product that is not in here has no seller we can read, and the caller
    treats that as not-noon.
    """
    out = {}
    for m in SELLER_ROW.finditer(page_html):
        sku = m.group(1)
        j = page_html.find('store_name:"', m.end())
        if j < 0 or j - m.end() > 6000:
            continue
        start = j + len('store_name:"')
        end = page_html.find('"', start)
        if end < 0:
            continue
        out.setdefault(sku, page_html[start:end])
    return out


def noon_sold(it):
    """True only when the listing names noon itself as the store."""
    return (it.get("seller") or "").strip().lower() == "noon"


def parse_cards(page_html):
    """Every product card on a category page: name, price, was-price, link."""
    items = []
    sellers = seller_map(page_html)
    for chunk in page_html.split('data-qa="plp-product-box"')[1:]:
        href_m = CARD_HREF.search(chunk)
        if not href_m:
            continue
        href = href_m.group(1)
        price_m = CARD_PRICE.search(chunk)
        price = num(price_m.group(1)) if price_m else None
        if not price:
            continue
        old_m = CARD_OLD.search(chunk)
        old = num(old_m.group(1)) if old_m else None
        badge = CARD_BADGE.search(chunk)
        sku_m = re.search(r"/(N[0-9A-Z]+)/p/", href)
        sku = sku_m.group(1) if sku_m else href.rstrip("/").split("/")[-2]
        name_m = CARD_NAME.search(chunk)
        name = htmlmod.unescape(name_m.group(1)) if name_m else None
        if not name:
            alt_m = CARD_ALT.search(chunk)
            name = htmlmod.unescape(alt_m.group(1)) if alt_m else sku
        img_m = CARD_IMG.search(chunk)
        if old and old > price:
            discount = int(round((1 - price / old) * 100))
        else:
            old = None
            discount = 0
        # The card's own badge is only a cross-check; the two prices are the truth.
        if badge and not old:
            discount = int(badge.group(1))
        items.append({
            "sku": sku,
            "name": " ".join((name or "").split()),
            "href": href,
            "price": price,
            "old": old,
            "discount": discount,
            "img": img_m.group(0) if img_m else None,
            "seller": sellers.get(sku, ""),
        })
    return items


class Blocked(Exception):
    pass


THROTTLED = {"hit": False, "first_403": True}


def fetch(session, url, attempts=2):
    """One page.

    A 403 or 429 is noon throttling this IP, not a dead page. The first 403 of
    a round gets one short pause and one retry; every later 403 drops the whole
    section for this round instead of burning another 45 seconds on it, which
    is what turned a throttled round into a 50-second-per-page crawl.
    """
    last = None
    for i in range(attempts):
        try:
            r = session.get(url, timeout=20)
            if r.status_code == 200:
                return r.text
            last = f"http {r.status_code}"
            if r.status_code in (403, 429):
                THROTTLED["hit"] = True
                if THROTTLED["first_403"]:
                    THROTTLED["first_403"] = False
                    print(f"[cooldown] 403 from noon; waiting {COOLDOWN_403}s "
                          f"before one retry")
                    time.sleep(COOLDOWN_403)
                    continue
                break
            if r.status_code in (500, 502, 503, 504):
                time.sleep(3 * (i + 1))
                continue
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:120]}"
            time.sleep(2 * (i + 1))
    raise Blocked(str(last))


def scan_category(session, label, path, start_page):
    """Walk pages from the stored cursor; return items, pages walked, next cursor."""
    items = []
    pages = 0
    page = start_page
    stop = ""
    seen_here = set()
    last_first = None
    wrapped = False
    while pages < PAGES_PER_CATEGORY:
        if time_up(SCAN_SHARE):
            stop = "الوقت خلص"
            break
        text = fetch(session, f"{BASE}{path}?page={page}")
        cards = parse_cards(text)
        if not cards:
            # noon sometimes answers a real page with its landing page instead,
            # which looks exactly like the end of a category. Ask again twice
            # before believing it, so a soft throttle cannot silently drop a
            # whole section from the round.
            for _ in range(2):
                time.sleep(3)
                text = fetch(session, f"{BASE}{path}?page={page}")
                cards = parse_cards(text)
                if cards:
                    break
        if not cards:
            # A page past the end of a category comes back as a landing page
            # with no cards. If the stored cursor is already past the end the
            # category would come back empty every round, so start it over from
            # the top instead and wrap the cursor.
            if pages == 0 and start_page != 1 and not wrapped:
                page = 1
                wrapped = True
                continue
            if pages == 0:
                raise Blocked(f"no cards on page {page} ({len(text)} bytes)")
            stop = "لفة كاملة"
            page = 1
            break
        if cards[0]["sku"] == last_first:
            # noon stops at 50 pages per category and repeats the last one.
            stop = "لفة كاملة"
            page = 1
            break
        last_first = cards[0]["sku"]
        for it in cards:
            if it["sku"] in seen_here:
                continue
            seen_here.add(it["sku"])
            it["label"] = label
            items.append(it)
        pages += 1
        page += 1
        if page > 50:
            stop = "لفة كاملة"
            page = 1
            break
        time.sleep(PAGE_PAUSE)
    return items, pages, page, stop


# ------------------------------------------------------------------- telegram

SEND_RECEIPTS = []
LAST_ERR = ""


def _tg(method, payload, attempts=4):
    """One Telegram call, retrying the flood wait the API asks for."""
    global LAST_ERR
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    for i in range(attempts):
        try:
            r = cf.post(url, json=payload, timeout=30)
            if r.status_code == 200:
                try:
                    return True, (r.json() or {}).get("result", {}).get("message_id")
                except Exception:
                    return True, None
            LAST_ERR = f"{method} http {r.status_code} {r.text[:200]}"
            if r.status_code == 429:
                try:
                    wait = int((r.json() or {}).get("parameters", {}).get("retry_after") or 20)
                except Exception:
                    wait = 20
                FLOOD["count"] += 1
                FLOOD["seconds"] += wait
                FLOOD["worst"] = max(FLOOD["worst"], wait)
                print(f"[flood] 429 on {method}; waiting retry_after {wait}s")
                time.sleep(wait)
                continue
            if r.status_code >= 500:
                time.sleep(5 * (i + 1))
                continue
            return False, LAST_ERR
        except Exception as e:
            LAST_ERR = f"{method} exc {type(e).__name__} {str(e)[:100]}"
            time.sleep(3 * (i + 1))
    return False, LAST_ERR


def tg_send_photo(photo, caption, ids):
    ok_any = False
    for cid in ids:
        ok, mid = _tg("sendPhoto", {"chat_id": cid, "photo": photo,
                                    "caption": caption, "parse_mode": "HTML"})
        SEND_RECEIPTS.append({"chat": cid[-4:], "photo": True, "ok": ok,
                              "message_id": mid, "ts": int(time.time())})
        ok_any = ok_any or ok
    return ok_any


def tg_send(text, ids):
    ok_any = False
    for cid in ids:
        ok, mid = _tg("sendMessage", {"chat_id": cid, "text": text,
                                      "parse_mode": "HTML",
                                      "disable_web_page_preview": False})
        SEND_RECEIPTS.append({"chat": cid[-4:], "ok": ok, "message_id": mid,
                              "ts": int(time.time())})
        ok_any = ok_any or ok
    return ok_any


def chat_ids(owners_only=False):
    raw = OWNER_CHAT_ID if (owners_only and OWNER_CHAT_ID) else CHAT_ID
    return [c.strip() for c in (raw or "").split(",") if c.strip()]


def alert_message(it):
    link = urllib.parse.urljoin(BASE, it["href"].split("?")[0])
    name = it["name"] or ""
    if len(name) > CAPTION_NAME_MAX:
        name = name[:CAPTION_NAME_MAX - 1].rstrip() + "…"
    return (
        f"🛒 <b>خصم {it['discount']}% في نون</b>\n"
        f"{esc(name)}\n"
        f"💰 <b>{fmt(it['price'])} جنيه</b>"
        + (f" بدل <s>{fmt(it['old'])}</s>" if it["old"] else "")
        + f"\n🏷 القسم: <b>{esc(it['label'])}</b> — {esc(it['section'])}"
        + f"\n🔗 {link}"
    )


# ---------------------------------------------------------------------- state

def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    cutoff = time.time() - STATE_TTL_DAYS * 86400
    out = {}
    for k, v in state.items():
        if k.startswith("__"):
            out[k] = v
        elif isinstance(v, dict) and float(v.get("ts") or 0) > cutoff:
            out[k] = v
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


def sent_load(state):
    """{sku: (price it was sent at, when)} for every offer already sent."""
    out = {}
    for k, v in (state.get("__sent__") or {}).items():
        try:
            if isinstance(v, list) and len(v) == 2:
                out[k] = (float(v[0]), float(v[1]))
        except Exception:
            continue
    return out


def sent_names_load(state):
    """{normalised name: (price it was sent at, when)}.

    noon lists the same product under more than one listing id, with the same
    name and the same price, so the id key alone lets it through again. This
    second key closes that.
    """
    out = {}
    for k, v in (state.get("__sent_names__") or {}).items():
        try:
            if isinstance(v, list) and len(v) == 2:
                out[k] = (float(v[0]), float(v[1]))
        except Exception:
            continue
    return out


def sent_prune(sent):
    """Bound the store so the state file cannot grow forever: drop entries
    older than SENT_TTL_DAYS, then the oldest beyond SENT_MAX."""
    cutoff = time.time() - SENT_TTL_DAYS * 86400
    items = [(k, v) for k, v in sent.items() if v[1] >= cutoff]
    if len(items) > SENT_MAX:
        items.sort(key=lambda kv: -kv[1][1])
        items = items[:SENT_MAX]
    return {k: [round(v[0], 2), int(v[1])] for k, v in items}


def norm_name(name):
    """A product name reduced to what makes two listings the same product."""
    return re.sub(r"[^0-9a-z\u0600-\u06ff]+", " ", (name or "").lower()).strip()


# ----------------------------------------------------------------------- scan

def main():
    work = plan()
    # Devices and appliances first, then everything else shuffled. They are the
    # sections he cares about most and the ones noon throttles first, so they
    # must not be left to whatever the shuffle happens to reach before the
    # scan budget runs out.
    device_sections = ("الأجهزة", "أجهزة البيت والمطبخ")
    first = [w for w in work if w[0] in device_sections]
    rest = [w for w in work if w[0] not in device_sections]
    random.shuffle(first)
    random.shuffle(rest)
    work = first + rest
    state = load_state()
    cursors = dict(state.get("__cursor__") or {})
    stats = {
        "scanned": 0, "offers": 0, "alerts": 0, "skipped": 0, "backlog": 0,
        "top": 0, "fails": [], "pages": 0, "stopped": {}, "blocked": [],
        "third_party": 0, "clothes_dropped": 0, "sent_per_section": {},
        "per_category": {}, "per_section": {},
        "bands": {"30-39": 0, "40-49": 0, "50-59": 0, "60-69": 0, "70+": 0},
        "send_seconds": 0, "first_send_s": 0, "error": "",
        "flood": {"count": 0, "seconds": 0, "worst": 0},
    }
    session = cf.Session(impersonate="chrome")
    session.headers.update({"accept-language": "en-EG,en;q=0.9"})
    seen_skus = set()
    deals = {}

    # ---- each section is scanned and its offers sent before the next section
    # is touched, so messages start going out seconds into the round instead of
    # after all 28 sections are read.
    sent = sent_load(state)
    sent_names = sent_names_load(state)
    send_start = [time.time()]
    first_send = [0]

    def send_offers(batch):
        """Send one section's offers right away, deepest discount first."""
        batch.sort(key=lambda x: (-x["discount"], x["price"], norm_name(x["name"])))
        for it in batch:
            prev = sent.get(it["sku"])
            if prev and it["price"] >= prev[0] - SENT_PRICE_EPS:
                # Already went out at this price or lower: never send it again.
                stats["skipped"] = stats.get("skipped", 0) + 1
                continue
            nkey = norm_name(it["name"])
            prev_name = sent_names.get(nkey)
            if prev_name and it["price"] >= prev_name[0] - SENT_PRICE_EPS:
                # Same product, new listing id, same or higher price.
                stats["skipped"] = stats.get("skipped", 0) + 1
                continue
            msg = alert_message(it)
            if DRY_RUN:
                print("---- would send ----")
                print(msg)
                stats["alerts"] = stats.get("alerts", 0) + 1
                continue
            ok = False
            try:
                if it.get("img"):
                    ok = tg_send_photo(it["img"], msg, chat_ids())
                if not ok:
                    ok = tg_send(msg, chat_ids())
            except Exception as e:
                ok = False
                print(f"[fail] {it['sku']} send raised {type(e).__name__}: {e}")
            if ok:
                stats["alerts"] = stats.get("alerts", 0) + 1
                sec_name = it.get("section") or ""
                sps = stats.setdefault("sent_per_section", {})
                sps[sec_name] = sps.get(sec_name, 0) + 1
                sent[it["sku"]] = (it["price"], time.time())
                sent_names[nkey] = (it["price"], time.time())
                # Persist every few sends: a crash or kill mid-send must not
                # lose the record of what already went out.
                if stats["alerts"] % 10 == 0:
                    state["__cursor__"] = cursors
                    state["__sent__"] = sent_prune(sent)
                    state["__sent_names__"] = sent_prune(sent_names)
                    save_state(state)
                if not first_send[0]:
                    first_send[0] = int(time.time() - START_TS)
                    print(f"[first] first offer sent {first_send[0]}s into the round")
                print(f"[sent] #{stats['alerts']} {it['sku']} {it['discount']}% "
                      f"{it['price']} {it['label']}")
            else:
                stats["fails"].append(f"{it['sku']} ({' '.join((LAST_ERR or '').split())[:100]})")
                print(f"[fail] {it['sku']} {LAST_ERR}")
            if stats["alerts"] % 25 == 0:
                el = max(1.0, time.time() - send_start[0])
                print(f"[pace] {stats['alerts']} offers in {int(el)}s "
                      f"({stats['alerts'] * 60.0 / el:.1f}/min), "
                      f"429s {FLOOD['count']}, flood wait {FLOOD['seconds']}s")
            time.sleep(MESSAGE_PAUSE)

    blocks_in_a_row = 0
    try:
        for section, threshold, label, path in work:
            if time_up(SCAN_SHARE):
                stats["stopped"]["__round__"] = "وقت القراءة خلص"
                break
            start_page = int(cursors.get(path) or 1)
            try:
                items, pages, next_page, stop = scan_category(session, label, path, start_page)
            except Blocked as e:
                stats["blocked"].append(f"{label}: {str(e)[:120]}")
                blocks_in_a_row += 1
                print(f"[blocked] {label}: {e} (streak {blocks_in_a_row})")
                if blocks_in_a_row >= BLOCK_STREAK_STOP:
                    # noon is refusing this address outright: stop asking.
                    stats["stopped"]["__blocked__"] = (
                        f"وقفت بعد {blocks_in_a_row} أقسام محجوبة ورا بعض")
                    print(f"[stop] {blocks_in_a_row} blocked sections in a row; "
                          f"stopping the round")
                    break
                # Start this category from the top next round: a block here is not
                # a reason to keep coming back to the same page forever.
                cursors[path] = 1
                # Back off before the next section: if this is throttling, the next
                # request should not land in the same second.
                time.sleep(20)
                continue
            stats["pages"] += pages
            cursors[path] = next_page
            if stop:
                stats["stopped"][label] = stop
            blocks_in_a_row = 0
            stats["scanned"] += len(items)
            sec = stats["per_section"].setdefault(section, {"threshold": threshold,
                                                            "products": 0, "offers": 0})
            sec["products"] += len(items)
            cat = stats["per_category"].setdefault(label, {"section": section, "pages": 0,
                                                           "products": 0, "offers": 0})
            cat["pages"] += pages
            cat["products"] += len(items)
            print(f"[scan] {section} / {label}: {pages} pages, {len(items)} products, "
                  f"next page {next_page}")

            batch = []
            for it in items:
                if it["sku"] in seen_skus:
                    continue
                seen_skus.add(it["sku"])
                it["section"] = section
                d = it["discount"]
                if d >= 30:
                    band = ("70+" if d >= 70 else "60-69" if d >= 60 else
                            "50-59" if d >= 50 else "40-49" if d >= 40 else "30-39")
                    stats["bands"][band] += 1
                if d < threshold or not it["price"] or it["price"] <= 0:
                    continue
                if it["old"] and it["old"] < it["price"] * 1.02:
                    continue
                if d > 95:          # a broken listing, not a deal
                    continue
                if not noon_sold(it):
                    # Third-party seller: he only wants noon's own stock.
                    stats["third_party"] = stats.get("third_party", 0) + 1
                    continue
                if section == "الملابس" and not (d > CLOTHES_MIN_DISCOUNT
                                                 and it["price"] < CLOTHES_MAX_PRICE):
                    # His clothes rule: deep discount and a small price, both.
                    stats["clothes_dropped"] = stats.get("clothes_dropped", 0) + 1
                    continue
                deals[it["sku"]] = it
                sec["offers"] += 1
                cat["offers"] += 1
                batch.append(it)
            stats["offers"] = len(deals)
            send_offers(batch)
            # Persist after every section: if this round dies mid-way, the repeat
            # store and the cursors still match what actually went out.
            state["__cursor__"] = cursors
            state["__sent__"] = sent_prune(sent)
            state["__sent_names__"] = sent_prune(sent_names)
            save_state(state)

    except Exception as e:
        stats["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        print(f"[crash] {stats['error']}")

    stats["send_seconds"] = int(time.time() - send_start[0])
    stats["flood"] = dict(FLOOD)
    stats["first_send_s"] = first_send[0]

    # ---- state: the cursors plus this round's numbers. Per-SKU history is gone:
    # every offer goes out every round now, so there is nothing to dedupe.
    now = time.time()
    state["__cursor__"] = cursors
    state["__sent__"] = sent_prune(sent)
    state["__sent_names__"] = sent_prune(sent_names)
    stats["top"] = max([it["discount"] for it in deals.values()] or [0])
    stats["seconds"] = int(time.time() - START_TS)
    state["__last_stats__"] = dict(stats, ts=int(now),
                                   run_id=(os.environ.get("GITHUB_RUN_ID") or "").strip())
    save_state(state)
    try:
        os.makedirs(OUT_DIR, exist_ok=True)
        with open(f"{OUT_DIR}/noon_round.json", "w", encoding="utf-8") as f:
            json.dump({"stats": stats, "deals": list(deals.values())[:500]},
                      f, ensure_ascii=False, indent=1)
    except Exception as e:
        print("round file write failed", e)

    if stats["scanned"] == 0:
        # A green run that read nothing is worse than a red one: say it out loud
        # in his chat, and exit non-zero so the workflow shows red.
        blocked_n = len(stats["blocked"])
        msg = ("⚠️ جولة نون ما قرتش ولا صفحة\n"
               f"• نون رفضت الطلبات ({blocked_n} قسم محجوب)\n"
               + (f"• آخر خطأ: {esc(stats['error'])}\n" if stats.get("error") else "")
               + f"• الوقت: {stats['seconds']} ثانية")
        print(msg)
        for b in stats["blocked"][:5]:
            print("blocked:", b)
        if not DRY_RUN:
            owners = chat_ids(owners_only=True)
            if owners:
                tg_send(msg, owners)
        sys.exit(1)

    # A round that got through only a slice of the catalogue is not a healthy
    # round even though it exits clean. Say so in his own summary. The workflow
    # stays green on purpose: only the zero-page case goes red.
    cats_done = len(stats["per_category"])
    cats_total = sum(len(cats) for _, _, cats in SECTIONS)
    partial = []
    if any(str(k).startswith("__") for k in stats["stopped"]):
        partial.append("وقفت بسبب الحجب")
    if cats_done < 20:
        partial.append(f"اتقرا {cats_done} من {cats_total} قسم بس")
    partial_warn = ("⚠️ جولة ناقصة: " + " — ".join(partial) + "\n") if partial else ""

    sec_lines = [f"{esc(name)} {v['offers']} (من {v['products']})"
                 for name, v in stats["per_section"].items()]
    if stats["fails"]:
        send_line = f"⚠️ فشل إرسال {len(stats['fails'])}: " + ", ".join(stats["fails"][:3])
    elif stats["alerts"] == 0:
        send_line = "⚠️ مفيش عروض اتبعتت في الجولة دي"
    else:
        send_line = "الإرسال سليم ✅"
    stopped = [f"{esc(k)}: {esc(v)}" for k, v in stats["stopped"].items()
               if not k.startswith("__")]
    summary = (
        partial_warn + "🏁 انتهت جولة نون:\n"
        f"• المنتجات المفحوصة: {stats['scanned']} ({stats['pages']} صفحة، {len(stats['per_category'])} قسم)\n"
        f"• عروض فوق الحد: {stats['offers']} | مُرسل: {stats['alerts']}"
        + (f" | متخطي (اتبعت قبل كده): {stats['skipped']}" if stats.get("skipped") else "")
        + (f" | اتشال تاجر تالت: {stats['third_party']}" if stats.get("third_party") else "") + "\n"
        f"• أعلى خصم: {stats['top']}%\n"
        f"• {send_line}\n"
        + (f"• الإرسال: {stats['alerts']} رسالة في {stats['send_seconds']} ثانية"
           + (f"، مع {stats['flood']['count']} مرة فلود (انتظار {stats['flood']['seconds']} ثانية)"
              if (stats.get("flood") or {}).get("count") else "")
           + "\n" if not DRY_RUN else "")
        + (f"• أول رسالة بعد {stats['first_send_s']} ثانية من بداية الجولة\n"
           if stats.get("first_send_s") else "")
        + (f"• الأقسام: " + " | ".join(sec_lines) + "\n" if sec_lines else "")
        + (f"• الإرسال لكل قسم: "
           + " | ".join(f"{esc(k)} {v}" for k, v in stats["sent_per_section"].items()) + "\n"
           if stats.get("sent_per_section") else "")
        + (f"• اتشال من الملابس (خصم/سعر): {stats['clothes_dropped']}\n"
           if stats.get("clothes_dropped") else "")
        + (f"• وقفت عند: " + " | ".join(stopped) + "\n" if stopped else "")
        + (f"• ⚠️ أقسام ما اتقرتش: " + " | ".join(esc(b) for b in stats["blocked"]) + "\n"
           if stats["blocked"] else "")
        + (f"• ⚠️ الجولة وقعت: {esc(stats['error'])}\n" if stats.get("error") else "")
        + f"• الوقت: {stats['seconds']} ثانية"
    )
    print(summary)
    if DRY_RUN:
        return
    # The round summary never goes to the public channel: with no owner chat id
    # set it stays in the run log instead of being posted where everyone reads.
    owners = chat_ids(owners_only=True)
    if not owners:
        print("no NOON_OWNER_CHAT_ID set; summary printed only, not sent")
        return
    ok = tg_send(summary, owners)
    state["__last_send__"] = {"ts": int(time.time()), "alerts": stats["alerts"],
                              "summary_ok": bool(ok), "receipts": SEND_RECEIPTS[-30:]}
    save_state(state)


if __name__ == "__main__":
    main()
