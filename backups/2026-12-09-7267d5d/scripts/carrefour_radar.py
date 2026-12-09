#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Carrefour Egypt Deals Radar
Scans Carrefour Egypt (mafegy) promo + category pages with Playwright across
every delivery area that has online grocery (Alexandria, Cairo, Giza and the
North Coast - 8 zones, see AREAS), and alerts a Telegram bot on products
discounted >= MIN_DISCOUNT_PERCENT. Each alert names the area it was found in.
State is kept in sent_carrefour.json (committed back by the workflow).

Env:
  CARREFOUR_TELEGRAM_TOKEN  (required) bot token for the Carrefour bot
  CARREFOUR_CHAT_ID / NOW_CHAT_ID / CHAT_ID  comma-separated chat ids
  MIN_DISCOUNT_PERCENT      default 30
  MAX_RUN_SECONDS           default 900
  MAX_PAGES_PER_TARGET      default 3
"""

import os
import sys
import glob
import re
import json
import time
import urllib.parse
import requests

import tg_subs

TELEGRAM_TOKEN = (os.environ.get("CARREFOUR_TELEGRAM_TOKEN") or "").strip()
CHAT_ID = (
    os.environ.get("CARREFOUR_CHAT_ID")
    or os.environ.get("NOW_CHAT_ID")
    or os.environ.get("CHAT_ID")
    or ""
).strip()
# Owner chats only (no channel): the end-of-round summary goes here, offers do not.
OWNER_CHAT_ID = (os.environ.get("CARREFOUR_OWNER_CHAT_ID") or "").strip()

HEADED = (os.environ.get("HEADED") or "").strip() == "1"
MIN_DISCOUNT = int((os.environ.get("MIN_DISCOUNT_PERCENT") or "30").strip())
MAX_RUN_SECONDS = int((os.environ.get("MAX_RUN_SECONDS") or "900").strip())
MAX_PAGES = int((os.environ.get("MAX_PAGES_PER_TARGET") or "5").strip())
# A product whose send keeps failing is retried for this many rounds, then
# parked in the state with the count kept, so it cannot loop forever.
MAX_RETRIES = int((os.environ.get("MAX_SEND_RETRIES") or "3").strip())
# A product-page load per offer would eat the 900s round clock, so each group
# may look up at most OG_MAX og:image URLs; past that the offer goes as text.
OG_MAX = int((os.environ.get("OG_MAX_LOOKUPS") or "30").strip())
OG_LOOKUPS = {"used": 0, "skipped": 0}
REPEAT_DISCOUNT_JUMP = 5        # re-alert if discount grew by this many points
PRICE_DROP_ALERT = 0.15         # re-alert if price fell 15%+ since last alert
# A very deep discount is worth showing again every round it is found, the way
# Amazon Now treats its own high-discount band. Below this number the rule above
# stands: a bigger discount or a real price drop. Mohamed set it to 60 on
# 2026-12-09, the same band Amazon Now uses, after first saying 70.
REPEAT_HIGH_DISCOUNT_MIN = int((os.environ.get("REPEAT_HIGH_DISCOUNT_MIN") or "60").strip())
CACHE_TTL_DAYS = 7
STATE_FILE = "sent_carrefour.json"

BASE = "https://www.carrefouregypt.com"

# Priority sections (scanned first, alerts tagged with a star):
# cheese, dairy/milk, food in general, Nescafe, chocolate.
# The other sections are still scanned after these.
PRIORITY_TARGETS = [
    ("جبنة", "/mafegy/ar/search?keyword=%D8%AC%D8%A8%D9%86%D8%A9"),
    ("الألبان", "/mafegy/ar/n/c/clp_milk-dairy"),
    ("لبن", "/mafegy/ar/search?keyword=%D9%84%D8%A8%D9%86"),
    ("نسكافيه", "/mafegy/ar/search?keyword=%D9%86%D8%B3%D9%83%D8%A7%D9%81%D9%8A%D9%87"),
    ("شوكولاتة", "/mafegy/ar/search?keyword=%D8%B4%D9%88%D9%83%D9%88%D9%84%D8%A7%D8%AA%D8%A9"),
    ("السوبر ماركت (أطعمة)", "/mafegy/ar/n/c/clp_cooking-ingredients"),
    ("الأطعمة المجمدة", "/mafegy/ar/n/c/clp_FEGY6000000"),
]
PRIORITY_LABELS = {l for l, _ in PRIORITY_TARGETS}

REGULAR_TARGETS = [
    ("خصومات كبيرة", "/mafegy/ar/c/promo-big-discounts"),
    ("أفضل سعر", "/mafegy/ar/c/promo-best-price"),
    ("الأكثر طلبًا", "/mafegy/ar/c/promo-most-wanted"),
    ("ركن العروض", "/mafegy/ar/n/c/clp_promo-top-sellers"),
    ("المشروبات", "/mafegy/ar/n/c/clp_beverages-circular-icon"),
    ("سناكس", "/mafegy/ar/c/FEGY1740000"),
    ("مستلزمات الغسيل", "/mafegy/ar/n/c/clp_NFEGY3080000"),
    ("المناديل", "/mafegy/ar/n/c/clp_NFEGY3090000"),
    ("مستلزمات الأطفال", "/mafegy/ar/n/c/clp_FEGY1000000"),
]

# Full catalog: every top-level department, paged until it runs out.
# Each run resumes where the previous one stopped (cursor stored in the
# state file), so the whole catalog is covered over a few runs.
# Meat, poultry and fish departments (scanned in group 1 after the priority sections).
MEAT_TARGETS = [
    ("لحوم ودواجن", "/mafegy/ar/c/FEGY1670000"),
    ("سمك ومأكولات بحرية", "/mafegy/ar/c/FEGY1640000"),
    ("مقبلات لحوم", "/mafegy/ar/c/FEGY1620000"),
    ("لحوم ودواجن مجمدة", "/mafegy/ar/c/FEGY6050000"),
    ("سمك مجمد", "/mafegy/ar/c/FEGY6010100"),
]

# Extra staple categories beyond the five favourites: keyword pages, so they
# work the same way as the priority searches. Scanned by groups 2 and 3.
EXTRA_TARGETS = [
    ("زيت وسمنة", "/mafegy/ar/search?keyword=%D8%B2%D9%8A%D8%AA"),
    ("أرز ومكرونة", "/mafegy/ar/search?keyword=%D8%A3%D8%B1%D8%B2"),
    ("سكر", "/mafegy/ar/search?keyword=%D8%B3%D9%83%D8%B1"),
    ("قهوة وشاي", "/mafegy/ar/search?keyword=%D9%82%D9%87%D9%88%D8%A9"),
    ("مياه وعصير", "/mafegy/ar/search?keyword=%D9%85%D9%8A%D8%A7%D9%87"),
    ("تونة ومعلبات", "/mafegy/ar/search?keyword=%D8%AA%D9%88%D9%86%D8%A9"),
    ("بسكويت وحلويات", "/mafegy/ar/search?keyword=%D8%A8%D8%B3%D9%83%D9%88%D9%8A%D8%AA"),
    ("منظفات", "/mafegy/ar/search?keyword=%D9%85%D9%86%D8%B8%D9%81%D8%A7%D8%AA"),
]

CATALOG = [
    ("السوبر ماركت (كامل)", "/mafegy/ar/c/FEGY1700000"),
    ("أطعمة طازجة", "/mafegy/ar/c/FEGY1600000"),
    ("المخبوزات", "/mafegy/ar/c/FEGY1610000"),
    ("المشروبات (كامل)", "/mafegy/ar/c/FEGY1500000"),
    ("أغذية عضوية وحيوية", "/mafegy/ar/c/FEGY1200000"),
    ("مستلزمات الأطفال (كامل)", "/mafegy/ar/c/FEGY1000000"),
    ("أطعمة مجمدة (كامل)", "/mafegy/ar/c/FEGY6000000"),
    ("الجمال والعناية الشخصية", "/mafegy/ar/c/NFEGY2000000"),
    ("أدوات التنظيف المنزلية", "/mafegy/ar/c/NFEGY3000000"),
    ("منتجات المنزل والحدائق", "/mafegy/ar/c/NFEGY8000000"),
    ("الإلكترونيات والأجهزة المنزلية", "/mafegy/ar/c/NFEGY4000000"),
    ("موبيلات والكترونيات", "/mafegy/ar/c/NFEGY1200000"),
    ("ملابس وحقائب", "/mafegy/ar/c/NFEGY5000000"),
    ("ألعاب أطفال", "/mafegy/ar/c/NFEGY1400000"),
    ("أدوات مدرسية ومكتبية", "/mafegy/ar/c/NFEGY1300000"),
    ("منتجات ورقية", "/mafegy/ar/c/NFEGY9000000"),
]
# Parallel groups: 1 = priority + promo pages, 2-4 = full catalog by department.
GROUP = int((os.environ.get("GROUP") or "1").strip())
GROUP_CATALOG = {
    1: ["السوبر ماركت (كامل)", "المشروبات (كامل)"],
    2: ["أطعمة طازجة", "المخبوزات"],
    3: ["أغذية عضوية وحيوية", "أطعمة مجمدة (كامل)"],
    4: ["مستلزمات الأطفال (كامل)", "الجمال والعناية الشخصية"],
    5: ["أدوات التنظيف المنزلية", "منتجات ورقية"],
    6: ["منتجات المنزل والحدائق", "أدوات مدرسية ومكتبية"],
    7: ["الإلكترونيات والأجهزة المنزلية", "موبيلات والكترونيات"],
    8: ["ملابس وحقائب", "ألعاب أطفال"],
}
OUT_DIR = "out"

# Delivery areas. Carrefour's online grocery catalog and offers differ by
# delivery zone: the same promo page returned 55 products on the Alexandria
# zone, 88 on Cairo and 76 on Giza. The site works the zone codes (posInfo)
# out from the coordinates by itself, so an area only needs a name and a
# lat/long. Grocery delivery exists only where the site assigns a "food"
# zone - Alexandria (3 zones), Cairo (3), Giza (1) and the North Coast (1).
# Delta governorates (Dakahlia, Sharqia, Qalyubia, Beheira, Menoufia, Gharbia)
# and Sharm get a nonfood zone only and return an empty grocery page, so they
# are not listed.
AREAS = [
    {"name": "الإسكندرية", "cookie": "Alexandria Governorate, Egypt",
     "lat": "31.2455623", "lon": "29.9671317"},
    {"name": "سموحة", "cookie": "Alexandria Governorate, Egypt",
     "lat": "31.2100000", "lon": "29.9500000"},
    {"name": "برج العرب", "cookie": "Alexandria Governorate, Egypt",
     "lat": "30.9200000", "lon": "29.5400000"},
    {"name": "القاهرة", "cookie": "Cairo Governorate, Egypt",
     "lat": "30.0444000", "lon": "31.2357000"},
    {"name": "القاهرة الجديدة", "cookie": "Cairo Governorate, Egypt",
     "lat": "30.0300000", "lon": "31.4700000"},
    {"name": "المعادي", "cookie": "Cairo Governorate, Egypt",
     "lat": "29.9600000", "lon": "31.2500000"},
    {"name": "الجيزة", "cookie": "Giza Governorate, Egypt",
     "lat": "29.9285000", "lon": "30.9188000"},
    {"name": "الساحل الشمالي", "cookie": "Matrouh Governorate, Egypt",
     "lat": "30.8400000", "lon": "28.9500000"},
]
NUM_GROUPS = int((os.environ.get("NUM_GROUPS") or "4").strip())
# Each parallel group takes its own slice of the areas, so every area's
# priority and promo pages are scanned every round.
GROUP_AREAS = [a for i, a in enumerate(AREAS) if i % NUM_GROUPS == (GROUP - 1) % NUM_GROUPS] or AREAS[:1]
PRIORITY_PAGES = int((os.environ.get("PRIORITY_PAGES") or "8").strip())
MAX_CATALOG_PAGES = 400
EXTRA_PAGES = int((os.environ.get("EXTRA_PAGES") or "2").strip())
CURSOR_KEY = "__cursor__"

START_TS = time.time()
PAGES_WALKED = 0


def time_up():
    return (time.time() - START_TS) > MAX_RUN_SECONDS


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    cutoff = time.time() - CACHE_TTL_DAYS * 86400
    state = {k: v for k, v in state.items() if v.get("ts", 0) > cutoff}
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


LAST_ERR = ""


def tg_send_photo(photo, caption):
    """One offer per message, as a photo with the details in the caption."""
    global LAST_ERR
    if not TELEGRAM_TOKEN or not CHAT_ID:
        print("Telegram env missing; would send photo:", caption[:80])
        SEND_RECEIPTS.append({"chat": "env", "error": "token or chat id missing",
                              "ts": int(time.time())})
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    ok = True
    for cid in [c.strip() for c in CHAT_ID.split(",") if c.strip()]:
        try:
            r = requests.post(url, json={"chat_id": cid, "photo": photo,
                                         "caption": caption,
                                         "parse_mode": "HTML"}, timeout=25)
            if r.status_code != 200:
                ok = False
                LAST_ERR = f"photo http {r.status_code} {r.text[:120]}"
                SEND_RECEIPTS.append({"chat": cid[-3:], "photo": True,
                                      "error": LAST_ERR[:140],
                                      "ts": int(time.time())})
                print("Telegram photo error", r.status_code, r.text[:160])
            else:
                try:
                    mid = (r.json() or {}).get("result", {}).get("message_id")
                except Exception:
                    mid = None
                SEND_RECEIPTS.append({"chat": cid[-3:], "message_id": mid,
                                      "photo": True, "ts": int(time.time())})
        except Exception as e:
            ok = False
            LAST_ERR = f"photo exc {type(e).__name__} {str(e)[:100]}"
            SEND_RECEIPTS.append({"chat": cid[-3:], "photo": True,
                                  "error": LAST_ERR[:140], "ts": int(time.time())})
            print("Telegram photo exception", e)
    return ok


# Receipts for every Telegram call this run makes: the message id the API
# returns, or the error. Written into the state file so a delivery question can
# be answered from the repo instead of guessed at.
SEND_RECEIPTS = []


def tg_send(text, owners_only=False):
    global LAST_ERR
    if not TELEGRAM_TOKEN or not CHAT_ID:
        print("Telegram env missing; would send:", text[:120])
        SEND_RECEIPTS.append({"chat": "env", "error": "token or chat id missing",
                              "ts": int(time.time())})
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    ok = True
    ids = OWNER_CHAT_ID if (owners_only and OWNER_CHAT_ID) else CHAT_ID
    for cid in [c.strip() for c in ids.split(",") if c.strip()]:
        try:
            r = requests.post(url, json={
                "chat_id": cid,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
            }, timeout=15)
            if r.status_code != 200:
                ok = False
                LAST_ERR = f"text http {r.status_code} {r.text[:120]}"
                SEND_RECEIPTS.append({"chat": cid[-3:], "error": LAST_ERR[:140],
                                      "ts": int(time.time())})
                print("Telegram error", r.status_code, r.text[:200])
            else:
                try:
                    mid = (r.json() or {}).get("result", {}).get("message_id")
                except Exception:
                    mid = None
                SEND_RECEIPTS.append({"chat": cid[-3:], "message_id": mid,
                                      "ts": int(time.time())})
        except Exception as e:
            ok = False
            LAST_ERR = f"text exc {type(e).__name__} {str(e)[:100]}"
            SEND_RECEIPTS.append({"chat": cid[-3:], "error": LAST_ERR[:140],
                                  "ts": int(time.time())})
            print("Telegram exception", e)
    return ok


CARD_JS = r"""
() => {
  const seen = new Set();
  const out = [];
  for (const a of document.querySelectorAll('a[href*="/p/"]')) {
    const m = (a.getAttribute('href') || '').match(/\/p\/(\d+)/);
    if (!m || seen.has(m[1])) continue;
    seen.add(m[1]);
    let card = a;
    for (let i = 0; i < 10 && card.parentElement; i++) {
      card = card.parentElement;
      if (/OFF|EGP/.test(card.innerText) && card.innerText.length < 800) break;
    }
    const txt = card.innerText || '';
    const name = (a.innerText || '').trim();
    const off = (txt.match(/(\d+)%\s*OFF/) || [])[1];
    const nums = [...txt.matchAll(/(\d[\d,]*\.\d{2})/g)].map(x => parseFloat(x[1].replace(/,/g, '')));
    let price = null, old = null;
    if (nums.length >= 2 && off) { price = nums[0]; old = nums[1]; }
    else if (nums.length >= 1) { price = nums[0]; }
    // The card holds service badges (Plus, NOW, Scheduled, Rapid) before the
    // product photo, so take the first real product image and never a badge.
    let img = null;
    for (const cand of card.querySelectorAll('img')) {
      const u = cand.currentSrc || cand.src || '';
      if (!u) continue;
      if (u.includes('cdnprod.mafretailproxy.com/assets/images/')) continue;
      if (!/pim-content|\/media\/product\//.test(u)) continue;
      if (!cand.naturalWidth || cand.naturalWidth < 100) continue;
      img = cand;
      break;
    }
    out.push({
      id: m[1],
      name: name,
      href: a.getAttribute('href'),
      discount: off ? parseInt(off) : (old && price && old > price ? Math.round((1 - price / old) * 100) : 0),
      price: price,
      old: old,
      img: img ? (img.currentSrc || img.src || null) : null,
    });
  }
  return out;
}
"""


def esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fmt(n):
    return f"{n:,.2f}".rstrip("0").rstrip(".")


class NavBlocked(Exception):
    pass


def scan(page, url):
    global OG_LOOKUP
    OG_LOOKUP = lambda href: og_image(page.context, href)
    last_err = None
    for attempt in range(3):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            break
        except Exception as e:
            last_err = e
            page.wait_for_timeout(4000 * (attempt + 1))
    else:
        raise NavBlocked(str(last_err))
    try:
        page.wait_for_selector('a[href*="/p/"]', timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(1500)
    # settle lazy content
    page.mouse.wheel(0, 1500)
    page.wait_for_timeout(1000)
    return page.evaluate(CARD_JS)


def alert_worthy(prev, discount, price):
    """Same rule the round used before: new, a bigger discount, or a real drop."""
    if not prev:
        return True
    # 60% and above goes out every round it is found, whatever was sent before
    # and whatever the price did. This is the one bypass Carrefour has.
    if discount >= REPEAT_HIGH_DISCOUNT_MIN:
        return True
    if discount >= prev.get("discount", 0) + REPEAT_DISCOUNT_JUMP:
        return True
    return bool(price and prev.get("price") and price <= prev["price"] * (1 - PRICE_DROP_ALERT))


def alert_message(it):
    """The offer message, identical to the one the round used to send."""
    d = it["discount"]
    label = it["label"]
    prio = label in PRIORITY_LABELS
    area_txt = " / ".join(x for x in (it.get("areas") or [it.get("area")]) if x)
    link = urllib.parse.urljoin(BASE, it["href"].split("?")[0])
    return (
        f"{'⭐ ' if prio else ''}🛒 <b>خصم {d}% في كارفور</b>\n"
        f"{esc(it['name'])}\n"
        f"💰 <b>{fmt(it['price'])} جنيه</b>"
        + (f" بدل <s>{fmt(it['old'])}</s>" if it["old"] else "")
        + f"\n🏷 القسم: <b>{esc(label)}</b>"
        + (f"\n📍 المنطقة: <b>{esc(area_txt)}</b>" if area_txt else "")
        + f"\n🔗 {link}"
    )


OG_LOOKUP = None


def og_image(context, href):
    """The product page's own og:image, for a card that carried no product photo."""
    tab = None
    try:
        tab = context.new_page()
        tab.goto(urllib.parse.urljoin(BASE, href.split("?")[0]),
                 wait_until="domcontentloaded", timeout=25000)
        return tab.evaluate(
            "() => (document.querySelector('meta[property=\"og:image\"]') || {}).content || null")
    except Exception as e:
        print("og:image fallback failed", href, type(e).__name__)
        return None
    finally:
        try:
            if tab:
                tab.close()
        except Exception:
            pass


def send_item(it, state, round_id, sent_here, send_stats):
    """Send one product the moment it qualifies; never raise into the scan.

    The claim in the private store is what stops two groups posting the same
    product in one round, and it is scoped to the round so the product can
    alert again in a later round. A failed send is recorded for the summary and
    the scan carries on.
    """
    pid = it["id"]
    if pid in sent_here:
        return
    if not alert_worthy(state.get(pid), it["discount"], it["price"]):
        return
    if not tg_subs.claim_item("carrefour", round_id, pid):
        sent_here.add(pid)
        return
    sent_here.add(pid)
    msg = alert_message(it)
    ok, why = False, ""
    try:
        photo = it.get("img")
        if not photo:
            # One page load per offer is too expensive to do blindly: use the
            # cached URL for this product first, then the capped lookup.
            cache = state.get("__img__") or {}
            photo = (cache.get(str(pid)) or {}).get("url")
            if photo:
                pass
            elif OG_LOOKUP and OG_LOOKUPS["used"] < OG_MAX:
                photo = OG_LOOKUP(it["href"])
                OG_LOOKUPS["used"] += 1
                if photo:
                    cache[str(pid)] = {"url": photo, "ts": time.time()}
                    state["__img__"] = cache
            else:
                OG_LOOKUPS["skipped"] += 1
        if photo:
            ok = tg_send_photo(photo, msg)
        if not ok:
            ok = tg_send(msg)
    except Exception as e:
        ok, why = False, f"exc {type(e).__name__}"
    if ok:
        send_stats["alerts"] += 1
        if it["label"] in PRIORITY_LABELS:
            send_stats["prio"] += 1
        send_stats["sent"].append({"id": pid, "discount": it["discount"], "price": it["price"]})
        # Journal the send as it happens. This group may be killed before it can
        # write out/group_N.json, and then the round's own record of what it
        # already posted would be gone; the journal is what the report job reads
        # to keep those products out of the next round.
        try:
            os.makedirs(OUT_DIR, exist_ok=True)
            with open(f"{OUT_DIR}/sent_g{GROUP}.jsonl", "a", encoding="utf-8") as jf:
                jf.write(json.dumps({"id": pid, "discount": it["discount"],
                                     "price": it["price"]}, ensure_ascii=False) + "\n")
        except Exception as e:
            print("sent journal write failed", e)
        print(f"sent now: {pid} {it['discount']}%")
        time.sleep(1)
    else:
        # Keep Telegram's own words: the status code and the head of its reply
        # are what tell a 429 apart from a bad image or a dead chat id.
        detail = " ".join((LAST_ERR or why or "send failed").split())[:140]
        send_stats["fails"].append(f"{pid}=send failed ({detail})")
        # The summary shows only the first few, so keep the whole round's
        # failures in a structured list that reaches the state file.
        send_stats.setdefault("fail_details", []).append(
            {"id": pid, "detail": detail, "ts": time.time()})
        print(f"send failed: {pid} {detail}")


def scan_main():
    from playwright.sync_api import sync_playwright
    state = load_state()
    scanned_ids = set()
    per_label = {}
    per_area = {}
    deals = {}
    stats = {"nav_failures": 0, "blocked": False, "areas": {}}
    sent_here = set()
    send_stats = {"alerts": 0, "prio": 0, "fails": [], "sent": []}
    round_id = (os.environ.get("GITHUB_RUN_ID") or "").strip() or str(int(START_TS))
    can_send = bool(TELEGRAM_TOKEN and CHAT_ID)
    if not can_send:
        print("send-as-found: no token or chat ids, this group will not send")

    def collect(items, label, area):
        for it in items:
            d = it["discount"]
            if not d or d < MIN_DISCOUNT or not it["price"]:
                continue
            old = deals.get(it["id"])
            if old:
                seen = old.setdefault("areas", [old.get("area")])
                if area not in seen:
                    seen.append(area)
                keep_old = (old["label"] in PRIORITY_LABELS
                            or label not in PRIORITY_LABELS
                            or old["discount"] >= d)
                if keep_old:
                    continue
                deals[it["id"]] = dict(it, label=label, area=area, areas=seen)
                if can_send:
                    send_item(deals[it["id"]], state, round_id, sent_here, send_stats)
                continue
            deals[it["id"]] = dict(it, label=label, area=area, areas=[area])
            if can_send:
                send_item(deals[it["id"]], state, round_id, sent_here, send_stats)

    def run_target(page, label, path, start_page, max_pages, area):
        seen_first = None
        pnum = start_page
        while pnum < start_page + max_pages:
            if time_up():
                return pnum, False
            sep = "&" if "?" in path else "?"
            url = f"{BASE}{path}" + (f"{sep}currentPage={pnum}" if pnum else "")
            try:
                items = scan(page, url)
            except NavBlocked as e:
                stats["nav_failures"] += 1
                print(f"navigation failed {url}: {e}")
                return pnum, True
            except Exception as e:
                print(f"scan failed {url}: {e}")
                return pnum, True
            body_txt = ""
            try:
                body_txt = page.inner_text("body")[:500]
            except Exception:
                pass
            if re.search(r"Access Denied|blocked|unusual activity|captcha", body_txt, re.I):
                stats["blocked"] = True
                print("anti-bot page detected at", url)
                return pnum, True
            if not items:
                return pnum, True
            if seen_first and items[0]["id"] == seen_first:
                return pnum, True
            seen_first = items[0]["id"]
            if area not in stats["areas"]:
                try:
                    stats["areas"][area] = page.evaluate(
                        "() => ({c: document.cookie.split('; ').filter(x => /^(mafegy-preferred-delivery-area|posInfo)=/.test(x)).join(' ; '),"
                        " h: (document.querySelector('header')||document.body).innerText.slice(0,200).replace(/\\n/g,' | ')})")
                    print(f"AREA CHECK [{area}]:", stats["areas"][area])
                except Exception as e:
                    stats["areas"][area] = {"c": "", "h": f"err {e}"}
            global PAGES_WALKED
            PAGES_WALKED += 1
            fresh = [i for i in items if i["id"] not in scanned_ids]
            scanned_ids.update(i["id"] for i in items)
            per_label[label] = per_label.get(label, 0) + len(fresh)
            per_area[area] = per_area.get(area, 0) + len(fresh)
            collect(items, label, area)
            pnum += 1
        return pnum, False

    def ok():
        return not time_up() and not stats["blocked"] and stats["nav_failures"] < 3

    def open_area(browser, area):
        ctx = browser.new_context(
            locale="ar-EG",
            timezone_id="Africa/Cairo",
            viewport={"width": 1366, "height": 900},
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"),
        )
        ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        )
        # No posInfo here: the site derives the zone codes from the coordinates.
        ctx.add_cookies([
            {"name": k, "value": v, "domain": ".carrefouregypt.com", "path": "/"}
            for k, v in {
                "mafegy-preferred-delivery-area": area["cookie"],
                "lat": area["lat"],
                "long": area["lon"],
                "tabInfo": "SLOTTED|DEFAULT|MKP_GLOBAL#ANY,EXPRESS|BW#ANY",
            }.items()
        ])
        return ctx.new_page()

    mine = [(l, p) for l, p in CATALOG if l in GROUP_CATALOG.get(GROUP, [])]
    cursors = {}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not HEADED, args=[
            "--disable-blink-features=AutomationControlled", "--no-sandbox"])

        # 1) Priority, meat and promo pages for every area in this group's slice.
        for area in GROUP_AREAS:
            if not ok():
                break
            page = open_area(browser, area)
            for label, path in PRIORITY_TARGETS:
                if not ok():
                    break
                run_target(page, label, path, 0, PRIORITY_PAGES, area["name"])
            for label, path in MEAT_TARGETS:
                if not ok():
                    break
                run_target(page, label, path, 0, PRIORITY_PAGES, area["name"])
            for label, path in REGULAR_TARGETS:
                if not ok():
                    break
                run_target(page, label, path, 0, MAX_PAGES, area["name"])
            if True:
                for label, path in EXTRA_TARGETS:
                    if not ok():
                        break
                    run_target(page, label, path, 0, EXTRA_PAGES, area["name"])
            page.context.close()

        # 2) Deep catalog sweep: one area per round, rotating through the slice.
        if mine and ok():
            rotate = int(state.get(f"__cat_rotate_g{GROUP}__", 0) or 0)
            area = GROUP_AREAS[rotate % len(GROUP_AREAS)]
            cur = state.get(f"__cursor_g{GROUP}_{area['name']}__") or {}
            cat_idx = cur.get("idx", 0) % len(mine)
            cat_page = cur.get("page", 0)
            steps = 0
            page = open_area(browser, area)
            while ok() and steps < len(mine) * 2:
                label, path = mine[cat_idx]
                nxt, finished = run_target(page, label, path, cat_page,
                                            MAX_CATALOG_PAGES, area["name"])
                if finished:
                    cat_idx = (cat_idx + 1) % len(mine)
                    cat_page = 0
                    steps += 1
                else:
                    cat_page = nxt
                    cursors[area["name"]] = {
                        "idx": cat_idx, "page": cat_page,
                        "stop": f"{area['name']} / {label} صفحة {nxt}"}
                    break
            page.context.close()
            state[f"__cat_rotate_g{GROUP}__"] = (rotate + 1) % len(GROUP_AREAS)
        browser.close()

    os.makedirs(OUT_DIR, exist_ok=True)
    res = {
        "group": GROUP,
        "alerts_sent": send_stats["alerts"],
        "prio_alerts": send_stats["prio"],
        "send_failures": send_stats["fails"],
        "sent_deals": send_stats["sent"],
        "pages": PAGES_WALKED,
        "fail_details": send_stats.get("fail_details") or [],
        "og_used": OG_LOOKUPS["used"],
        "og_skipped": OG_LOOKUPS["skipped"],
        "scanned_ids": sorted(scanned_ids),
        "per_label": per_label,
        "per_area": per_area,
        "deals": list(deals.values()),
        "cursor": cursors,
        "blocked": stats["blocked"],
        "nav_failures": stats["nav_failures"],
        "seconds": int(time.time() - START_TS),
        "areas": stats["areas"],
        "area_plan": [a["name"] for a in GROUP_AREAS],
    }
    with open(f"{OUT_DIR}/group_{GROUP}.json", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    print(f"group {GROUP}: scanned {len(scanned_ids)} deals {len(deals)} blocked={stats['blocked']} "
          f"nav_failures={stats['nav_failures']} seconds={res['seconds']} "
          f"areas={list(per_area)} stop={list(cursors.values())[0]['stop'] if cursors else ''}")


def report_main():
    state = load_state()
    groups = []
    for fn in sorted(glob.glob(f"{OUT_DIR}/group_*.json")):
        try:
            with open(fn, "r", encoding="utf-8") as f:
                groups.append(json.load(f))
        except Exception as e:
            print("bad group file", fn, e)
    all_ids = set()
    per_label = {}
    per_area = {}
    area_stats = {}
    deals = {}
    for g in groups:
        all_ids.update(g["scanned_ids"])
        for k, v in g["per_label"].items():
            per_label[k] = per_label.get(k, 0) + v
        for k, v in (g.get("per_area") or {}).items():
            per_area[k] = per_area.get(k, 0) + v
        for name, info in (g.get("areas") or {}).items():
            area_stats.setdefault(name, info)
        for d in g["deals"]:
            old = deals.get(d["id"])
            if old and (old["label"] in PRIORITY_LABELS or d["label"] not in PRIORITY_LABELS):
                continue
            deals[d["id"]] = d
        for name, cur in (g.get("cursor") or {}).items():
            state[f"__cursor_g{g['group']}_{name}__"] = {
                "idx": cur["idx"], "page": cur["page"], "ts": time.time()}
    scanned = len(all_ids)
    if scanned == 0:
        print("BLOCKED or nothing scanned: no Telegram summary sent.")
        for g in groups:
            print("group", g["group"], "blocked", g["blocked"], "nav_failures", g["nav_failures"])
        save_state(state)
        return

    # The scan groups already posted each offer the moment they found it. This
    # job records the round in the state and summarizes it.
    alerts = sum(int(g.get("alerts_sent") or 0) for g in groups)
    prio_alerts = sum(int(g.get("prio_alerts") or 0) for g in groups)
    send_fail = [str(x) for g in groups for x in (g.get("send_failures") or [])]
    # The only record of the 36 offers lost at 06:00 was inside a workflow
    # artifact, which nobody can open afterwards. Every failed id now lands in
    # the state with Telegram's own words and the time it failed, so the next
    # loss is recoverable from the repo alone.
    fails_detail = [d for g in groups for d in (g.get("fail_details") or [])]
    if fails_detail:
        prev_fails = dict(state.get("__send_failures__") or {})
        now_f = time.time()
        for d in fails_detail:
            pid = str(d.get("id"))
            rec = dict(prev_fails.get(pid) or {})
            rec.update({"detail": str(d.get("detail") or "")[:160], "ts": now_f,
                        "count": int(rec.get("count") or 0) + 1})
            prev_fails[pid] = rec
        cutoff = now_f - 7 * 86400
        prev_fails = {k: v for k, v in prev_fails.items()
                      if float((v or {}).get("ts") or 0) >= cutoff}
        state["__send_failures__"] = dict(sorted(
            prev_fails.items(), key=lambda kv: -float((kv[1] or {}).get("ts") or 0))[:300])
    og_skipped = sum(int(g.get("og_skipped") or 0) for g in groups)
    top = 0
    sent_ids = {str(s.get("id")) for g in groups for s in (g.get("sent_deals") or [])}
    # Each accepted send is journalled by the scan group as it happens, so a
    # group killed before it could write its own file still counts: those
    # products are marked sent here instead of being offered again next round.
    journalled = {}
    try:
        for jf_name in sorted(glob.glob(f"{OUT_DIR}/sent_g*.jsonl")):
            with open(jf_name, "r", encoding="utf-8") as jf:
                for line in jf:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    jid = str(rec.get("id") or "")
                    if jid and jid not in journalled:
                        journalled[jid] = rec
    except Exception as e:
        print("sent journal read failed", e)
    for jid, rec in journalled.items():
        sent_ids.add(jid)
        if jid not in state:
            state[jid] = {"discount": rec.get("discount"), "price": rec.get("price"),
                          "ts": time.time()}
    for it in deals.values():
        top = max(top, it["discount"])
        pid = str(it["id"])
        if pid in sent_ids:
            state[pid] = {"discount": it["discount"], "price": it["price"], "ts": time.time()}
    # A failed send is never written as sent: it stays out of the state so the
    # next round offers it again. Only the retry count is kept, and a product
    # that keeps failing is parked after MAX_RETRIES rounds instead of looping.
    retry = dict(((state.get("__retry__") or {}).get("counts") or {}))
    parked = []
    for f in send_fail:
        pid = str(f).split("=")[0]
        if pid in sent_ids:
            retry.pop(pid, None)
            continue
        n = int(retry.get(pid, 0)) + 1
        retry[pid] = n
        if n >= MAX_RETRIES:
            it = deals.get(pid) or {}
            state[pid] = {"discount": it.get("discount"), "price": it.get("price"),
                          "ts": time.time(), "dropped_after": n}
            parked.append(f"{pid} ({n})")
            retry.pop(pid, None)
    for pid in list(retry):
        if pid in sent_ids:
            retry.pop(pid, None)
    if retry:
        state["__retry__"] = {"counts": retry, "ts": time.time()}
    else:
        state.pop("__retry__", None)
    save_state(state)

    prio_counts = [f"{esc(l)} {per_label.get(l, 0)}" for l, _ in PRIORITY_TARGETS]
    cat_labels = {c[0] for c in CATALOG}
    cat_total = sum(v for k, v in per_label.items() if k in cat_labels)
    stops = [g["cursor"]["stop"] for g in groups if g.get("cursor") and g["cursor"].get("stop")]
    bad = [str(g["group"]) for g in groups if g["blocked"] or g["nav_failures"]]
    empty_groups = [str(g["group"]) for g in groups if not (g.get("scanned_ids") or [])]
    for gid in empty_groups:
        if gid not in bad:
            bad.append(gid)
    deals_by_label = {}
    for d in deals.values():
        k = d.get("label") or "?"
        deals_by_label[k] = deals_by_label.get(k, 0) + 1

    # How this round's discounts are spread. Without it the only answer to "how
    # many offers are at 70%+" lives inside an artifact nobody can open later.
    discount_bands = {"30-39": 0, "40-49": 0, "50-59": 0, "60-69": 0, "70+": 0}
    for d in deals.values():
        try:
            dd = int(d.get("discount") or 0)
        except Exception:
            continue
        if dd >= 70:
            discount_bands["70+"] += 1
        elif dd >= 60:
            discount_bands["60-69"] += 1
        elif dd >= 50:
            discount_bands["50-59"] += 1
        elif dd >= 40:
            discount_bands["40-49"] += 1
        elif dd >= 30:
            discount_bands["30-39"] += 1
    state["__last_stats__"] = {
        "ts": int(time.time()),
        # Which run wrote these numbers. The report job prints a round's stats
        # only when they carry its own run id, so a round that never reached this
        # line cannot leave the previous round's numbers looking like its own.
        "run_id": (os.environ.get("GITHUB_RUN_ID") or "").strip(),
        "scanned": scanned,
        "deals_30plus": len(deals),
        "alerts_sent": alerts,
        "prio_alerts": prio_alerts,
        "top_discount": top,
        "groups": len(groups),
        "bad_groups": bad,
        "per_area": per_area,
        # Pages walked and seconds spent, per group. The group json files hold
        # this too, but they live in a workflow artifact that cannot be read
        # afterwards, so the numbers that decide whether the clock or the page
        # cost is the limit go into the committed state as well.
        "per_group": {str(g.get("group")): {
            "pages": g.get("pages"),
            "seconds": g.get("seconds"),
            "scanned": len(g.get("scanned_ids") or []),
            "sent": g.get("alerts_sent"),
            "blocked": bool(g.get("blocked")),
            "nav_failures": g.get("nav_failures"),
        } for g in groups},
        "per_label": per_label,
        "deals_by_label": deals_by_label,
        "discount_bands": discount_bands,
        "areas": {n: ((i or {}).get("c") or "") for n, i in area_stats.items()},
    }
    save_state(state)
    good_areas = [n for n, i in area_stats.items() if "food=" in ((i or {}).get("c") or "")]
    if area_stats:
        area_line = "📍 المناطق: " + " | ".join(
            (f"{esc(n)} ✅" if n in good_areas else f"{esc(n)} ⚠️") for n in area_stats)
    else:
        area_line = "📍 المناطق: ⚠️ مش متأكد"
    reported = {str(g.get("group")) for g in groups}
    expected = int((os.environ.get("NUM_GROUPS") or "8").strip())
    missing = [str(n) for n in range(1, expected + 1) if str(n) not in reported]
    if missing:
        bad.append("ما وصلش تقريرها: " + "، ".join(missing))
    status = "سليمة ✅" if not bad else f"مجموعات فيها مشاكل ⚠️: {', '.join(bad)}"
    if empty_groups:
        status += ("\n⚠️ مجموعات مفحصتش ولا منتج: " + "، ".join(empty_groups)
                   + " (منطقتها مش ظاهرة في القايمة تحت)")
    send_line = ("الإرسال سليم ✅" if not send_fail
                 else f"⚠️ فشل إرسال {len(send_fail)}: " + ", ".join(send_fail[:3]))
    if og_skipped:
        send_line += (f"\n• 📷 بدون صورة (حد {OG_MAX} بحث لكل مجموعة): {og_skipped} عرض")
    if retry or parked:
        send_line += (f"\n• 🔁 في انتظار إعادة المحاولة: {len(retry)} منتج"
                      + (f" | اتشالت بعد {MAX_RETRIES} محاولات: {', '.join(parked[:3])}"
                         if parked else ""))
    area_counts = [f"{esc(k)} {v}" for k, v in sorted(per_area.items(), key=lambda x: -x[1])]
    summary = (
        f"🏁 انتهت جولة كارفور:\n"
        f"• المنتجات المفحوصة: {scanned} (في {len(groups)} مجموعات متوازية)\n"
        f"• المناطق ({len(per_area)}): " + (" | ".join(area_counts) if area_counts else "—") + "\n"
        f"• الأقسام المفضلة ⭐: " + " | ".join(prio_counts) + "\n"
        f"• عروض 30%+: {len(deals)} | مُرسل: {alerts}\n"
        f"• الكتالوج الكامل: {cat_total} منتج"
        + (f" (وقفت عند: {' / '.join(esc(s) for s in stops)}، وهكمّل منها)" if stops else " (خلصت لفة كاملة)")
        + "\n"
        f"• العروض المُرسلة: {alerts} (منها ⭐ {prio_alerts})\n"
        f"• {send_line}\n"
        f"• أعلى خصم: {top}%\n"
        f"• {area_line}\n"
        f"• حالة الجلسة: {status}"
    )
    summary_ok = tg_send(summary, owners_only=True)
    state["__last_send__"] = {
        "ts": int(time.time()),
        "alerts_sent": alerts,
        "summary_ok": bool(summary_ok),
        "receipts": SEND_RECEIPTS[-40:],
    }
    save_state(state)
    print(summary)


if __name__ == "__main__":
    mode = (sys.argv[1] if len(sys.argv) > 1 else "scan")
    if mode == "report":
        report_main()
    else:
        scan_main()
