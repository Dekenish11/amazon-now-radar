#!/usr/bin/env python3
"""Relay jumia_say.txt to the radar's Telegram chats (used when the scan runs elsewhere)."""
import json, os, time
import requests

MSG_FILE = "jumia_say.txt"


def chat_ids():
    raw = (os.environ.get("JUMIA_CHAT_ID") or os.environ.get("NOW_CHAT_ID")
           or os.environ.get("CHAT_ID") or "").strip()
    return [c.strip() for c in raw.split(",") if c.strip()]


def main():
    token = (os.environ.get("JUMIA_TELEGRAM_TOKEN") or os.environ.get("NOW_TELEGRAM_TOKEN") or "").strip()
    try:
        text = open(MSG_FILE, encoding="utf-8").read().strip()
    except Exception as e:
        text = ""
        print("no message file:", e)
    out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "has_token": bool(token),
           "chars": len(text), "per_chat": [], "text_head": text[:160]}
    if not token or not text:
        out["error"] = "missing token or message text"
    else:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        for cid in chat_ids():
            rec = {"chat_id": cid, "ok": False}
            try:
                r = requests.post(url, json={"chat_id": cid, "text": text, "parse_mode": "HTML",
                                             "disable_web_page_preview": True}, timeout=25)
                rec["http"] = r.status_code
                if r.status_code == 200:
                    rec["ok"] = True
                else:
                    rec["error"] = r.text[:200]
            except Exception as e:
                rec["error"] = str(e)[:200]
            out["per_chat"].append(rec)
            print(rec)
    out["chats_ok"] = [c["chat_id"] for c in out["per_chat"] if c.get("ok")]
    out["chats_failed"] = [c["chat_id"] for c in out["per_chat"] if not c.get("ok")]
    with open("jumia_say_out.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False)[:300])


if __name__ == "__main__":
    main()
