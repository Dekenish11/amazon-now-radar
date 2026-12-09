#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Post Jumia deals as photo messages, one message per product.

Each message carries the product photo, a short caption and a button that
opens the offer. The send list is the one every other radar uses: the owner
chats, the Jumia channel and every subscriber, read through tg_subs from the
private subscriber store, so no chat id appears in this public repo or in its
logs.

Every chat is tried on its own. A dead id is reported and skipped so the
round carries on, and a product whose photo Telegram refuses still goes out
as a text message with the link.

Usage
  python jumia_offer.py --source jumia_items.json [--limit N] [--gap 0.5]
  python jumia_offer.py --dry-run
"""

import argparse
import json
import os
import sys
import time

import tg_subs

BOT = "jumia"
CAPTION_LIMIT = 1020


def load_items(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    items = data.get("items") if isinstance(data, dict) else data
    return [i for i in (items or []) if isinstance(i, dict)]


def audience(bot=BOT):
    """Owner chats first, then the channel, then subscribers, deduplicated."""
    ids = list(tg_subs.owner_ids(bot))
    try:
        store = tg_subs.load_store()
        ids += tg_subs.target_ids(store, bot)
        ids += [str(c.get("id")) for c in tg_subs.bot_bucket(store, bot)["chats"]
                if c.get("id") is not None]
    except Exception as e:
        tg_subs.warn(f"{bot}: subscriber store unreadable ({type(e).__name__}); "
                     f"sending to the owner chats only")
    seen = []
    for cid in ids:
        if cid and cid not in seen:
            seen.append(cid)
    return seen


def caption_for(item):
    name = (item.get("name") or "").strip() or "عرض جوميا"
    lines = [f"🛒 {name}"[:200]]
    price = item.get("price")
    if price not in (None, ""):
        try:
            lines.append(f"السعر: {float(price):,.0f} جنيه")
        except (TypeError, ValueError):
            lines.append(f"السعر: {price}")
    disc = item.get("disc")
    if disc not in (None, "", 0, "0"):
        lines.append(f"خصم: {disc}%")
    return "\n".join(lines)[:CAPTION_LIMIT]


def send_item(token, cid, item):
    """Photo first, text as the fallback; never raises."""
    url = (item.get("url") or "").strip()
    img = (item.get("img") or "").strip()
    caption = caption_for(item)
    markup = {"inline_keyboard": [[{"text": "افتح العرض", "url": url}]]} if url else None

    if img:
        payload = {"chat_id": cid, "photo": img, "caption": caption}
        if markup:
            payload["reply_markup"] = markup
        res = tg_subs.tg(token, "sendPhoto", **payload)
        if res.get("ok"):
            return True, "photo", (res.get("result") or {}).get("message_id")

    text = caption + (f"\n{url}" if url else "")
    payload = {"chat_id": cid, "text": text, "disable_web_page_preview": False}
    if markup:
        payload["reply_markup"] = markup
    res = tg_subs.tg(token, "sendMessage", **payload)
    if res.get("ok"):
        return True, "text", (res.get("result") or {}).get("message_id")
    return False, str(res.get("description") or "failed")[:120], None


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="jumia_items.json")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--gap", type=float, default=0.5)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    cfg = tg_subs.BOTS[BOT]
    token = (os.environ.get(cfg["token_env"]) or "").strip()
    if not token:
        print(f"{BOT}: no token in {cfg['token_env']}")
        return 1

    items = load_items(args.source)
    if args.limit:
        items = items[:args.limit]
    if not items:
        print(f"{BOT}: no items in {args.source}")
        return 0

    cids = audience()
    if not cids:
        print(f"{BOT}: nobody to send to")
        return 1
    for cid in cids:
        print(f"::add-mask::{cid}")
    print(f"{BOT}: {len(items)} offer(s) to {len(cids)} chat(s)")
    if args.dry_run:
        for item in items:
            print(f"  would send {item.get('sku') or ''} {caption_for(item)!r}")
        return 0

    sent = failed = 0
    for item in items:
        for cid in cids:
            ok, how, msg_id = send_item(token, cid, item)
            label = tg_subs.mask(cid)
            if ok:
                sent += 1
                print(f"  {label} {item.get('sku') or ''} -> {how} message {msg_id}")
            else:
                failed += 1
                print(f"  {label} {item.get('sku') or ''} failed: {how}")
            time.sleep(max(args.gap, 0))
    print(f"{BOT}: {sent} delivered, {failed} failed")
    return 0 if sent else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
