#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jumia Egypt reachability probe (run on GitHub Actions).

Checks whether a plain HTTP client and a headful Playwright Chromium can
reach jumia.com.eg from the runner IP, and whether the catalog JSON endpoint
(/<brand>/?q=<term>&ajax=true) answers with product data.

Writes jumia_probe_out.json in the repo root so the result can be read
without downloading workflow logs.
"""
import json
import os
import sys
import time

BASE = "https://www.jumia.com.eg"
OUT = "jumia_probe_out.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
RESULT = {"mode": sys.argv[1] if len(sys.argv) > 1 else "all", "steps": []}


def add(step, **kw):
    row = {"step": step, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    row.update(kw)
    RESULT["steps"].append(row)
    print(json.dumps(row, ensure_ascii=False)[:600])


def save():
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(RESULT, f, ensure_ascii=False, indent=1)


def probe_http():
    import requests
    for url in [f"{BASE}/lc-waikiki/", f"{BASE}/lc-waikiki/?q=jacket&ajax=true"]:
        try:
            r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "ar-EG,ar;q=0.9,en;q=0.8"},
                             timeout=30)
            body = r.text
            add("http", url=url, status=r.status_code, len=len(body),
                cf=("Just a moment" in body), head=body[:160].replace("\n", " "))
        except Exception as e:
            add("http", url=url, error=str(e)[:200])
        save()


def probe_browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, args=[
            "--disable-blink-features=AutomationControlled", "--no-sandbox"])
        ctx = browser.new_context(
            locale="ar-EG", timezone_id="Africa/Cairo",
            viewport={"width": 1366, "height": 900}, user_agent=UA)
        ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        page = ctx.new_page()
        t0 = time.time()
        try:
            page.goto(f"{BASE}/lc-waikiki/", wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            add("browser_goto_error", error=str(e)[:300])
        cleared = False
        for i in range(24):
            try:
                title = page.title()
            except Exception:
                title = ""
            if "just a moment" not in title.lower() and title:
                cleared = True
                break
            page.wait_for_timeout(2500)
        add("browser_landing", title=title[:120], cleared=cleared,
            seconds=round(time.time() - t0, 1),
            cards=page.evaluate("() => document.querySelectorAll('article.prd').length"))
        save()

        js = """async (u) => {
            const t0 = performance.now();
            const r = await fetch(u, {headers: {'Accept': 'application/json'}});
            const text = await r.text();
            let n = null, found = null, sample = null, parsed = false;
            try { const j = JSON.parse(text); const vd = j.viewData || {};
                  const p = vd.products || []; parsed = true; n = p.length;
                  found = vd.productsFoundText || null;
                  sample = p.slice(0, 3).map(x => ({brand: x.brand, name: x.name,
                      disc: x.prices && x.prices.discount,
                      price: x.prices && x.prices.price,
                      old: x.prices && x.prices.oldPrice}));
            } catch (e) { parsed = false; }
            return {status: r.status, ct: r.headers.get('content-type') || '',
                    parsed: parsed, n: n, found: found, sample: sample,
                    ms: Math.round(performance.now() - t0), head: text.slice(0, 120)};
        }"""
        for url in [f"{BASE}/lc-waikiki/?q=jacket&ajax=true",
                    f"{BASE}/defacto/?q=pants&ajax=true",
                    f"{BASE}/colin-s/?q=pants&ajax=true",
                    f"{BASE}/lc-waikiki/?q=pants&page=3&ajax=true"]:
            try:
                add("browser_ajax", url=url, **(page.evaluate(js, url) or {}))
            except Exception as e:
                add("browser_ajax", url=url, error=str(e)[:200])
            save()
        browser.close()


if __name__ == "__main__":
    mode = RESULT["mode"]
    if mode in ("http", "all"):
        probe_http()
    if mode in ("browser", "all"):
        probe_browser()
    save()
    print("PROBE DONE")
