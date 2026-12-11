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
# keywords and one Cairo/Giza bucket, so a session saved on a city it does not
# name reads as OTHER. His file stays untouched, so the relabel happens here,
# and only for a workflow that asks for it: NOW_AREA_LABEL_IF_OTHER stands in
# for OTHER, and NOW_AREA_LABEL_IF_GIZA stands in for a header that names Giza.
# ALEXANDRIA is never relabelled - that reading means the wrong cookie was
# supplied and it has to stay loud.
_AREA_LABEL_IF_OTHER = (os.environ.get("NOW_AREA_LABEL_IF_OTHER") or "").strip()

# Giza needs more than a relabel. check_area() puts a Giza header in the same
# CAIRO_OR_GIZA bucket as a Cairo one, so the bucket alone cannot tell the two
# apart, and a Cairo jar would then scan Cairo and print Giza. With
# NOW_AREA_REQUIRE_GIZA=1 the header text is read directly: it has to name Giza
# and must not name Cairo, and only then is the area relabelled.
_REQUIRE_GIZA = (os.environ.get("NOW_AREA_REQUIRE_GIZA") or "").strip()
_AREA_LABEL_IF_GIZA = (os.environ.get("NOW_AREA_LABEL_IF_GIZA") or "").strip()

_GIZA_KEYS = (
    "giza", "الجيزة", "جيزة", "الدقي", "dokki", "المهندسين", "mohandessin",
    "الهرم", "haram", "فيصل", "faisal", "اكتوبر", "أكتوبر", "october",
    "الشيخ زايد", "sheikh zayed", "حدائق الاهرام", "حدائق الأهرام", "العجوزة",
    "agouza", "إمبابة", "امبابة", "imbaba", "بولاق", "boulaq", "منيب", "moneeb",
)
# Words that mean the session is on Cairo, not Giza. "مصر" alone is left out on
# purpose: it appears in too much page furniture to be a safe signal.
_CAIRO_KEYS = (
    "cairo", "القاهرة", "مدينة نصر", "nasr city", "المعادي", "maadi",
    "مصر الجديدة", "heliopolis", "التجمع", "new cairo", "شبرا", "shubra",
    "الزمالك", "zamalek", "وسط البلد", "downtown", "مصر القديمة",
)


def _area_header_text(page):
    """The delivery-location text the bot's own check_area() reads, verbatim."""
    try:
        return (page.evaluate(
            "() => { const s = ['#glow-ingress-block','#nav-global-location-slot','#nav-global-location-popover-link','[id*=glow-ingress]','[data-csa-c-content-id*=location]']; "
            "for (const q of s) { const e = document.querySelector(q); if (e && e.innerText && e.innerText.trim()) return e.innerText.trim(); } return ''; }"
        ) or "")
    except Exception:
        return ""

# The other half of that. A session saved while the site was set to another
# city reads as that city, not as OTHER, and the round would then scan and send
# another city's offers under this city's name. NOW_REQUIRE_BUCKET names the one
# reading this workflow may run in; anything else aborts the round before a
# single offer goes out, and tells the owners once instead of every half hour.
_REQUIRE_BUCKET = (os.environ.get("NOW_REQUIRE_BUCKET") or "").strip().upper()
_RUN_ID = (os.environ.get("GITHUB_RUN_ID") or "").strip()


def _abort_wrong_area(bucket, header_text=""):
    try:
        os.makedirs("addr3", exist_ok=True)
        with open(os.path.join("addr3", "abort_area.txt"), "w", encoding="utf-8") as fh:
            fh.write("%s %s %s\n" % (_RUN_ID, getattr(bot, "SCAN_GROUP", ""), bucket))
    except Exception as e:
        print("could not write the area marker:", e)
    token = (os.environ.get("NOW_TELEGRAM_TOKEN") or "").strip()
    owners = (os.environ.get("NOW_OWNER_CHAT_ID") or bot.CHAT_ID or "").strip()
    want = _AREA_LABEL_IF_OTHER or _AREA_LABEL_IF_GIZA or "الجيزة"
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
    if header_text:
        print("ABORT: header_len=%d giza=%r cairo=%r"
              % (len(header_text),
                 any(k in header_text for k in _GIZA_KEYS),
                 any(k in header_text for k in _CAIRO_KEYS)))
    sys.stdout.flush()
    os._exit(3)


if _AREA_LABEL_IF_OTHER or _REQUIRE_BUCKET or _REQUIRE_GIZA:
    _orig_check_area = bot.check_area

    def _check_area_guarded(page):
        _orig_check_area(page)
        try:
            bucket = ((getattr(bot, "AREA_INFO", {}) or {}).get("bucket") or "")
        except Exception:
            bucket = ""
        if _REQUIRE_BUCKET and bucket != _REQUIRE_BUCKET:
            _abort_wrong_area(bucket)
        if _REQUIRE_GIZA:
            txt = _area_header_text(page).lower()
            if not any(k in txt for k in _GIZA_KEYS) or any(k in txt for k in _CAIRO_KEYS):
                _abort_wrong_area(bucket, txt)
            bot.AREA_INFO = {"bucket": _AREA_LABEL_IF_GIZA or "الجيزة"}
            print("AREA LABEL: %s -> %s" % (bucket, bot.AREA_INFO["bucket"]))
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


# Three products he asked to stop seeing in the Amazon Now alerts. The skip sits
# at the send itself so every area (Alexandria, Cairo, Giza) obeys it, and a
# skipped product is not counted as sent and not written to the state file:
# delete its ASIN here and a later round can send it again.
NO_SEND_ASINS = {"B07YP1DG5T", "B0BVBQN7WN", "B08WJNQFVH"}

_orig_send_telegram_deal = bot.send_telegram_deal


def _send_telegram_deal_skipping_no_send(caption, img_url="", buttons=None):
    blob = (str(caption or "") + " " + json.dumps(buttons or [], ensure_ascii=False)).upper()
    for asin in NO_SEND_ASINS:
        if asin.upper() in blob:
            print("SKIP: %s is on the no-send list, offer not sent" % asin)
            return False
    return _orig_send_telegram_deal(caption, img_url=img_url, buttons=buttons)


bot.send_telegram_deal = _send_telegram_deal_skipping_no_send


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
