#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jumia Egypt brand deals radar.

Watches the Jumia Egypt brand pages for chosen brands and product types and
alerts a Telegram bot on products discounted >= MIN_DISCOUNT_PERCENT.

Data comes from Jumia's own catalog JSON endpoint:
    /<brand-slug>/?q=<term>&page=<n>&ajax=true
The site sits behind Cloudflare, so every request is made from inside a real
Chromium page (Playwright) after the challenge has cleared; plain HTTP gets a
403 "Just a moment" page.

State lives in sent_jumia.json (committed back by the workflow): one entry per
product last alerted, plus a per-target page cursor, so the whole brand catalog
is covered over successive rounds without hammering the site.

Env:
  JUMIA_TELEGRAM_TOKEN or CARREFOUR_TELEGRAM_TOKEN   bot token
  JUMIA_CHAT_ID / NOW_CHAT_ID / CHAT_ID              comma-separated chat ids
  MIN_DISCOUNT_PERCENT   default 70
  PAGES_PER_TARGET       default 8
  MAX_PAGE_CAP           default 50   (Jumia stops paging past ~page 50)
  MAX_RUN_SECONDS        default 720
  GROUP / GROUPS         parallel split, default 1 / 4
  HEADED                 "1" to run headful (needed on CI under xvfb)
"""

import glob
import json
import os
import random
import re
import sys
import time
import urllib.parse

import tg_subs

BASE = "https://www.jumia.com.eg"
STATE_FILE = "sent_jumia.json"
OUT_DIR = "out"

TOKEN = (os.environ.get("JUMIA_TELEGRAM_TOKEN")
         or os.environ.get("CARREFOUR_TELEGRAM_TOKEN") or "").strip()
CHAT_ID = (os.environ.get("JUMIA_CHAT_ID")
           or os.environ.get("NOW_CHAT_ID")
           or os.environ.get("CHAT_ID") or "").strip()

HEADED = (os.environ.get("HEADED") or "").strip() == "1"
MIN_DISCOUNT = int((os.environ.get("MIN_DISCOUNT_PERCENT") or "70").strip())
PAGES_PER_TARGET = int((os.environ.get("PAGES_PER_TARGET") or "8").strip())
# A product whose send keeps failing is retried this many rounds, then
# parked in the state with the count kept.
MAX_RETRIES = int((os.environ.get("MAX_SEND_RETRIES") or "3").strip())
MAX_PAGE_CAP = int((os.environ.get("MAX_PAGE_CAP") or "50").strip())
MAX_RUN_SECONDS = int((os.environ.get("MAX_RUN_SECONDS") or "720").strip())
GROUP = int((os.environ.get("GROUP") or "1").strip())
GROUPS = max(1, int((os.environ.get("GROUPS") or "4").strip()))

REPEAT_DISCOUNT_JUMP = 5      # re-alert if the discount grew this many points
PRICE_DROP_ALERT = 0.15       # re-alert if the price fell 15%+ since last alert
CACHE_TTL_DAYS = 10
BLOCKED_NOTICE_HOURS = 6

# --- What he asked for (Dec 9): LC Waikiki, DeFacto, Colin's; jackets,
# --- pants and footwear; only 70%+ off. One line per brand / term.
BRANDS = [
    ("LC Waikiki", "lc-waikiki"),
    ("DeFacto", "defacto"),
    ("Colin's", "colin-s"),
]

TERMS = [
    ("جواكت", "jacket"),
    ("جواكت", "coat"),
    ("جواكت", "puffer"),
    ("جواكت", "blazer"),
    ("بناطيل", "pants"),
    ("بناطيل", "trousers"),
    ("بناطيل", "jeans"),
    ("بناطيل", "joggers"),
    ("بناطيل", "sweatpants"),
    ("بناطيل", "shorts"),
    ("كوتشي وجزم", "sneakers"),
    ("كوتشي وجزم", "shoes"),
    ("كوتشي وجزم", "boots"),
    ("كوتشي وجزم", "sandals"),
]

START_TS = time.time()


def time_up():
    return (time.time() - START_TS) > MAX_RUN_SECONDS


def build_targets():
    out = []
    for family, term in TERMS:
        for brand, slug in BRANDS:
            out.append({
                "brand": brand,
                "slug": slug,
                "family": family,
                "term": term,
                "key": f"{slug}|{term}",
                "url": f"{BASE}/{slug}/?q={urllib.parse.quote(term)}",
            })
    return out


TARGETS = build_targets()
MY_TARGETS = [t for i, t in enumerate(TARGETS) if i % GROUPS == (GROUP - 1)]


# ---------------------------------------------------------------- state / tg
def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    cutoff = time.time() - CACHE_TTL_DAYS * 86400
    clean = {}
    for k, v in state.items():
        if k.startswith("__"):
            clean[k] = v
        elif isinstance(v, dict) and v.get("ts", 0) > cutoff:
            clean[k] = v
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(clean, f, ensure_ascii=False, indent=1)


LAST_TG_ERROR = ""
TG_RESULTS = []


def tg_send(text):
    """Send to every configured chat id separately, recording each chat's result."""
    global LAST_TG_ERROR
    import requests
    if not TOKEN or not CHAT_ID:
        print("Telegram env missing; would send:", text[:160].replace("\n", " | "))
        return False
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    ok = True
    for cid in [c.strip() for c in CHAT_ID.split(",") if c.strip()]:
        rec = {"chat_id": cid, "ok": False}
        try:
            r = requests.post(url, json={
                "chat_id": cid, "text": text, "parse_mode": "HTML",
                "disable_web_page_preview": False}, timeout=20)
            rec["http"] = r.status_code
            if r.status_code != 200:
                ok = False
                LAST_TG_ERROR = f"http {r.status_code}: {r.text[:200]}"
                rec["error"] = LAST_TG_ERROR
                print("Telegram error", cid, LAST_TG_ERROR)
            else:
                rec["ok"] = True
        except Exception as e:
            ok = False
            LAST_TG_ERROR = f"exception: {str(e)[:200]}"
            rec["error"] = LAST_TG_ERROR
            print("Telegram exception", cid, LAST_TG_ERROR)
        TG_RESULTS.append(rec)
    return ok


def esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fmt(n):
    if n is None:
        return "?"
    return f"{n:,.0f}" if abs(n - round(n)) < 0.005 else f"{n:,.2f}"


def digits(s):
    m = re.search(r"(\d+)", str(s or ""))
    return int(m.group(1)) if m else 0


def money(s):
    """'EGP 1,299.00 - EGP 1,399.00' -> 1299.0 (the cheapest end)."""
    if not s:
        return None
    nums = re.findall(r"(\d[\d,]*(?:\.\d+)?)", str(s))
    vals = []
    for n in nums:
        try:
            vals.append(float(n.replace(",", "")))
        except ValueError:
            pass
    return min(vals) if vals else None


# ------------------------------------------------------------------- scanning
FETCH_JS = r"""
async (u) => {
  const t0 = performance.now();
  const r = await fetch(u, {headers: {'Accept': 'application/json, text/plain, */*',
                                      'X-Requested-With': 'XMLHttpRequest'},
                            credentials: 'include'});
  const text = await r.text();
  let parsed = false, products = [], found = null;
  try {
    const j = JSON.parse(text);
    const vd = j.viewData || {};
    products = vd.products || [];
    found = vd.productsFoundText || null;
    parsed = true;
  } catch (e) { parsed = false; }
  return {status: r.status, ct: r.headers.get('content-type') || '',
          parsed: parsed, n: products.length, found: found, products: products,
          ms: Math.round(performance.now() - t0), head: text.slice(0, 140)};
}
"""


def http_session():
    """Chrome-impersonating HTTP session (curl_cffi), or None if unavailable."""
    try:
        from curl_cffi import requests as cffi
    except Exception as e:
        print("curl_cffi unavailable:", str(e)[:120])
        return None
    for imp in ("chrome124", "chrome120", "chrome"):
        try:
            return cffi.Session(impersonate=imp)
        except Exception:
            continue
    return None


def http_json(session, url):
    """Fetch a catalog JSON page over plain HTTP with a Chrome TLS fingerprint."""
    try:
        r = session.get(url, headers={"Accept": "application/json",
                                      "Accept-Language": "ar-EG,ar;q=0.9,en;q=0.8"},
                        timeout=30)
    except Exception as e:
        return {"status": None, "ct": "", "parsed": False, "n": 0,
                "products": [], "head": f"exception {str(e)[:120]}"}
    body = r.text or ""
    try:
        j = json.loads(body)
        vd = j.get("viewData") or {}
        prods = vd.get("products") or []
        return {"status": r.status_code, "ct": r.headers.get("content-type", ""),
                "parsed": True, "n": len(prods), "found": vd.get("productsFoundText"),
                "products": prods, "head": ""}
    except Exception:
        return {"status": r.status_code, "ct": r.headers.get("content-type", ""),
                "parsed": False, "n": 0, "products": [], "head": body[:160]}



class Blocked(Exception):
    pass


CHALLENGE_HINTS = ("just a moment", "\u0644\u062d\u0638\u0629", "attention required",
                   "checking your browser", "please wait", "verify you are human")


def warm_up(page, slug, stats=None):
    """Open a brand page and wait until Cloudflare's challenge is really gone.

    "Cleared" needs all three: the waiting-screen title gone (English *and*
    Arabic), a cf_clearance cookie present, and real product cards on the page.
    """
    info = {"title": "", "cards": 0, "cf_clearance": False, "seconds": 0, "ok": False}
    t0 = time.time()
    try:
        page.goto(f"{BASE}/{slug}/", wait_until="domcontentloaded", timeout=60000)
    except Exception as e:
        print("warm-up goto failed:", str(e)[:200])
    ok = False
    for _ in range(20):
        try:
            title = page.title() or ""
        except Exception:
            title = ""
        try:
            cards = page.evaluate("() => document.querySelectorAll('article.prd').length")
        except Exception:
            cards = 0
        try:
            names = {c.get("name") for c in page.context.cookies()}
        except Exception:
            names = set()
        info = {"title": title[:80], "cards": cards,
                "cf_clearance": "cf_clearance" in names,
                "seconds": round(time.time() - t0, 1), "ok": False}
        low = title.lower()
        challenge = any(h in low for h in CHALLENGE_HINTS)
        if cards and not challenge and info["cf_clearance"]:
            ok = True
            break
        page.wait_for_timeout(2000)
    if not ok and info.get("cards"):
        ok = True          # content is there even if the cookie name differs
    info["ok"] = ok
    if stats is not None:
        stats["warmup"] = info
    print("warm-up:", info)
    return ok


def fetch_page(page, target, pageno):
    url = f"{target['url']}&page={pageno}&ajax=true"
    for attempt in range(2):
        try:
            res = page.evaluate(FETCH_JS, url)
        except Exception as e:
            print("fetch failed", url, str(e)[:160])
            res = None
        if res and res.get("parsed"):
            return res
        # challenge may have re-armed; give the browser a moment, then retry
        print("not json (attempt %d) at %s: status=%s ct=%s head=%s"
              % (attempt + 1, url, (res or {}).get("status"),
                 (res or {}).get("ct"), (res or {}).get("head")))
        page.wait_for_timeout(6000)
    raise Blocked(url)


def deal_from_product(p, family):
    """Return a deal dict when a buyable variant hits the threshold."""
    prices = p.get("prices") or {}
    top_disc = digits(prices.get("discount"))
    variants = []
    for v in (p.get("simples") or []):
        vp = v.get("prices") or {}
        variants.append({
            "size": v.get("name"),
            "disc": digits(vp.get("discount")),
            "price": money(vp.get("price")),
            "old": money(vp.get("oldPrice")),
            "buyable": bool(v.get("isBuyable")),
        })
    qual = [v for v in variants if v["buyable"] and v["disc"] >= MIN_DISCOUNT and v["price"]]
    if qual:
        best = max(qual, key=lambda v: (v["disc"], -(v["price"] or 0)))
        return {
            "discount": best["disc"], "price": best["price"], "old": best["old"],
            "size": best["size"], "variants_ok": len(qual), "family": family,
        }
    if p.get("isBuyable") and top_disc >= MIN_DISCOUNT:
        price = money(prices.get("rawPrice")) or money(prices.get("price"))
        if price:
            return {
                "discount": top_disc, "price": price,
                "old": money(prices.get("oldPrice")), "size": None,
                "variants_ok": 0, "family": family,
            }
    return None


def alert_worthy(prev, discount, price):
    """Same rule the round used before: new, a bigger discount, or a real drop."""
    if not prev:
        return True
    if discount >= prev.get("discount", 0) + REPEAT_DISCOUNT_JUMP:
        return True
    return bool(price and prev.get("price") and price <= prev["price"] * (1 - PRICE_DROP_ALERT))


def send_item(deal, state, round_id, sent_here, send_stats):
    """Send one product the moment it qualifies; never raise into the scan.

    The claim in the private store is what stops two groups posting the same
    product in one round, and it is scoped to the round so the product can
    alert again in a later round. A failed send is recorded for the summary and
    the scan carries on.
    """
    sku = deal["sku"]
    if sku in sent_here:
        return
    if not alert_worthy(state.get(sku), deal["discount"], deal.get("price")):
        return
    if not tg_subs.claim_item("jumia", round_id, sku):
        sent_here.add(sku)
        return
    sent_here.add(sku)
    ok, why = False, ""
    try:
        ok = tg_send(alert_text(deal))
    except Exception as e:
        ok, why = False, f"exc {type(e).__name__}"
    if ok:
        send_stats["alerts"] += 1
        if deal["discount"] >= 80:
            send_stats["n80"] += 1
        send_stats["sent"].append({"sku": sku, "discount": deal["discount"], "price": deal.get("price")})
        print(f"sent now: {sku} {deal['discount']}%")
        time.sleep(1)
    else:
        detail = " ".join((LAST_TG_ERROR or why or "send failed").split())[:140]
        send_stats["fails"].append(f"{sku}=send failed ({detail})")
        print(f"send failed: {sku} {detail}")


def scan_main():
    state = load_state()
    scanned_ids = set()
    per_target = {}
    deals = {}
    stats = {"blocked": False, "nav_failures": 0, "pages": 0,
             "backend": "none", "errors": [], "probe": None}
    sent_here = set()
    send_stats = {"alerts": 0, "n80": 0, "fails": [], "sent": []}
    round_id = (os.environ.get("GITHUB_RUN_ID") or "").strip() or str(int(START_TS))
    can_send = bool(TOKEN and CHAT_ID)
    if not can_send:
        print("send-as-found: no token or chat ids, this group will not send")

    def note_err(msg):
        if len(stats["errors"]) < 6:
            stats["errors"].append(str(msg)[:200])

    session = http_session()
    if session is not None and MY_TARGETS:
        probe = http_json(session, f"{MY_TARGETS[0]['url']}&page=1&ajax=true")
        stats["probe"] = {"backend": "curl_cffi", "status": probe.get("status"),
                          "parsed": probe.get("parsed"), "n": probe.get("n"),
                          "head": (probe.get("head") or "")[:120]}
        if probe.get("parsed") and probe.get("n"):
            stats["backend"] = "curl_cffi"
        else:
            note_err("curl_cffi probe: " + json.dumps(stats["probe"], ensure_ascii=False))
    print("backend:", stats["backend"], "probe:", stats["probe"])

    pw_ctx = None
    page = None
    if stats["backend"] == "none":
        # patchright first: it removes the automation fingerprint Cloudflare
        # looks for; plain playwright is the fallback.
        try:
            from patchright.sync_api import sync_playwright
            driver = "patchright"
        except Exception as e:
            print("patchright unavailable, using playwright:", str(e)[:120])
            from playwright.sync_api import sync_playwright
            driver = "playwright"
        stats["driver"] = driver
        pw_ctx = sync_playwright().start()
        profile = "/tmp/jumia-profile"
        ctx = None
        for launch_kw in ({"channel": "chrome"}, {}):
            try:
                ctx = pw_ctx.chromium.launch_persistent_context(
                    profile, headless=not HEADED,
                    args=["--no-sandbox", "--disable-dev-shm-usage",
                          "--disable-blink-features=AutomationControlled"],
                    locale="ar-EG", timezone_id="Africa/Cairo",
                    viewport={"width": 1366, "height": 900},
                    **launch_kw)
                stats["channel"] = launch_kw.get("channel") or "bundled"
                break
            except Exception as e:
                note_err(f"persistent launch {launch_kw or 'bundled'} failed: {e}")
        if ctx is None:
            raise SystemExit("no browser could be launched")
        if driver == "playwright":
            ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if not warm_up(page, MY_TARGETS[0]["slug"] if MY_TARGETS else "lc-waikiki", stats):
            note_err("browser warm-up never cleared the challenge")
            stats["blocked"] = True
        else:
            stats["backend"] = "playwright"

    def fetch(t, pageno):
        url = f"{t['url']}&page={pageno}&ajax=true"
        if stats["backend"] == "curl_cffi":
            res = http_json(session, url)
            if not res.get("parsed"):
                raise Blocked(f"http {res.get('status')} {str(res.get('head'))[:100]}")
            return res
        return fetch_page(page, t, pageno)

    try:
        for t in MY_TARGETS:
            if time_up() or stats["blocked"]:
                break
            cur = state.get("__cur__" + t["key"]) or {}
            pageno = int(cur.get("page") or 0)
            got = 0
            try:
                for _ in range(PAGES_PER_TARGET):
                    if time_up():
                        break
                    nxt = pageno + 1
                    if nxt > MAX_PAGE_CAP:
                        nxt = 1
                    time.sleep(random.uniform(1.5, 3.0))
                    res = fetch(t, nxt)
                    stats["pages"] += 1
                    products = res.get("products") or []
                    if not products:
                        pageno = 0
                        break
                    for p in products:
                        sku = p.get("sku")
                        if not sku:
                            continue
                        scanned_ids.add(sku)
                        got += 1
                        deal = deal_from_product(p, t["family"])
                        if not deal:
                            continue
                        old = deals.get(sku)
                        if old and old["discount"] >= deal["discount"]:
                            continue
                        deals[sku] = dict(deal, sku=sku, name=p.get("name") or "",
                                          brand=p.get("brand") or t["brand"],
                                          url=urllib.parse.urljoin(BASE, p.get("url") or ""),
                                          image=p.get("image"))
                        if can_send:
                            send_item(deals[sku], state, round_id, sent_here, send_stats)
                    pageno = nxt
            except Blocked as e:
                note_err(f"blocked at {t['key']}: {e}")
                stats["blocked"] = True
            except Exception as e:
                stats["nav_failures"] += 1
                note_err(f"scan failed {t['key']}: {e}")
            state["__cur__" + t["key"]] = {"page": pageno, "ts": time.time()}
            per_target[t["key"]] = got
            print(f"{t['key']}: {got} products, cursor now page {pageno}")
    finally:
        if pw_ctx is not None:
            try:
                pw_ctx.stop()
            except Exception:
                pass

    os.makedirs(OUT_DIR, exist_ok=True)
    res = {
        "group": GROUP, "scanned_ids": sorted(scanned_ids), "per_target": per_target,
        "alerts_sent": send_stats["alerts"], "n80_sent": send_stats["n80"],
        "send_failures": send_stats["fails"], "sent_deals": send_stats["sent"],
        "deals": list(deals.values()), "blocked": stats["blocked"],
        "nav_failures": stats["nav_failures"], "pages": stats["pages"],
        "backend": stats["backend"], "channel": stats.get("channel"),
        "driver": stats.get("driver"),
        "errors": stats["errors"], "probe": stats["probe"],
        "warmup": stats.get("warmup"),
        "seconds": int(time.time() - START_TS),
        "cursors": {t["key"]: (state.get("__cur__" + t["key"]) or {}).get("page", 0)
                    for t in MY_TARGETS},
    }
    with open(f"{OUT_DIR}/group_{GROUP}.json", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    print(f"group {GROUP} [{stats['backend']}]: {len(scanned_ids)} products, "
          f"{len(deals)} deals >= {MIN_DISCOUNT}%, {stats['pages']} pages, "
          f"blocked={stats['blocked']}, {res['seconds']}s")


# -------------------------------------------------------------------- report
def alert_text(d):
    lines = [f"🔥 <b>خصم {d['discount']}% على جوميا</b>",
             f"{esc(d['brand'])} — {esc(d['name'])}",
             f"💰 <b>{fmt(d['price'])} جنيه</b>"
             + (f" بدل <s>{fmt(d['old'])}</s>" if d.get("old") else "")]
    if d.get("size"):
        extra = f"📏 مقاس <b>{esc(d['size'])}</b>"
        if d.get("variants_ok", 0) > 1:
            extra += f" (+{d['variants_ok'] - 1} مقاس تاني)"
        lines.append(extra)
    lines.append(f"🏷 {esc(d['family'])}")
    lines.append(f"🔗 {d['url']}")
    return "\n".join(lines)


def report_main():
    state = load_state()
    groups = []
    for fn in sorted(glob.glob(f"{OUT_DIR}/group_*.json")):
        try:
            with open(fn, "r", encoding="utf-8") as f:
                groups.append(json.load(f))
        except Exception as e:
            print("bad group file", fn, e)

    all_ids, per_target, deals = set(), {}, {}
    blocked_groups, failed_groups = [], []
    pages = 0
    for g in groups:
        all_ids.update(g.get("scanned_ids") or [])
        pages += g.get("pages", 0)
        for k, v in (g.get("per_target") or {}).items():
            per_target[k] = per_target.get(k, 0) + v
        for d in g.get("deals") or []:
            old = deals.get(d["sku"])
            if old and old["discount"] >= d["discount"]:
                continue
            deals[d["sku"]] = d
        if g.get("blocked"):
            blocked_groups.append(str(g.get("group")))
        if g.get("nav_failures"):
            failed_groups.append(str(g.get("group")))
        for k, p in (g.get("cursors") or {}).items():
            state["__cur__" + k] = {"page": p, "ts": time.time()}

    scanned = len(all_ids)
    backends = {str(g.get("group")): g.get("backend") for g in groups}
    errors = [e for g in groups for e in (g.get("errors") or [])][:8]
    status_doc = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "groups": len(groups), "scanned": scanned, "pages": pages,
        "deals": len(deals), "backends": backends, "errors": errors,
        "drivers": {str(g.get("group")): g.get("driver") for g in groups},
        "channels": {str(g.get("group")): g.get("channel") for g in groups},
        "blocked_groups": blocked_groups, "failed_groups": failed_groups,
        "warmups": [g.get("warmup") for g in groups],
    }
    with open("jumia_last_round.json", "w", encoding="utf-8") as f:
        json.dump(status_doc, f, ensure_ascii=False, indent=1)

    if scanned == 0:
        print("BLOCKED or nothing scanned: no alerts, no summary.")
        last = (state.get("__blocked_notice__") or {}).get("ts", 0)
        if time.time() - last > BLOCKED_NOTICE_HOURS * 3600:
            if tg_send("⚠️ جولة جوميا ما عرفت توصل للموقع من السيرفر (الموقع بيرفض). "
                       "هحاول تاني في الجولة الجاية، ولو فضل كده هدور على طريقة تانية."):
                state["__blocked_notice__"] = {"ts": time.time()}
        save_state(state)
        return

    # Each scan group already posted its offers the moment it found them. This
    # job only adds up what they sent, records it in the state, and summarizes.
    alerts, top, n80 = 0, 0, 0
    send_fails = []
    for g in groups:
        alerts += int(g.get("alerts_sent") or 0)
        n80 += int(g.get("n80_sent") or 0)
        send_fails.extend(str(x) for x in (g.get("send_failures") or []))
        # only remember a deal once the alert actually reached Telegram, so a
        # failed send (e.g. bot not started yet) is retried next round
        for d in g.get("sent_deals") or []:
            state[d["sku"]] = {"discount": d["discount"], "price": d.get("price"),
                               "ts": time.time()}
    # A product that failed to send stays unmarked so the next round offers it
    # again; only the count is kept, and a product that keeps failing is parked
    # after MAX_RETRIES rounds so one broken item cannot loop forever.
    sent_skus = {str(d.get("sku")) for g in groups for d in (g.get("sent_deals") or [])}
    retry = dict(((state.get("__retry__") or {}).get("counts") or {}))
    parked = []
    for f in send_fails:
        sku = str(f).split("=")[0]
        if sku in sent_skus:
            retry.pop(sku, None)
            continue
        n = int(retry.get(sku, 0)) + 1
        retry[sku] = n
        if n >= MAX_RETRIES:
            state[sku] = {"ts": time.time(), "dropped_after": n}
            parked.append(f"{sku} ({n})")
            retry.pop(sku, None)
    if retry:
        state["__retry__"] = {"counts": retry, "ts": time.time()}
    else:
        state.pop("__retry__", None)
    for d in deals.values():
        top = max(top, d["discount"])
    save_state(state)

    brands = "، ".join(b for b, _ in BRANDS)
    worst = []
    if blocked_groups:
        worst.append("مجموعات اتمنعت ⚠️: " + "، ".join(blocked_groups))
    if failed_groups:
        worst.append("مجموعات فيها أخطاء: " + "، ".join(failed_groups))
    if send_fails:
        worst.append(f"⚠️ فشل إرسال {len(send_fails)}: " + "، ".join(send_fails[:3]))
    if retry or parked:
        worst.append(f"🔁 في انتظار إعادة المحاولة: {len(retry)} منتج"
                     + (f" | اتشالت بعد {MAX_RETRIES} محاولات: " + "، ".join(parked[:3])
                        if parked else ""))
    status = "سليمة ✅" if not worst else " | ".join(worst)
    summary = (
        f"🏁 انتهت جولة جوميا:\n"
        f"• الماركات: {brands}\n"
        f"• الاتجاهات: {len(per_target)} اتجاه، {pages} صفحة\n"
        f"• المنتجات المفحوصة: {scanned}\n"
        f"• عروض {MIN_DISCOUNT}%+ جديدة: {alerts} (منها {n80} فوق 80%)\n"
        f"• أعلى خصم: {top}%\n"
        f"• التغطية: بلف صفحة بصفحة على كل اتجاه، واللفة الكاملة بتخلص بعد "
        f"~{max(1, round(MAX_PAGE_CAP / max(1, PAGES_PER_TARGET)))} جولات\n"
        f"• الحالة: {status}"
    )
    tg_send(summary)
    print(summary)


def selftest_main():
    """Check the bot token can actually reach the chat; writes jumia_selftest.json."""
    import requests
    res = {"has_token": bool(TOKEN),
           "chat_ids": [c.strip() for c in CHAT_ID.split(",") if c.strip()],
           "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if TOKEN:
        try:
            r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getMe", timeout=20)
            j = r.json()
            res["getMe_ok"] = bool(j.get("ok"))
            res["bot_username"] = (j.get("result") or {}).get("username")
            if not j.get("ok"):
                res["getMe_error"] = str(j.get("description"))[:200]
        except Exception as e:
            res["getMe_error"] = str(e)[:200]
    res["send_ok"] = tg_send("\u2705 \u0628\u0648\u062a \u062c\u0648\u0645\u064a\u0627 \u0645\u062a\u0648\u0635\u0644. "
                             "\u0623\u0648\u0644 \u062c\u0648\u0644\u0629 \u0647\u062a\u0648\u0635\u0644\u0643 \u0628\u0639\u062f \u0634\u0648\u064a\u0629.")
    res["last_error"] = LAST_TG_ERROR
    res["per_chat"] = TG_RESULTS
    res["chats_ok"] = [r["chat_id"] for r in TG_RESULTS if r.get("ok")]
    res["chats_failed"] = [r["chat_id"] for r in TG_RESULTS if not r.get("ok")]
    with open("jumia_selftest.json", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    mode = (sys.argv[1] if len(sys.argv) > 1 else "scan").strip()
    if mode == "report":
        report_main()
    elif mode == "selftest":
        selftest_main()
    else:
        scan_main()
