#!/usr/bin/env bash
# Radar project restore, one command.
#
#   ./restore.sh                  create the repo, push this snapshot, then ask for each secret
#   ./restore.sh --check          only verify that every secret exists on the repo
#   ./restore.sh --env-file F     read values from a file of S_<NAME>=value lines instead of prompting
#
# Needs: git and the GitHub CLI (`gh`) signed in to the account that will own the
# restored repo: `gh auth login`. Nothing else.
#
# It restores the state files first (the seen/sent memory each radar uses to
# avoid re-sending), then the code, then the secrets. It cannot recreate the
# schedules, because no workflow has a cron of its own: follow
# restore/SCHEDULES.md for the six dispatcher jobs.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="apply"
ENVFILE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE="check"; shift ;;
    --env-file) ENVFILE="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

command -v git >/dev/null || { echo "git is required" >&2; exit 1; }
command -v gh  >/dev/null || { echo "the GitHub CLI (gh) is required: https://cli.github.com" >&2; exit 1; }
gh auth status >/dev/null 2>&1 || { echo "gh is not signed in: run 'gh auth login' first" >&2; exit 1; }

# State first: every radar keeps a sent/seen file, and a restore that loses it
# re-sends offers the owner already got. `state/` in this archive mirrors the
# live paths, so copying it back is all that is needed.
if [ "$MODE" = "apply" ] && [ -d "$ROOT/state" ]; then
  n=0
  while IFS= read -r -d '' f; do
    rel="${f#"$ROOT"/state/}"
    mkdir -p "$ROOT/$(dirname "$rel")"
    cp -f "$f" "$ROOT/$rel"
    n=$((n + 1))
  done < <(find "$ROOT/state" -type f -print0)
  echo "state files copied to their live paths: $n"
fi

# Every secret the workflows and scripts read. See restore/SECRETS.md.
SECRETS=(
  NOW_TELEGRAM_TOKEN AMAZON_TELEGRAM_TOKEN CARREFOUR_TELEGRAM_TOKEN JUMIA_TELEGRAM_TOKEN
  SUBS_TOKEN
  NOW_CHAT_ID AMAZON_CHAT_ID CHAT_ID CARREFOUR_CHAT_ID CARREFOUR_OWNER_CHAT_ID JUMIA_CHAT_ID
  TELEGRAM_WEBHOOK_URL AMAZON_ASSOCIATE_TAG
  AMAZON_COOKIES AMAZON_COOKIES_CAIRO AMAZON_COOKIES_GIZA AMAZON_COOKIES_NASR
)

REPO="${REPO:-}"
if [ -z "$REPO" ]; then
  default_owner="$(gh api user --jq .login)"
  printf 'Repo to restore into (owner/name) [%s/amazon-now-radar]: ' "$default_owner"
  read -r REPO
  REPO="${REPO:-$default_owner/amazon-now-radar}"
fi
echo "target repo: $REPO"

if [ "$MODE" = "apply" ]; then
  if [ ! -d "$ROOT/.git" ]; then
    echo "initialising a git repo in $ROOT"
    git -C "$ROOT" init -q -b main
    git -C "$ROOT" add -A
    git -C "$ROOT" -c user.name="restore" -c user.email="restore@localhost" commit -qm "restore: radar project snapshot"
  fi
  if gh repo view "$REPO" >/dev/null 2>&1; then
    echo "repo exists, pushing this snapshot to it"
  else
    echo "creating private repo $REPO"
    gh repo create "$REPO" --private --disable-wiki --description "Radar project (restored)" >/dev/null
  fi
  git -C "$ROOT" remote remove origin 2>/dev/null || true
  git -C "$ROOT" remote add origin "https://github.com/$REPO.git"
  git -C "$ROOT" push -q -u origin HEAD:main
  echo "pushed $(git -C "$ROOT" rev-parse --short HEAD) to $REPO"
fi

if [ -n "$ENVFILE" ]; then
  [ -f "$ENVFILE" ] || { echo "no such values file: $ENVFILE" >&2; exit 1; }
  set -a
  # shellcheck disable=SC1090
  . "$ENVFILE"
  set +a
fi

present="$(gh secret list --repo "$REPO" --json name --jq '.[].name' 2>/dev/null || true)"
missing=()
for name in "${SECRETS[@]}"; do
  if [ "$MODE" = "check" ]; then
    printf '%s\n' "$present" | grep -qx "$name" || missing+=("$name")
    continue
  fi
  var="S_$name"
  val="${!var:-}"
  if [ -z "$val" ]; then
    printf '%s' "$name"
    printf ' (paste the value, hidden; empty line skips it): '
    read -rs val
    echo
  fi
  if [ -z "$val" ]; then
    echo "  skipped $name"
    continue
  fi
  printf '%s' "$val" | gh secret set "$name" --repo "$REPO" >/dev/null
  echo "  set $name"
done

if [ "$MODE" = "check" ]; then
  if [ "${#missing[@]}" -eq 0 ]; then
    echo "all ${#SECRETS[@]} secrets are present on $REPO"
  else
    echo "missing on $REPO: ${missing[*]}"
    exit 1
  fi
  exit 0
fi

cat <<'NEXT'

Secrets are in. Three things are still needed, and none is inside this archive:

1. Schedules. No workflow has a cron of its own; each schedule is an external
   dispatcher job. Recreate the six jobs in cron-job.org (or any scheduler) from
   restore/SCHEDULES.md: the URL, the two headers, the body, and the cron
   expression per workflow.
2. Subscribers. The private store repo (radar-subscribers) holds the subscriber
   chat IDs and is backed up separately. Point SUBS_TOKEN at it, or let people
   send /start again.
3. The state in this archive is a point-in-time copy. Anything a radar sent after
   the archive was taken will be sent again on the first round after a restore,
   so take the archive again if the gap matters.

Then check restore/SCHEDULES.md's verification list.
NEXT
