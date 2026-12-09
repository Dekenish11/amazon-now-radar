#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Subscriber hub for the deal radar Telegram bots.

Anyone who opens a bot's t.me link and presses Start is added here and from
then on receives that bot's alerts. The chat ids live in a **private** GitHub
repo (SUBS_REPO), never in this public repo, its commits or its logs.
SUBS_TOKEN is a repo Secret holding a token that can read and write that one
private repo.

Modes
  botinfo                  each bot's @username, t.me link and webhook state
  poll --bot BOT           clear any webhook, read getUpdates, add /start,
                           drop /stop, answer both
  export-env --bot BOT     append "<CHAT_ENV>=<owners>,<subscribers>" to
                           $GITHUB_ENV so the radar scripts reach everyone
  healthcheck --bot BOT    drop chats Telegram says are blocked or deleted
  list                     masked summary of the store

Bots
  now        Amazon Now radar   NOW_TELEGRAM_TOKEN        NOW_CHAT_ID
  carrefour  Carrefour radar    CARREFOUR_TELEGRAM_TOKEN  CARREFOUR_CHAT_ID
  jumia      Jumia radar        JUMIA_TELEGRAM_TOKEN      JUMIA_CHAT_ID

Nothing here ever prints a full chat id: ids are masked before printing and
each one is sent to the log as ::add-mask:: so GitHub hides it anyway.
"""

import base64
import json
import os
import sys
import time

import requests

GITHUB_API = "https://api.github.com"
SUBS_REPO = (os.environ.get("SUBS_REPO") or "Dekenish11/radar-subscribers").strip()
SUBS_PATH = (os.environ.get("SUBS_PATH") or "subscribers.json").strip()
STORE_FILE = (os.environ.get("SUBS_STORE_FILE") or "").strip()  # local tests only

MAX_SUBS = 1000

BOTS = {
    "now": {
        "token_env": "NOW_TELEGRAM_TOKEN",
        "chat_env": "NOW_CHAT_ID",
        "title": "أمازون ناو",
    },
    "carrefour": {
        "token_env": "CARREFOUR_TELEGRAM_TOKEN",
        "chat_env": "CARREFOUR_CHAT_ID",
        "title": "كارفور",
    },
    "jumia": {
        "token_env": "JUMIA_TELEGRAM_TOKEN",
        "chat_env": "JUMIA_CHAT_ID",
        "title": "جوميا",
    },
}

WELCOME = {
    "now": (
        "تم الاشتراك ✅\n"
        "هتوصلك عروض أمازون ناو هنا أول ما تنزل.\n"
        "لو عايز توقف في أي وقت ابعت /stop."
    ),
    "carrefour": (
        "تم الاشتراك ✅\n"
        "هتوصلك عروض كارفور هنا أول ما تنزل.\n"
        "لو عايز توقف في أي وقت ابعت /stop."
    ),
    "jumia": (
        "تم الاشتراك ✅\n"
        "هتوصلك عروض جوميا هنا أول ما تنزل.\n"
        "لو عايز توقف في أي وقت ابعت /stop."
    ),
}
ALREADY = "انت مشترك بالفعل ✅ العروض هتوصلك هنا."
BYE = "تم الإلغاء ✅ مش هتوصلك عروض تاني.\nلو غيرت رأيك ابعت /start."
HELP = "ابعت /stop لو عايز توقف العروض، و /start لو عايز ترجع تاني."
FULL = "معلش، عدد المشتركين وصل الحد الأقصى دلوقتي."


# ---------------------------------------------------------------- small utils
def mask(value):
    s = str(value)
    if len(s) <= 6:
        return "…"
    return s[:2] + "…" + s[-2:]


def warn(msg):
    print(f"::warning::{msg}")


def owner_ids(bot):
    """The owner chat ids, straight from the repo Secret (never from the store)."""
    cfg = BOTS[bot]
    raw = (
        os.environ.get(cfg["chat_env"])
        or os.environ.get("NOW_CHAT_ID")
        or os.environ.get("CHAT_ID")
        or ""
    )
    return [c.strip() for c in raw.split(",") if c.strip()]


# ------------------------------------------------------------ store (private)
def _token():
    tok = (os.environ.get("SUBS_TOKEN") or "").strip()
    if not tok:
        raise RuntimeError("SUBS_TOKEN is not set")
    return tok


def _gh(method, url, **kw):
    headers = {
        "Authorization": "Bearer " + _token(),
        "Accept": "application/vnd.github+json",
    }
    return requests.request(method, url, headers=headers, timeout=25, **kw)


def load_store():
    if STORE_FILE:
        if not os.path.exists(STORE_FILE):
            return {"version": 1, "bots": {}}
        with open(STORE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    url = f"{GITHUB_API}/repos/{SUBS_REPO}/contents/{SUBS_PATH}"
    r = _gh("GET", url)
    if r.status_code == 404:
        return {"version": 1, "bots": {}}
    if r.status_code != 200:
        raise RuntimeError(f"store read failed: {r.status_code} {r.text[:160]}")
    d = r.json()
    store = json.loads(base64.b64decode(d.get("content") or "").decode("utf-8"))
    store["_sha"] = d.get("sha")
    return store


class StoreConflict(RuntimeError):
    """Another writer changed the store between our read and our write."""


def save_store(store):
    """Write the whole document once; a concurrent writer raises StoreConflict."""
    store = dict(store)
    sha = store.pop("_sha", None)
    text = json.dumps(store, ensure_ascii=False, indent=1, sort_keys=True)
    if STORE_FILE:
        with open(STORE_FILE, "w", encoding="utf-8") as f:
            f.write(text)
        return
    url = f"{GITHUB_API}/repos/{SUBS_REPO}/contents/{SUBS_PATH}"
    body = {"message": "subscribers update",
            "content": base64.b64encode(text.encode("utf-8")).decode()}
    if sha:
        body["sha"] = sha
    r = _gh("PUT", url, data=json.dumps(body))
    if r.status_code in (200, 201):
        store["_sha"] = (r.json().get("content") or {}).get("sha")
        return
    if r.status_code in (409, 422):
        raise StoreConflict(f"store moved under us ({r.status_code})")
    raise RuntimeError(f"store write failed: {r.status_code} {r.text[:160]}")


def update_store(mutator, tries=6):
    """Load, change, save - and redo the change if another writer wins the race.

    Two bots, the listener and the scheduled rounds all write the same small
    document, so saving the copy we loaded would silently drop whatever the
    other writer just added: a channel target, a subscriber, an offset. Every
    change therefore goes through a mutator, and on a conflict the document is
    reloaded and the same mutation is applied again to the fresh contents.
    """
    last = None
    for attempt in range(tries):
        store = load_store()
        if not mutator(store):
            return store
        try:
            save_store(store)
            return store
        except StoreConflict as e:
            last = e
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"store is contended, change not saved: {last}")


def bot_bucket(store, bot):
    bots = store.setdefault("bots", {})
    bucket = bots.setdefault(bot, {"offset": 0, "chats": [], "targets": []})
    bucket.setdefault("offset", 0)
    bucket.setdefault("chats", [])
    bucket.setdefault("targets", [])
    return bucket


def target_ids(store, bot):
    return [str(t.get("id")) for t in bot_bucket(store, bot)["targets"] if t.get("id") is not None]


def claim_item(bot, round_id, item_key, ttl_hours=6):
    """Claim one product for this round; True only for the first caller.

    The parallel scan jobs of one round post their own offers as they find
    them, so two groups can meet the same product. The claim lives in this
    private store, which is the only thing all the jobs share, and a claim is
    scoped to its round: once that round is older than ttl_hours it is dropped,
    so a real price drop can still alert in a later round.
    """
    key = str(item_key)
    rid = str(round_id)
    now = time.time()
    won = {"ok": False}

    def mutator(store):
        bucket = bot_bucket(store, bot)
        claims = bucket.get("claims") or {}
        keep = {}
        for r, v in claims.items():
            if r == rid or (now - float((v or {}).get("ts") or 0)) < ttl_hours * 3600:
                keep[r] = v
        cur = keep.get(rid) or {"ts": now, "items": {}}
        items = cur.get("items") or {}
        if key in items:
            won["ok"] = False
            return False
        items[key] = now
        cur["items"] = items
        cur["ts"] = now
        keep[rid] = cur
        bucket["claims"] = keep
        won["ok"] = True
        return True

    try:
        update_store(mutator)
    except Exception as e:
        warn(f"{bot}: could not claim {key} ({type(e).__name__}); not sending it")
        return False
    return won["ok"]


# ------------------------------------------------------------------ telegram
def tg(token, method, **params):
    url = f"https://api.telegram.org/bot{token}/{method}"
    for _ in range(3):
        try:
            r = requests.post(url, json=params, timeout=25)
        except Exception:
            time.sleep(1)
            continue
        if r.status_code == 429:
            wait = 3
            try:
                wait = int((r.json().get("parameters") or {}).get("retry_after") or 3)
            except Exception:
                pass
            time.sleep(min(wait, 30))
            continue
        try:
            return r.json()
        except Exception:
            return {"ok": False, "description": f"bad response {r.status_code}"}
    return {"ok": False, "description": "gave up after retries"}


def reply(token, cid, text):
    res = tg(token, "sendMessage", chat_id=cid, text=text, disable_web_page_preview=True)
    if res.get("ok"):
        print(f"reply to {mask(cid)}: sent")
    else:
        print(f"reply to {mask(cid)}: FAILED {str(res.get('description'))[:90]}")
    time.sleep(0.1)  # a stranger pressing Start is one message; keep it paced


# ------------------------------------------------------------------ commands
def handle_update(bot, update, store, token):
    """Handle one update. Returns True when it was a command we own."""
    msg = (update.get("message") or update.get("edited_message")
           or update.get("channel_post") or update.get("edited_channel_post") or {})
    chat = (msg.get("chat")
            or (update.get("my_chat_member") or {}).get("chat")
            or (update.get("chat_member") or {}).get("chat") or {})
    chat_type = chat.get("type")
    if chat_type in ("group", "supergroup", "channel"):
        return handle_target(bot, update, store, chat)
    if chat_type != "private":  # anything else is never a subscriber
        return False

    # A channel post forwarded into a private chat carries the channel id.
    fwd = (msg.get("forward_from_chat") or msg.get("forward_origin", {}).get("chat") or {})
    if fwd.get("type") in ("channel", "group", "supergroup") and fwd.get("id") is not None:
        return handle_target(bot, {"my_chat_member": {"chat": fwd,
                              "new_chat_member": {"status": "administrator"}}}, store, fwd)
    cid = chat.get("id")
    if cid is None:
        return False
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return False
    cmd = text.split()[0].lower().split("@")[0]

    bucket = bot_bucket(store, bot)
    chats = bucket["chats"]
    known = {str(c.get("id")) for c in chats}
    key = str(cid)

    if cmd == "/start":
        if key in known:
            reply(token, cid, ALREADY)
            return True
        entry = {
            "id": cid,
            "username": chat.get("username") or "",
            "name": " ".join(x for x in [chat.get("first_name"), chat.get("last_name")] if x)[:60],
            "added": int(time.time()),
        }

        def add_sub(st):
            b = bot_bucket(st, bot)
            if str(cid) in {str(c.get("id")) for c in b["chats"]}:
                return False
            if len(b["chats"]) >= MAX_SUBS:
                return False
            b["chats"].append(entry)
            return True

        saved = update_store(add_sub)
        now_chats = bot_bucket(saved, bot)["chats"]
        bucket["chats"] = now_chats
        if key not in {str(c.get("id")) for c in now_chats}:
            reply(token, cid, FULL)
            warn(f"{bot}: subscriber cap reached, one /start ignored")
            return True
        reply(token, cid, WELCOME[bot])
        print(f"{bot}: new subscriber {mask(cid)} (total {len(now_chats)})")
        return True

    if cmd == "/stop":
        if key in known:
            def drop_sub(st):
                b = bot_bucket(st, bot)
                kept = [c for c in b["chats"] if str(c.get("id")) != key]
                if len(kept) == len(b["chats"]):
                    return False
                b["chats"] = kept
                return True

            saved = update_store(drop_sub)
            bucket["chats"] = bot_bucket(saved, bot)["chats"]
            print(f"{bot}: subscriber {mask(cid)} removed (total {len(bucket['chats'])})")
        reply(token, cid, BYE)
        return True

    if cmd in ("/help", "/start@", "/settings"):
        reply(token, cid, HELP)
        return True

    return False


def handle_target(bot, update, store, chat):
    """A group or channel the bot was added to, or removed from.

    The owner creates the group/channel and adds the bot as admin; Telegram
    then sends the bot a my_chat_member update carrying the chat id. That id
    is what the radars post into, so it is stored per bot in the private repo
    and never in this public one.
    """
    cid = chat.get("id")
    if cid is None:
        return False
    member = update.get("my_chat_member") or update.get("chat_member") or {}
    status = str(((member.get("new_chat_member") or {}).get("status")) or "").lower()
    bucket = bot_bucket(store, bot)
    key = str(cid)
    entry = {
        "id": cid,
        "type": chat.get("type"),
        "title": (chat.get("title") or "")[:80],
        "added": int(time.time()),
    }
    if status in ("member", "administrator", "creator"):
        def add_target(st):
            b = bot_bucket(st, bot)
            if key in {str(t.get("id")) for t in b["targets"]}:
                return False
            b["targets"].append(entry)
            return True

        saved = update_store(add_target)
        bucket["targets"] = bot_bucket(saved, bot)["targets"]
        print(f"{bot}: posting target added {mask(cid)} ({chat.get('type')}, "
              f"{(chat.get('title') or '')[:40]!r})")
        return True

    if status in ("left", "kicked"):
        def drop_target(st):
            b = bot_bucket(st, bot)
            kept = [t for t in b["targets"] if str(t.get("id")) != key]
            if len(kept) == len(b["targets"]):
                return False
            b["targets"] = kept
            return True

        saved = update_store(drop_target)
        bucket["targets"] = bot_bucket(saved, bot)["targets"]
        print(f"{bot}: posting target removed {mask(cid)}")
        return True

    return False


def poll(bot):
    cfg = BOTS[bot]
    token = (os.environ.get(cfg["token_env"]) or "").strip()
    if not token:
        warn(f"{bot}: no bot token in {cfg['token_env']}; nothing polled")
        return 0
    try:
        store = load_store()
    except Exception as e:
        warn(f"{bot}: subscriber store unavailable ({type(e).__name__}: {e}); nothing polled")
        return 0

    # A webhook makes getUpdates return 409, so clear it first (no-op if unset).
    tg(token, "deleteWebhook", drop_pending_updates=False)
    info = (tg(token, "getWebhookInfo") or {}).get("result") or {}
    if info.get("url"):
        warn(f"{bot}: a webhook is still registered after deleteWebhook")

    bucket = bot_bucket(store, bot)
    offset = int(bucket.get("offset") or 0)
    handled = 0
    for _ in range(20):  # bounded: at most 20 pages of 100 updates
        res = tg(token, "getUpdates", offset=offset + 1, timeout=0, limit=100)
        if not res.get("ok"):
            warn(f"{bot}: getUpdates failed: {str(res.get('description'))[:120]}")
            break
        updates = res.get("result") or []
        if not updates:
            break
        for up in updates:
            uid = int(up.get("update_id") or 0)
            if uid > offset:
                offset = uid
            try:
                if handle_update(bot, up, store, token):
                    handled += 1
            except Exception as e:
                print(f"{bot}: update {uid} skipped ({type(e).__name__}: {e})")
        def save_offset(st, _off=offset):
            bot_bucket(st, bot)["offset"] = _off
            return True

        store = update_store(save_offset)
        if len(updates) < 100:
            break

    bucket = bot_bucket(store, bot)
    print(f"{bot}: {len(bucket['chats'])} subscriber(s), {handled} command(s) handled")
    return 0


def healthcheck(bot):
    cfg = BOTS[bot]
    token = (os.environ.get(cfg["token_env"]) or "").strip()
    if not token:
        warn(f"{bot}: no bot token; healthcheck skipped")
        return 0
    try:
        store = load_store()
    except Exception as e:
        warn(f"{bot}: subscriber store unavailable ({type(e).__name__}); healthcheck skipped")
        return 0
    bucket = bot_bucket(store, bot)
    kept, dropped = [], []
    for c in bucket["chats"]:
        res = tg(token, "getChat", chat_id=c.get("id"))
        if res.get("ok"):
            kept.append(c)
        else:
            desc = str(res.get("description") or "").lower()
            if any(w in desc for w in ("blocked", "not found", "deactivated",
                                       "chat_id is empty", "kicked", "forbidden")):
                dropped.append(c)
            else:
                kept.append(c)  # a transient error is not a dead chat
    if dropped:
        dead = {str(c.get("id")) for c in dropped}

        def drop_dead_chats(st):
            b = bot_bucket(st, bot)
            alive = [c for c in b["chats"] if str(c.get("id")) not in dead]
            if len(alive) == len(b["chats"]):
                return False
            b["chats"] = alive
            return True

        saved = update_store(drop_dead_chats)
        bucket["chats"] = bot_bucket(saved, bot)["chats"]
        for c in dropped:
            print(f"{bot}: dropped unreachable chat {mask(c.get('id'))}")

    live_targets, dead_targets = [], []
    for t in bucket["targets"]:
        res = tg(token, "getChat", chat_id=t.get("id"))
        if res.get("ok"):
            live_targets.append(t)
        else:
            desc = str(res.get("description") or "").lower()
            if any(w in desc for w in ("not found", "kicked", "forbidden", "chat_id is empty")):
                dead_targets.append(t)
            else:
                live_targets.append(t)
    if dead_targets:
        dead_ids = {str(t.get("id")) for t in dead_targets}

        def drop_dead_targets(st):
            b = bot_bucket(st, bot)
            alive = [t for t in b["targets"] if str(t.get("id")) not in dead_ids]
            if len(alive) == len(b["targets"]):
                return False
            b["targets"] = alive
            return True

        saved = update_store(drop_dead_targets)
        bucket["targets"] = bot_bucket(saved, bot)["targets"]
        for t in dead_targets:
            print(f"{bot}: dropped unreachable group/channel {mask(t.get('id'))}")

    print(f"{bot}: {len(kept)} reachable chat(s), {len(dropped)} dropped, "
          f"{len(live_targets)} group/channel target(s), {len(dead_targets)} dropped")
    return 0


def export_env(bot):
    cfg = BOTS[bot]
    chat_env = cfg["chat_env"]
    owners = owner_ids(bot)
    subs = []
    groups = []
    try:
        store = load_store()
        subs = [str(c.get("id")) for c in bot_bucket(store, bot)["chats"] if c.get("id") is not None]
        groups = target_ids(store, bot)
    except Exception as e:
        warn(f"{bot}: subscriber store unreadable ({type(e).__name__}); sending to the owner chats only")

    ids = []
    for cid in owners + groups + subs:
        if cid not in ids:
            ids.append(cid)
    for cid in ids:
        print(f"::add-mask::{cid}")

    env_file = os.environ.get("GITHUB_ENV")
    if env_file:
        with open(env_file, "a", encoding="utf-8") as f:
            f.write(f"{chat_env}={','.join(ids)}\n")
            if bot == "now":
                f.write(f"NOW_OWNER_CHAT_ID={','.join(owners)}\n")
    print(f"{bot}: {len(owners)} owner chat(s) + {len(groups)} group/channel(s) "
          f"+ {len(ids) - len(owners) - len(groups)} subscriber(s)")
    return 0


def botinfo():
    for bot, cfg in BOTS.items():
        token = (os.environ.get(cfg["token_env"]) or "").strip()
        if not token:
            print(f"{bot}: no token in {cfg['token_env']}")
            continue
        me = (tg(token, "getMe") or {}).get("result") or {}
        hook = (tg(token, "getWebhookInfo") or {}).get("result") or {}
        user = me.get("username") or ""
        print(f"{bot}: @{user} | name={me.get('first_name')!r} | "
              f"link=https://t.me/{user} | webhook={hook.get('url') or 'none'} | "
              f"pending={hook.get('pending_update_count')}")
    return 0


def raw(bot):
    """What is waiting in getUpdates, without confirming it.

    Any group or channel seen here is recorded as a posting target, which is
    how the channel id is picked up without stealing the update from the
    bot's own listener.
    """
    cfg = BOTS[bot]
    token = (os.environ.get(cfg["token_env"]) or "").strip()
    if not token:
        print(f"{bot}: no token")
        return 0
    try:
        store = load_store()
        offset = int(bot_bucket(store, bot).get("offset") or 0)
    except Exception as e:
        print(f"{bot}: store unavailable ({type(e).__name__})")
        return 0
    res = tg(token, "getUpdates", offset=offset + 1, timeout=0, limit=10)
    ups = res.get("result") or []
    print(f"{bot}: {len(ups)} pending update(s) after offset {offset}")
    for u in ups:
        msg = (u.get("message") or u.get("edited_message")
               or u.get("channel_post") or u.get("edited_channel_post") or {})
        chat = (msg.get("chat")
                or (u.get("my_chat_member") or {}).get("chat")
                or (u.get("chat_member") or {}).get("chat") or {})
        kinds = ",".join(sorted(k for k in u if k != "update_id"))
        print(f"  id={u.get('update_id')} kinds={kinds} chat={mask(chat.get('id'))} "
              f"type={chat.get('type')} text={(msg.get('text') or '')[:24]!r}")
        if chat.get("type") in ("group", "supergroup", "channel"):
            handle_target(bot, u, store, chat)
    return 0


def targets(bot, add=None, remove=None, title=""):
    """Wire a group or channel id by hand (when the add-update was missed)."""
    try:
        store = load_store()
    except Exception as e:
        warn(f"{bot}: subscriber store unavailable ({type(e).__name__})")
        return 1
    bucket = bot_bucket(store, bot)
    if add:
        entry = {"id": int(add), "type": "channel",
                 "title": title[:80], "added": int(time.time())}

        def add_target_manual(st):
            b = bot_bucket(st, bot)
            if str(add) in {str(t.get("id")) for t in b["targets"]}:
                return False
            b["targets"].append(entry)
            return True

        saved = update_store(add_target_manual)
        bucket["targets"] = bot_bucket(saved, bot)["targets"]
        print(f"{bot}: target added {mask(add)} ({title[:40]!r})")
    if remove:
        def drop_target_manual(st):
            b = bot_bucket(st, bot)
            kept = [t for t in b["targets"] if str(t.get("id")) != str(remove)]
            if len(kept) == len(b["targets"]):
                return False
            b["targets"] = kept
            return True

        saved = update_store(drop_target_manual)
        bucket["targets"] = bot_bucket(saved, bot)["targets"]
        print(f"{bot}: target removed {mask(remove)}")
    for t in bucket["targets"]:
        print(f"  target {mask(t.get('id'))} {t.get('type')} {t.get('title')!r}")
    return 0


def send_test(bot, chat, photo="", caption=""):
    """Post one message to a chat/group/channel and report the raw result."""
    cfg = BOTS[bot]
    token = (os.environ.get(cfg["token_env"]) or "").strip()
    if not token:
        print(f"send-test {bot}: no token in {cfg['token_env']}")
        return 1
    chat = str(chat)
    method = "sendPhoto" if photo else "sendMessage"
    url = f"https://api.telegram.org/bot{token}/{method}"
    payload = {"chat_id": chat}
    if photo:
        payload.update({"photo": photo, "caption": caption[:1000], "parse_mode": "HTML"})
    else:
        payload.update({"text": caption or "test", "disable_web_page_preview": False})
    try:
        r = requests.post(url, json=payload, timeout=30)
        status = r.status_code
        try:
            body = r.json()
        except Exception:
            body = {}
    except Exception as e:
        print(f"send-test {bot} -> {mask(chat)}: exception {type(e).__name__}: {e}")
        return 1
    ok = bool(body.get("ok"))
    mid = (body.get("result") or {}).get("message_id")
    print(f"send-test {bot} -> {mask(chat)} via {method}: http {status} ok={ok} "
          f"message_id={mid} error={(body.get('description') or '')[:200]!r}")
    return 0 if ok else 1


def show():
    try:
        store = load_store()
    except Exception as e:
        warn(f"subscriber store unavailable ({type(e).__name__})")
        return 1
    for bot in BOTS:
        bucket = bot_bucket(store, bot)
        ids = [mask(c.get("id")) for c in bucket["chats"]]
        tgts = [f"{mask(t.get('id'))}({t.get('type')})" for t in bucket["targets"]]
        print(f"{bot}: {len(bucket['chats'])} subscriber(s) offset={bucket.get('offset')} "
              f"owners={len(owner_ids(bot))} sample={ids[:5]} targets={tgts}")
    return 0


def target_env(bot):
    """Put only this bot's group/channel ids into GITHUB_ENV, masked."""
    try:
        store = load_store()
    except Exception as e:
        warn(f"{bot}: subscriber store unavailable ({type(e).__name__})")
        return 1
    ids = target_ids(store, bot)
    for cid in ids:
        print(f"::add-mask::{cid}")
    env_file = os.environ.get("GITHUB_ENV")
    if env_file:
        with open(env_file, "a", encoding="utf-8") as f:
            f.write(f"TARGET_IDS={','.join(ids)}\n")
    print(f"{bot}: {len(ids)} group/channel target(s) in TARGET_IDS")
    return 0



def getchat(bot, chat):
    """What Telegram says about a channel/group, and what this bot may do there."""
    cfg = BOTS[bot]
    token = (os.environ.get(cfg["token_env"]) or "").strip()
    if not token:
        print(f"{bot}: no token")
        return 1
    res = tg(token, "getChat", chat_id=chat)
    if not res.get("ok"):
        print(f"{bot}: getChat failed: {res.get('error_code')} "
              f"{(res.get('description') or '')[:120]}")
        return 1
    c = res.get("result") or {}
    print(f"{bot}: getChat ok id={mask(c.get('id'))} type={c.get('type')} "
          f"title={(c.get('title') or '')!r} username={(c.get('username') or '')!r}")
    me = tg(token, "getMe").get("result") or {}
    m = tg(token, "getChatMember", chat_id=chat,
           user_id=me.get("id")).get("result") or {}
    print(f"{bot}: bot status={m.get('status')} "
          f"can_post_messages={m.get('can_post_messages')}")
    return 0



def main(argv):
    if not argv:
        print(__doc__)
        return 2
    mode = argv[0]
    bot = ""
    for i, a in enumerate(argv):
        if a == "--bot" and i + 1 < len(argv):
            bot = argv[i + 1]
    if mode == "botinfo":
        return botinfo()
    if mode == "list":
        return show()
    if mode == "send-test":
        if bot not in BOTS:
            print(f"--bot must be one of {', '.join(BOTS)}")
            return 2
        chat = photo = caption = ""
        for i, a in enumerate(argv):
            if a == "--chat" and i + 1 < len(argv):
                chat = argv[i + 1]
            if a == "--photo" and i + 1 < len(argv):
                photo = argv[i + 1]
            if a == "--caption" and i + 1 < len(argv):
                caption = argv[i + 1]
        if not chat:
            print("send-test needs --chat")
            return 2
        return send_test(bot, chat, photo=photo, caption=caption)
    if mode == "target-env":
        if bot not in BOTS:
            print(f"--bot must be one of {', '.join(BOTS)}")
            return 2
        return target_env(bot)
    if mode == "getchat":
        if bot not in BOTS:
            print(f"--bot must be one of {', '.join(BOTS)}")
            return 2
        chat = ""
        for i, a in enumerate(argv):
            if a == "--chat" and i + 1 < len(argv):
                chat = argv[i + 1]
        if not chat:
            print("getchat needs --chat")
            return 2
        return getchat(bot, chat)
    if mode == "targets":
        if bot not in BOTS:
            print(f"--bot must be one of {', '.join(BOTS)}")
            return 2
        add = remove = None
        title = ""
        for i, a in enumerate(argv):
            if a == "--add" and i + 1 < len(argv):
                add = argv[i + 1]
            if a == "--remove" and i + 1 < len(argv):
                remove = argv[i + 1]
            if a == "--title" and i + 1 < len(argv):
                title = argv[i + 1]
        return targets(bot, add=add, remove=remove, title=title)
    if mode in ("poll", "export-env", "healthcheck", "raw"):
        if bot not in BOTS:
            print(f"--bot must be one of {', '.join(BOTS)}")
            return 2
        return {"poll": poll, "export-env": export_env, "healthcheck": healthcheck,
                "raw": raw}[mode](bot)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
