#!/usr/bin/env python3
"""Send each Jumia offer as its own Telegram photo message with caption + product link."""
import glob, json, os, time
import requests

STATE = "jumia_sent_items.json"


def chat_ids():
    raw = (os.environ.get("JUMIA_CHAT_ID") or os.environ.get("NOW_CHAT_ID")
           or os.environ.get("CHAT_ID") or "").strip()
    return [c.strip() for c in raw.split(",") if c.strip()]


def load_items():
    p = sorted(glob.glob("*jumia_items.json"))
    if not p:
        return []
    return json.load(open(p[0], encoding="utf-8")).get("items") or []


def main():
    token = (os.environ.get("JUMIA_TELEGRAM_TOKEN") or os.environ.get("NOW_TELEGRAM_TOKEN") or "").strip()
    items = load_items()
    sent = set()
    if os.path.exists(STATE):
        try:
            sent = set(json.load(open(STATE, encoding="utf-8")).get("sent") or [])
        except Exception:
            sent = set()
    out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "has_token": bool(token),
           "items": len(items), "skipped_already_sent": 0, "results": []}
    if not token:
        out["error"] = "no token"
    else:
        photo_url = f"https://api.telegram.org/bot{token}/sendPhoto"
        text_url = f"https://api.telegram.org/bot{token}/sendMessage"
        for it in items:
            sku = it.get("sku") or it.get("url")
            if sku in sent:
                out["skipped_already_sent"] += 1
                continue
            name = (it.get("name") or "")[:90]
            price = it.get("price")
            disc = it.get("disc")
            url = it.get("url") or ""
            img = it.get("img") or ""
            cap = (f"<b>{name}</b>\n"
                   f"💰 {price:,.0f} ج" + (f" — شارة خصم {disc}% (النسبة دي شارة جوميا على الصفحة)" if disc else "") + "\n"
                   f"🔗 {url}")
            rec = {"sku": sku, "name": name, "per_chat": []}
            for cid in chat_ids():
                c = {"chat_id": cid, "ok": False}
                try:
                    if img:
                        r = requests.post(photo_url, data={"chat_id": cid, "photo": img,
                                                           "caption": cap, "parse_mode": "HTML"},
                                          timeout=30)
                        c["method"] = "sendPhoto"
                    else:
                        r = requests.post(text_url, data={"chat_id": cid, "text": cap,
                                                          "parse_mode": "HTML",
                                                          "disable_web_page_preview": False},
                                          timeout=25)
                        c["method"] = "sendMessage"
                    c["http"] = r.status_code
                    if r.status_code == 200:
                        c["ok"] = True
                        try:
                            c["message_id"] = (r.json().get("result") or {}).get("message_id")
                        except Exception:
                            c["message_id"] = None
                    else:
                        c["error"] = r.text[:160]
                        if c["method"] == "sendPhoto":
                            r2 = requests.post(text_url, data={"chat_id": cid,
                                                               "text": cap + "\n(الصورة مش راضية تتحمل)",
                                                               "parse_mode": "HTML"}, timeout=25)
                            c["fallback_http"] = r2.status_code
                            if r2.status_code == 200:
                                c["ok"] = True
                                c["method"] = "sendMessage-fallback"
                                try:
                                    c["message_id"] = (r2.json().get("result") or {}).get("message_id")
                                except Exception:
                                    c["message_id"] = None
                except Exception as e:
                    c["error"] = str(e)[:160]
                rec["per_chat"].append(c)
                time.sleep(1.5)
            if any(c.get("ok") for c in rec["per_chat"]):
                sent.add(sku)
            out["results"].append(rec)
            print(rec["sku"], [ (c.get("chat_id"), c.get("http"), c.get("message_id")) for c in rec["per_chat"] ])
            time.sleep(2.0)
    out["sent_now"] = len([r for r in out["results"] if any(c.get("ok") for c in r["per_chat"])])
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"sent": sorted(sent)}, f, ensure_ascii=False, indent=1)
    with open("jumia_photo_out.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("sent_now", out["sent_now"], "skipped", out["skipped_already_sent"])


if __name__ == "__main__":
    main()
