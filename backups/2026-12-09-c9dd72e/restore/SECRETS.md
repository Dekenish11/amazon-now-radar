# Secrets and credentials: what exists, and where the real value lives

Names only. No values are in this file, in this archive, or anywhere in the repo.

Every name below is a GitHub Actions **secret** on the radar repository. There are
no repository variables. The workflows pass them to the scripts as environment
variables of the same name, so restoring a name restores both sides.

## Bot tokens

| Secret | Used by | What it is | Where the value lives outside GitHub |
| --- | --- | --- | --- |
| `NOW_TELEGRAM_TOKEN` | `now-cairo.yml`, `now-nasr.yml`, `radar.yml`, `listener.yml`, `diag.yml`, `subs-check.yml`; `amazon_now_bot.py`, `now_runner.py`, `run_all_groups.py`, `tg_listener.py`, `tg_subs.py` | Amazon Now bot token | Instinct vault, login entries "Telegram bot token" / "Telegram bot token v2". Two candidates: confirm which one the bot answers on (send it a message) before using either. |
| `AMAZON_TELEGRAM_TOKEN` | `amazon-bot.yml`; `amazon_bot.py` | Electronics bot token | Vault, "Amazon bot 2 Telegram token" |
| `CARREFOUR_TELEGRAM_TOKEN` | `carrefour.yml`, `subs-check.yml`, `tg-test.yml`; `carrefour_radar.py`, `jumia_radar.py` | Carrefour bot token | Vault, "Carrefour bot Telegram token" |
| `JUMIA_TELEGRAM_TOKEN` | `5-jumia.yml`, `jumia-listener.yml`, `jumia-offer.yml`; `jumia_radar.py` | Jumia bot token | Vault, "Jumia radar Telegram token (new)" / "Telegram bot token, Jumia deal radar" |

## Store and dispatch tokens

| Secret | Used by | What it is | Where the value lives outside GitHub |
| --- | --- | --- | --- |
| `SUBS_TOKEN` | nine workflows (`5-jumia`, `carrefour`, `jumia-listener`, `jumia-offer`, `listener`, `now-cairo`, `now-nasr`, `radar`, `subs-check`); `tg_subs.py` | Read token for the private subscriber store | Vault, "SUBS_TOKEN radar store (Dekenish11)" |
| `GITHUB_TOKEN` | `dump-state.yml` | The automatic Actions token. Nothing to restore. | Created by GitHub per run |

The scheduler token is **not** a repository secret: it lives in the cron-job.org
job headers (see `SCHEDULES.md`). Its value is in the vault, "GitHub dispatch
token (Dekenish11)".

## Chat and channel IDs

| Secret | Used by | What it is | Where the value lives outside GitHub |
| --- | --- | --- | --- |
| `NOW_CHAT_ID` | most workflows | Comma-separated owner chats for the Amazon Now bots | No vault copy. Recorded in Instinct memory, and the chats themselves are visible in the owner's Telegram. |
| `AMAZON_CHAT_ID` | `amazon-bot.yml`; `amazon_bot.py` | Electronics owner chat | same |
| `CHAT_ID` | `amazon-bot.yml`; `amazon_bot.py`, `amazon_now_bot.py`, `carrefour_radar.py`, `jumia_radar.py`, `tg_listener.py`, `tg_subs.py`, `run_all_groups.py` | Fallback owner chat | same |
| `CARREFOUR_CHAT_ID` | `carrefour_radar.py` | Carrefour send targets | same |
| `CARREFOUR_OWNER_CHAT_ID` | `carrefour_radar.py` | Carrefour owner-only chat | same |
| `JUMIA_CHAT_ID` | jumia workflows and scripts | Jumia owner chat | same |

These are identifiers, not credentials, but a restore cannot send anything
without them. They are deliberately not written into this archive.

## Cookies

| Secret | Used by | What it is | Where the value lives outside GitHub |
| --- | --- | --- | --- |
| `AMAZON_COOKIES` | `radar.yml`, `discover.yml`, `listener.yml`, `cookie-shape.yml` | Amazon Egypt session for the Alexandria address | Vault: "Amazon Egypt Alexandria cookies" / "Amazon EG cookies - Alexandria session" / "Amazon cookies". Three candidates; check the address in the browser after restoring. |
| `AMAZON_COOKIES_CAIRO` | `now-cairo.yml`, `cookie-shape.yml` | Amazon Egypt session for the Cairo address | Vault, "Amazon Egypt Cairo cookies" |
| `AMAZON_COOKIES_GIZA` | `now-nasr.yml` | Guest session for the Giza governorate (9 cookies, no sign-in) | Vault, the Arabic entry "كوكيز أمازون الجيزة — زائر فقط…" |
| `AMAZON_COOKIES_NASR` | `cookie-shape.yml` | Old Nasr City session, kept as a fallback only | Vault, "Amazon Egypt Nasr City cookies - مدينة نصر (NASR session)" / "Amazon Nasr City cookies - …" |

Cookies expire. Restoring an old jar may come back to a dead session, which the
bots report as the renew-your-cookies alert. Re-capture from the browser then:
open amazon.eg in an incognito window, set the address, sign in only if that
address needs it, copy the cookies, and update the secret.

## Configuration that is not a secret but is needed

| Secret | Used by | What it is | Where the value lives outside GitHub |
| --- | --- | --- | --- |
| `TELEGRAM_WEBHOOK_URL` | `amazon-bot.yml`; `amazon_bot.py` | Webhook URL for the electronics bot | **Only in GitHub.** Not in the vault. |
| `AMAZON_ASSOCIATE_TAG` | `amazon-bot.yml`; `amazon_bot.py` | Affiliate tag on product links | **Only in GitHub.** Not in the vault. |

## What exists only inside the GitHub account

1. `TELEGRAM_WEBHOOK_URL` and `AMAZON_ASSOCIATE_TAG`. Both are recoverable: the
   tag is a public string that also appears in already-sent offers, and the
   webhook URL is reissued by Telegram with `setWebhook`.
2. The chat and channel IDs above, unless the owner reads them out of Telegram.
3. The private subscriber store (`radar-subscribers`): the subscriber chat IDs
   live only there. **It is not covered by this archive.** If the account is
   locked, that list is gone until subscribers send `/start` again. Back that
   repo up separately.
4. The cron-job.org job definitions: URLs, schedules and headers live in that
   account, not here. `SCHEDULES.md` carries what is needed to rebuild them.
