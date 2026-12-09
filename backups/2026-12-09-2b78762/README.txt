Radar scripts backup
====================

Source repo: Dekenish11/amazon-now-radar
Head:        2b787629d7a32e973f33967797ac3fcd774981bf
Short:       2b78762
Taken:       2026-12-09, 22:35 EET

Contents
  scripts/    every .py at the repo root, plus requirements.txt (14 files)
  workflows/  every workflow file as it is on main at the head above (16 files)

No tokens, cookies, passwords, chat IDs or state data are in these files. The
workflows read every secret from GitHub secrets and never contain a value. The
only numbers that look like IDs are Amazon category nodeIds inside
amazon_now_bot.py and the fake test values 555000111 / -1001234567890 in the
subs-check self-test.

His own files: amazon_now_bot.py is unchanged. amazon_bot.py carries only the
change he asked for himself.
