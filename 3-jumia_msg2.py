#!/usr/bin/env python3
"""Send jumia_msg.txt through the radar bot's real send path and record the Telegram message id."""
import glob, json, os, time
import requests

MSG_FILE = "jumia_msg.txt"


def chat_ids():
    raw = (os.environ.get("JUMIA_CHAT_ID") or os.environ.get("NOW_CHAT_ID")
           or os.environ.get("CHAT_ID") or "").strip()
    return [c.strip() for c in raw.split(",") if c.strip()]


def main():
    token = (os.environ.get("JUMIA_TELEGRAM_TOKEN") or os.environ.get("NOW_TELEGRAM_TOKEN") or "").strip()
    text = (os.environ.get("JUMIA_MSG_TEXT") or "").strip()
    if not text:
        cands = sorted(glob.glob("*jumia_msg.txt"))
        try:
            text = open(cands[0] if cands else MSG_FILE, encoding="utf-8").read().strip()
        except Exception as e:
            text = ""
            print("no message file:", e)
    out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "has_token": bool(token),
           "chars": len(text), "text": text, "per_chat": []}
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
                rec["body"] = r.text[:400]
                if r.status_code == 200:
                    rec["ok"] = True
                    try:
                        j = r.json()
                        rec["message_id"] = (j.get("result") or {}).get("message_id")
                        rec["message_date"] = (j.get("result") or {}).get("date")
                    except Exception as e:
                        rec["message_id"] = None
                        rec["parse_error"] = str(e)[:120]
                else:
                    rec["error"] = r.text[:200]
            except Exception as e:
                rec["error"] = str(e)[:200]
            out["per_chat"].append(rec)
            print(rec)
    out["chats_ok"] = [c["chat_id"] for c in out["per_chat"] if c.get("ok")]
    out["chats_failed"] = [c["chat_id"] for c in out["per_chat"] if not c.get("ok")]
    out["message_ids"] = {c["chat_id"]: c.get("message_id") for c in out["per_chat"]}
    with open("jumia_msg_out.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False)[:400])


if __name__ == "__main__":
    main()
