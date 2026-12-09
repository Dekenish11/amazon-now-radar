# Schedules: what runs, how often, and how to bring it back

**No workflow in this repo has a cron of its own.** Every `on:` block is
`workflow_dispatch` (plus `push` on `tg-test.yml`). Every schedule is an external
dispatcher job that calls GitHub's dispatch API. Today that dispatcher is
cron-job.org; it can be anything that can send an HTTP POST.

So restoring the schedules is two things: the workflow files (in `workflows/`,
already in this archive) and the dispatcher jobs (recreated below).

## The recurring jobs

Cadence read from the run history on 2026-12-09. All times are UTC, which is what
both GitHub and cron-job.org record.

| Workflow file | Workflow name | What it does | Cadence | cron-job.org schedule |
| --- | --- | --- | --- | --- |
| `radar.yml` | amazon-now-radar | Amazon Now, Alexandria session | every 20 min, at :00 :20 :40 | `0,20,40 * * * *` |
| `now-cairo.yml` | amazon-now-cairo-radar | Amazon Now, Cairo session | every 30 min, at :00 :30 | `0,30 * * * *` |
| `now-nasr.yml` | amazon-now-giza-radar | Amazon Now, Giza session | every 30 min, at :07 :37 | `7,37 * * * *` |
| `amazon-bot.yml` | Amazon Egypt Deals Radar | Electronics offers | hourly at :00 | `0 * * * *` |
| `carrefour.yml` | carrefour-egypt-radar | Carrefour offers | hourly at :00 | `0 * * * *` |
| `listener.yml` | telegram-listener | Telegram /start and channel wiring | every 15 min | `0,15,30,45 * * * *` |

The staggering is deliberate: Giza sits at :07 and :37 so it never lands on the
same minute as the others. Keep it.

## On demand only

No schedule. Run them from the Actions tab or by hand:

`cookie-shape.yml`, `diag.yml`, `discover.yml`, `dump-state.yml`,
`instashop-probe.yml`, `subs-check.yml`, `tg-test.yml`, and the Jumia files
(`5-jumia.yml`, `jumia-listener.yml`, `jumia-offer.yml`). The Jumia ones are run
by the Jumia agent's own arrangement; ask before changing them.

## The request each job sends

```
POST https://api.github.com/repos/<owner>/<repo>/actions/workflows/<file>/dispatches
Authorization: Bearer <token>
Accept: application/vnd.github+json
Content-Type: application/json

{"ref":"main"}
```

A 204 means accepted. The token needs **Actions: write** on the repository; a
fine-grained token scoped to this one repo with that permission is enough, and
nothing else should be granted. The current token's value is in the vault,
"GitHub dispatch token (Dekenish11)".

Recreating the jobs in cron-job.org (account login is in the vault,
"cron-job.org (amdiqqqqqq@lot.email)"):

1. Create job, title = the workflow name, URL = the POST URL above, method POST.
2. Add the two headers: `Authorization: Bearer …` and `Accept: application/vnd.github+json`.
3. Body: `{"ref":"main"}`.
4. Schedule: the cron expression from the table, timezone UTC.
5. Enable, then confirm the next run time and that a run appears in the Actions tab.

If the token is ever replaced, all six jobs need the new header value.

## Verification after a restore

1. Each of the six workflows shows a green run within one interval.
2. `now-cairo`, `now-nasr` and `radar` each send their round summary to the owner
   chats only; offers go to the owner chats plus that bot's channel.
3. Giza prints `AREA CHECK [A]: CAIRO_OR_GIZA (header_len=17, text=Deliver to Giza ⌵)`
   and `AREA LABEL: CAIRO_OR_GIZA -> الجيزة`.
4. No run leaves a red save-state step: that step is what commits each round's
   sent-history back to the repo.
