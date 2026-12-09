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

import os
import sys

import requests

import amazon_now_bot as bot

# amazon_now_bot.py is Mohamed's file and is not edited. It sends through
# requests.post and never says what Telegram answered when a send fails, so the
# failure is invisible in the log and the same product just fails again next
# round. Wrap requests.post for the length of this process and print Telegram's
# status code and the head of its reply. Nothing else about the send changes.
_orig_post = requests.post


def _post_logging_telegram(url=None, *args, **kwargs):
    resp = _orig_post(url, *args, **kwargs)
    try:
        if "api.telegram.org" in str(url) and resp.status_code != 200:
            print("Telegram error", resp.status_code, resp.text[:160])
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
if _AREA_LABEL_IF_OTHER:
    _orig_check_area = bot.check_area

    def _check_area_labelled(page):
        _orig_check_area(page)
        try:
            if ((getattr(bot, "AREA_INFO", {}) or {}).get("bucket") or "") == "OTHER":
                bot.AREA_INFO = {"bucket": _AREA_LABEL_IF_OTHER}
                print("AREA LABEL: OTHER ->", _AREA_LABEL_IF_OTHER)
        except Exception:
            pass

    _check_area_labelled.__name__ = "check_area"
    bot.check_area = _check_area_labelled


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


if __name__ == "__main__":
    bot.main()
    sys.exit(0)
