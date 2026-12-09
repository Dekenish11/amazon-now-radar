# Restore kit: the radar project from a locked account to running again

This folder is the part that makes the backup a restore, not just a copy. It
carries no secret value.

- `SECRETS.md` - every secret the workflows and scripts need, what it is, where
  the real value lives, and what exists only inside GitHub.
- `SCHEDULES.md` - every scheduled job, its cadence, the exact dispatch request,
  and how to rebuild the jobs.
- `restore.sh` - one command: create the repo, push the snapshot, set the secrets.

## What is in the archive

- every Python file at the root, including `now_runner.py` (which drives the
  untouched `amazon_now_bot.py`), the four radars, the Telegram store and
  listener helpers, plus `requirements.txt` and `amazon_config.json`.
- `.github/workflows/` - every workflow file. Six of them are scheduled from
  outside GitHub; `SCHEDULES.md` says how.
- `state/` - the seen/sent memory each radar keeps, at the exact paths the
  scripts read. Without it a restored radar re-sends what the owner already got.
- `backups/` - the dated code snapshot and its README.
- `restore/` - this kit.

### The state files, and what they hold

| File | Written by | What it stops |
| --- | --- | --- |
| `sent_now.json`, `sent_now_a.json`, `sent_now_b.json`, `sent_now_c.json` | Amazon Now, Alexandria session (`radar.yml`) | re-sending an Alexandria offer |
| `addr2/sent_now_a.json`, `_b`, `_c` | Amazon Now, Cairo session (`now-cairo.yml`) | re-sending a Cairo offer |
| `addr3/sent_now_a.json`, `_b`, `_c` | Amazon Now, Giza session (`now-nasr.yml`) | re-sending a Giza offer |
| `sent_amazon.json` | electronics (`amazon_bot.py`) | re-sending an electronics offer |
| `sent_carrefour.json` | `carrefour_radar.py` | re-sending a Carrefour offer |
| `sent_jumia.json` | `jumia_radar.py` | re-sending a Jumia offer |
| `addr2/receipts_now_*.json`, `addr3/receipts_now_*.json` | the send step | nothing; they are the round's send record |
| `addr3/cookie_shape.txt` | the cookie-shape step | nothing; it is the last jar's shape |

`restore.sh` copies everything under `state/` to those live paths before it
commits, so the pushed repo is already in the right shape. The `state/` folder
itself stays in the archive as a staging copy and can be deleted afterwards.

## Runbook

1. **Get the archive onto a machine with git and the GitHub CLI.**
   Unzip it. `cd` into the unzipped folder. Install `gh` if needed and sign in to
   the account that will own the restored project: `gh auth login`.

2. **Create the repo and push.** One command (it copies `state/` into place
   first, then pushes):

   ```
   ./restore/restore.sh
   ```

   It asks for the repo name (default `<your-login>/amazon-now-radar`), creates it
   **private**, pushes the snapshot to `main`, then asks for each secret in turn.
   Values are hidden as you paste them and never written to disk.

   If you would rather not paste them one by one, put them in a file of
   `S_<NAME>=value` lines outside the archive and run
   `./restore/restore.sh --env-file /path/to/values.env`.

3. **Take the values from the vault**, one entry per secret; `SECRETS.md` names
   the entry for each. Two entries have more than one candidate; check which one
   the bot actually answers on before using it.

4. **Verify the secrets are all there:**

   ```
   ./restore/restore.sh --check
   ```

   It prints the list of anything missing and exits non-zero.

5. **Recreate the schedules.** Follow `SCHEDULES.md`: six dispatcher jobs, each a
   POST to the dispatch API with a token that has Actions: write on the repo. No
   workflow has a cron of its own, so nothing runs on a timer until these exist.

6. **Run each workflow once by hand** from the Actions tab, in this order:
   `cookie-shape` (confirms the jars still parse), `radar`, `now-cairo`,
   `now-nasr`, `amazon-bot`, `carrefour`, `listener`. Read the run log for the
   save-state step: it must be green, because that step commits each round's
   sent-history back to the repo.

7. **Check what reached Telegram.** Offers go to the owner chats plus that bot's
   channel; the round summary goes to the owner chats only. Giza must print
   `AREA CHECK … Deliver to Giza` and label the round `الجيزة`.

8. **Subscribers.** The subscriber store is a separate private repo and is not in
   this archive. Point `SUBS_TOKEN` at it, or let people send `/start` again.

## What this kit cannot restore by itself

- Cookie sessions, if they expired while the account was locked. The bots will
  say so; re-capture from the browser and update the four `AMAZON_COOKIES*`
  secrets.
- `TELEGRAM_WEBHOOK_URL` and `AMAZON_ASSOCIATE_TAG`, which exist only in GitHub.
  Reissue the webhook with Telegram's `setWebhook`; the affiliate tag also appears
  in already-sent offers.
- The subscriber list, unless that repo is backed up too.
