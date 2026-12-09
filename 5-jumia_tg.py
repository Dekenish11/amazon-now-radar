#!/usr/bin/env python3
"""Report which Telegram bot the token belongs to and which chats have messaged it."""
import json, os, time
import requests


def main():
    token = (os.environ.get("JUMIA_TELEGRAM_TOKEN") or os.environ.get("NOW_TELEGRAM_TOKEN") or "").strip()
    out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "has_token": bool(token),
           "configured_chat_ids": [c.strip() for c in ((os.environ.get("JUMIA_CHAT_ID") or os.environ.get("NOW_CHAT_ID") or os.environ.get("CHAT_ID") or "").split(",")) if c.strip()],
           "chats": [], "errors": []}
    if not token:
        out["errors"].append("no token in env")
    else:
        base = f"https://api.telegram.org/bot{token}"
        try:
            r = requests.get(base + "/getMe", timeout=20)
            j = r.json()
            out["getMe_http"] = r.status_code
            out["getMe_ok"] = bool(j.get("ok"))
            out["bot"] = j.get("result")
        except Exception as e:
            out["errors"].append("getMe: " + str(e)[:150])
        try:
            r = requests.get(base + "/getWebhookInfo", timeout=20)
            j = r.json()
            out["webhook"] = {"ok": bool(j.get("ok")), "url": (j.get("result") or {}).get("url"),
                              "pending": (j.get("result") or {}).get("pending_update_count")}
        except Exception as e:
            out["errors"].append("getWebhookInfo: " + str(e)[:150])
        try:
            r = requests.get(base + "/getUpdates", params={"limit": 100, "timeout": 0}, timeout=30)
            j = r.json()
            out["getUpdates_http"] = r.status_code
            out["getUpdates_ok"] = bool(j.get("ok"))
            if not j.get("ok"):
                out["errors"].append("getUpdates: " + str(j)[:250])
            seen = {}
            for u in (j.get("result") or []):
                m = u.get("message") or u.get("edited_message") or u.get("channel_post") or {}
                ch = m.get("chat") or {}
                cid = ch.get("id")
                if cid is None:
                    continue
                rec = seen.setdefault(cid, {"chat_id": cid, "type": ch.get("type"),
                                            "username": ch.get("username"),
                                            "first_name": ch.get("first_name"),
                                            "last_name": ch.get("last_name"),
                                            "title": ch.get("title"),
                                            "messages": 0, "sample": None, "last_date": None})
                rec["messages"] += 1
                rec["last_date"] = m.get("date")
                if not rec["sample"]:
                    rec["sample"] = str(m.get("text") or "")[:80]
            out["chats"] = sorted(seen.values(), key=lambda x: x.get("last_date") or 0, reverse=True)
            out["update_count"] = len(j.get("result") or [])
        except Exception as e:
            out["errors"].append("getUpdates: " + str(e)[:150])
    out["configured_id_found"] = [c for c in out["configured_chat_ids"] if any(str(x.get("chat_id")) == c for x in out["chats"])]
    with open("jumia_tg_out.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False)[:1500])


if __name__ == "__main__":
    main()
