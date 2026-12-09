# Backups

`scripts-backup` (`.github/workflows/backup.yml`) commits a snapshot of the radar
scripts and workflow files here once a day at 02:17 UTC (04:17 Cairo), and on
demand from the Actions tab.

Layout:

- `backups/<YYYY-MM-DD>-<short-sha>/scripts/` - every `.py` at the repo root plus `requirements.txt`
- `backups/<YYYY-MM-DD>-<short-sha>/workflows/` - every workflow file at that commit
- `backups/<YYYY-MM-DD>-<short-sha>/README.txt` - the head sha the snapshot was taken from
- `backups/LATEST.txt` - the path of the newest snapshot

A snapshot never contains state files, sent history, cookies, tokens or chat IDs.
Snapshots are copies only: nothing here is executed by any workflow.
