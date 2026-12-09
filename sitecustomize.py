# Records every Telegram sendMessage call this process makes, without changing
# the bot's own code. PYTHONPATH puts this directory first, so Python imports
# this file at startup and the wrapper is in place before the bot runs.
import atexit
import json
import os
import time

_OUT = (os.environ.get("TG_RECEIPTS_OUT") or "").strip()
_RECS = []


def _dump():
    if not _OUT:
        return
    try:
        with open(_OUT, "w", encoding="utf-8") as f:
            json.dump({"ts": int(time.time()), "receipts": _RECS}, f,
                      ensure_ascii=False, indent=1)
        print("receipts written:", _OUT, len(_RECS))
    except Exception as e:
        print("receipts dump failed:", e)


def _record(url, kw, r):
    try:
        if "api.telegram.org" not in str(url):
            return
        body = kw.get("json") or kw.get("data") or {}
        rec = {"ts": int(time.time()), "status": getattr(r, "status_code", None)}
        cid = body.get("chat_id") if isinstance(body, dict) else None
        rec["chat"] = str(cid)[-3:] if cid else None
        try:
            cap = body.get("caption") or body.get("text") or ""
            if cap:
                rec["caption"] = str(cap)[:600]
            rec["photo"] = bool(body.get("photo"))
        except Exception:
            pass
        if getattr(r, "status_code", 0) == 200:
            try:
                rec["message_id"] = (r.json().get("result") or {}).get("message_id")
            except Exception:
                rec["message_id"] = None
        else:
            try:
                rec["error"] = r.text[:160]
            except Exception:
                rec["error"] = "no body"
        _RECS.append(rec)
        # One flushed line per send: the bots buffer stdout, so without this
        # a round's sends all land in the log at the moment the process exits
        # and the send time cannot be read back from the log.
        print("tg-send ts=%s chat=%s status=%s text=%s" % (
            rec.get("ts"), rec.get("chat"), rec.get("status"),
            str(rec.get("caption") or "").replace("\n", " ")[:60]), flush=True)
    except Exception:
        pass


def _install():
    import requests
    orig_post = requests.post
    orig_session_post = requests.Session.post

    def post(url, *a, **kw):
        r = orig_post(url, *a, **kw)
        _record(url, kw, r)
        return r

    def session_post(self, url, *a, **kw):
        r = orig_session_post(self, url, *a, **kw)
        _record(url, kw, r)
        return r

    requests.post = post
    requests.Session.post = session_post
    atexit.register(_dump)


try:
    _install()
except Exception as e:  # never break the bot because of receipts
    print("receipts install failed:", e)
