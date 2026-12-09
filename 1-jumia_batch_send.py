#!/usr/bin/env python3
"""Send each committed b<N>_jumia.txt batch to the radar chats, spaced out, and record message ids."""
import glob, json, os, re, time
import requests


def chat_ids():
    raw = (os.environ.get("JUMIA_CHAT_ID") or os.environ.get("NOW_CHAT_ID")
           or os.environ.get("CHAT_ID") or "").strip()
    return [c.strip() for c in raw.split(",") if c.strip()]


def main():
    token = (os.environ.get("JUMIA_TELEGRAM_TOKEN") or os.environ.get("NOW_TELEGRAM_TOKEN") or "").strip()
    files = []
    for p in glob.glob("b*_jumia.txt"):
        m = re.search(r"b(\d+)_jumia\.txt$", os.path.basename(p))
        if m:
            files.append((int(m.group(1)), p))
    files.sort()
    out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "has_token": bool(token), "batches": [], "files": [p for _, p in files]}
    if not token:
        out["error"] = "no token"
    else:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        for idx, path in files:
            text = open(path, encoding="utf-8").read().strip()
            rec = {"batch": idx, "file": path, "chars": len(text), "per_chat": []}
            for cid in chat_ids():
                c = {"chat_id": cid, "ok": False}
                try:
                    r = requests.post(url, json={"chat_id": cid, "text": text,
                                                 "parse_mode": "HTML",
                                                 "disable_web_page_preview": True}, timeout=25)
                    c["http"] = r.status_code
                    c["body"] = r.text[:300]
                    if r.status_code == 200:
                        c["ok"] = True
                        try:
                            c["message_id"] = (r.json().get("result") or {}).get("message_id")
                        except Exception:
                            c["message_id"] = None
                    else:
                        c["error"] = r.text[:200]
                except Exception as e:
                    c["error"] = str(e)[:200]
                rec["per_chat"].append(c)
                print(rec["batch"], c.get("chat_id"), c.get("http"), c.get("message_id"))
                time.sleep(2)
            out["batches"].append(rec)
            time.sleep(4)
    out["message_ids"] = {str(b["batch"]): {c["chat_id"]: c.get("message_id") for c in b["per_chat"]} for b in out["batches"]}
    with open("jumia_batch_out.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out.get("message_ids"), ensure_ascii=False))


if __name__ == "__main__":
    main()
