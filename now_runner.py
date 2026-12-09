#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run amazon_now_bot.py as it is, with subscribers in the loop.

amazon_now_bot.py is Mohamed's own file and stays byte-for-byte unchanged.
This runner imports it and wraps two of its functions so that:

  * deal alerts go to the owner chats **and** every subscriber, and
  * round summaries and cookie-renewal warnings go to the owner chats only,
    so a subscriber gets offers and nothing else.

NOW_CHAT_ID carries the full list (owners first, then subscribers) and
NOW_OWNER_CHAT_ID carries just the owners; both are set by tg_subs.py
export-env from the repo Secret plus the private subscriber store.
"""

import json
import os
import sys
import time

import requests

import amazon_now_bot as bot

# amazon_now_bot.py is Mohamed's file and is not edited. It sends through
# requests.post and never says what Telegram answered when a send fails, so the
# failure is invisible in the log and the same product just fails again next
# round. Wrap requests.post for the length of this process and print Telegram's
# status code and the head of its reply. Nothing else about the send changes.
_orig_post = requests.post


_SENT_THIS_RUN = [0]


def _post_logging_telegram(url=None, *args, **kwargs):
    resp = _orig_post(url, *args, **kwargs)
    try:
        if "api.telegram.org" in str(url):
            if resp.status_code != 200:
                print("Telegram error", resp.status_code, resp.text[:160])
            elif "sendPhoto" in str(url):
                # One accepted photo send is one offer that really went out. The
                # runner keeps its own count so a round can still say how many
                # offers it sent when the bot never writes its own round stats.
                _SENT_THIS_RUN[0] += 1
    except Exception:
        pass
    return resp


requests.post = _post_logging_telegram


# The delivery area label. check_area() in amazon_now_bot.py knows Alexandria
# keywords and Cairo/Giza keywords, so a Nasr City session reads as OTHER
# because "مدينة نصر" is not on either list. His file stays untouched, so the
# relabel happens here, and only for a workflow that asks for it: set
# NOW_AREA_LABEL_IF_OTHER to the name that should stand in for OTHER.
# ALEXANDRIA is never relabelled - that reading means the wrong cookie was
# supplied and it has to stay loud.
_AREA_LABEL_IF_OTHER = (os.environ.get("NOW_AREA_LABEL_IF_OTHER") or "").strip()

# The other half of that. A session saved while the site was set to another
# city reads as that city, not as OTHER, and the round would then scan and send
# another city's offers under this city's name. NOW_REQUIRE_BUCKET names the one
# reading this workflow may run in; anything else aborts the round before a
# single offer goes out, and tells the owners once instead of every half hour.
_REQUIRE_BUCKET = (os.environ.get("NOW_REQUIRE_BUCKET") or "").strip().upper()
_RUN_ID = (os.environ.get("GITHUB_RUN_ID") or "").strip()


def _abort_wrong_area(bucket):
    try:
        os.makedirs("addr3", exist_ok=True)
        with open(os.path.join("addr3", "abort_area.txt"), "w", encoding="utf-8") as fh:
            fh.write("%s %s %s\n" % (_RUN_ID, getattr(bot, "SCAN_GROUP", ""), bucket))
    except Exception as e:
        print("could not write the area marker:", e)
    token = (os.environ.get("NOW_TELEGRAM_TOKEN") or "").strip()
    owners = (os.environ.get("NOW_OWNER_CHAT_ID") or bot.CHAT_ID or "").strip()
    want = _AREA_LABEL_IF_OTHER or "مدينة نصر"
    text = ("⚠️ Amazon Now (%s):\n"
            "• الكوكيز محفوظة على عنوان مختلف (%s).\n"
            "• الجولة لم تُشغّل، فلم تُرسل عروض مدينة أخرى باسم %s.\n"
            "• احفظ الكوكيز من جديد والعنوان متظبط على %s.") % (want, bucket, want, want)
    for cid in [c.strip() for c in owners.split(",") if c.strip()]:
        try:
            requests.post("https://api.telegram.org/bot%s/sendMessage" % token,
                          json={"chat_id": cid, "text": text}, timeout=20)
        except Exception as e:
            print("area warning send failed:", e)
    print("ABORT: delivery area is %r, expected %r - round not run" % (bucket, _REQUIRE_BUCKET))
    sys.stdout.flush()
    os._exit(3)


if _AREA_LABEL_IF_OTHER or _REQUIRE_BUCKET:
    _orig_check_area = bot.check_area

    def _check_area_guarded(page):
        _orig_check_area(page)
        try:
            bucket = ((getattr(bot, "AREA_INFO", {}) or {}).get("bucket") or "")
        except Exception:
            bucket = ""
        if _REQUIRE_BUCKET and bucket != _REQUIRE_BUCKET:
            _abort_wrong_area(bucket)
        if _AREA_LABEL_IF_OTHER and bucket == "OTHER":
            bot.AREA_INFO = {"bucket": _AREA_LABEL_IF_OTHER}
            print("AREA LABEL: OTHER ->", _AREA_LABEL_IF_OTHER)

    _check_area_guarded.__name__ = "check_area"
    bot.check_area = _check_area_guarded


def _owners_only(fn):
    owners = (os.environ.get("NOW_OWNER_CHAT_ID") or "").strip()
    if not owners:
        return fn

    def wrapper(*args, **kwargs):
        everyone = bot.CHAT_ID
        bot.CHAT_ID = owners  # the wrapped function reads this global itself
        try:
            return fn(*args, **kwargs)
        finally:
            bot.CHAT_ID = everyone

    wrapper.__name__ = getattr(fn, "__name__", "wrapped")
    return wrapper


bot.send_round_summary = _owners_only(bot.send_round_summary)
bot.maybe_send_cookie_alert = _owners_only(bot.maybe_send_cookie_alert)


# The round's record must survive a round that is killed. amazon_now_bot.py
# writes its state file only at the end of a round, so a job timeout or a
# cancellation loses every offer it already sent and the next round sends them
# again. His file stays untouched: record_deal_keys() is the point where a send
# has just been accepted, so wrap it, save the state right there, and let the
# background checkpointer push it to origin every couple of minutes.
import state_ckpt

CKPT = state_ckpt.Checkpointer([bot.STATE_FILE], interval=120, label="now-" + str(bot.SCAN_GROUP))

_orig_record_deal_keys = bot.record_deal_keys


def _record_deal_keys_and_save(sent_deals, *args, **kwargs):
    _orig_record_deal_keys(sent_deals, *args, **kwargs)
    try:
        bot.save_sent(sent_deals)
        CKPT.touch()
    except Exception as e:
        print("state save after send failed:", e)


bot.record_deal_keys = _record_deal_keys_and_save


# A round's numbers must belong to that round. The bot writes __LAST_STATS__ at
# the end of a round; when it does not reach that line, the state file keeps the
# PREVIOUS round's block and the summary prints it as this round's result. So
# every stats write is tagged with the run, and at exit the runner fills in its
# own counts if the tag is missing.
_orig_save_stats = bot.save_stats


def _save_stats_tagged(stats_dict, sent_deals=None, *args, **kwargs):
    try:
        if isinstance(stats_dict, dict):
            stats_dict["run_id"] = _RUN_ID
            stats_dict["stats_written_at"] = int(time.time())
            stats_dict["stats_source"] = "bot"
    except Exception:
        pass
    return _orig_save_stats(stats_dict, sent_deals, *args, **kwargs)


bot.save_stats = _save_stats_tagged


def _ensure_round_stats():
    try:
        with open(bot.STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as e:
        print("stats: state file unreadable at exit:", e)
        return
    if not isinstance(data, dict):
        return
    st = data.get("__LAST_STATS__") or {}
    if str(st.get("run_id") or "") == _RUN_ID:
        return
    data["__LAST_STATS__"] = {
        "run_id": _RUN_ID,
        "stats_source": "runner",
        "group": getattr(bot, "SCAN_GROUP", ""),
        "area": ((getattr(bot, "AREA_INFO", {}) or {}).get("bucket") or "NOT_CHECKED"),
        "sent": _SENT_THIS_RUN[0],
        "items": None,
        "max_disc": None,
        "session_healthy": True,
        "note": "the bot did not write its own round stats; these are the runner's own counts",
    }
    tmp = bot.STATE_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, bot.STATE_FILE)
        print("stats: bot wrote none this round, runner wrote its own counts (sent=%d)" % _SENT_THIS_RUN[0])
    except Exception as e:
        print("stats: could not write the runner's own counts:", e)


if __name__ == "__main__":
    CKPT.start()
    try:
        bot.main()
    finally:
        _ensure_round_stats()
        CKPT.flush()
        CKPT.stop()
    sys.exit(0)
