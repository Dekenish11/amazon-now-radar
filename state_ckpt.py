#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Keep the sent-deals state on disk and on origin while a round is still running.

A round can be killed at any moment: a job timeout, a cancellation, a crash.
When that happened to the electronics radar twice this morning, the round had
already posted around 200 offers and the state file on origin still said
nothing had been sent, so the next round posted them all again. The record of
what happened must not depend on a later step that can be killed.

Two layers, both cheap:

  * atomic_write_json - the state file is written to a temp file, fsynced and
    renamed, so a kill mid-write leaves the previous complete file, never half
    a JSON document.
  * Checkpointer - a background thread that commits and pushes the state files
    every couple of minutes for as long as the round runs, so a kill loses at
    most the sends since the last checkpoint.

Nothing here touches the sending code or the shape of the state files.
"""

import json
import os
import subprocess
import threading
import time


def atomic_write_json(path, data, **kwargs):
    """Write JSON so that the file is either the old complete one or the new one."""
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, **kwargs)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _git(args, timeout=90):
    try:
        return subprocess.run(
            ["git"] + args, capture_output=True, text=True, timeout=timeout
        )
    except Exception as e:  # git missing, timeout, anything
        class _R:
            returncode = 1
            stdout = ""
            stderr = str(e)
        return _R()


class Checkpointer:
    """Commit and push the state files while the round runs.

    Usage:
        ckpt = Checkpointer(["sent_amazon.json"], label="electronics").start()
        ... after each change: ckpt.touch()
        ... at the end:        ckpt.flush(); ckpt.stop()
    """

    def __init__(self, paths, interval=120, label="state", remote="origin", branch="main"):
        self.paths = [p for p in paths if p]
        self.interval = interval
        self.label = label
        self.remote = remote
        self.branch = branch
        self.commits = 0
        self.failures = 0
        self._dirty = False
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    def touch(self):
        self._dirty = True

    def start(self):
        if (os.environ.get("STATE_CHECKPOINT") or "1").strip() == "0":
            print("checkpoint: disabled by STATE_CHECKPOINT=0")
            return self
        if not self.paths:
            return self
        self._thread = threading.Thread(target=self._loop, name="state-checkpoint", daemon=True)
        self._thread.start()
        print("checkpoint: every %ss for %s" % (self.interval, ", ".join(self.paths)))
        return self

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(self.interval):
            if self._dirty:
                self.flush()

    def flush(self):
        with self._lock:
            if not self._dirty:
                return True
            self._dirty = False
            add = _git(["add", "-f"] + self.paths)
            if add.returncode != 0:
                self.failures += 1
                self._dirty = True
                print("checkpoint: git add failed:", (add.stderr or "").strip()[:200])
                return False
            if _git(["diff", "--cached", "--quiet"]).returncode == 0:
                return True
            commit = _git([
                "-c", "user.name=radar-bot",
                "-c", "user.email=radar-bot@users.noreply.github.com",
                "commit", "-qm", "checkpoint: %s state mid-round" % self.label,
            ])
            if commit.returncode != 0:
                self.failures += 1
                self._dirty = True
                print("checkpoint: commit failed:", (commit.stderr or "").strip()[:200])
                return False
            for attempt in range(5):
                # A pull that conflicts leaves a rebase in progress, and every
                # later attempt then fails for that reason alone - which is why
                # the logs were full of "push failed, will retry" while the state
                # was in fact fine locally. Clear it before each attempt.
                _git(["rebase", "--abort"])
                if os.path.isdir(".git/rebase-merge") or os.path.isdir(".git/rebase-apply"):
                    import shutil
                    for d in (".git/rebase-merge", ".git/rebase-apply"):
                        shutil.rmtree(d, ignore_errors=True)
                pull = _git(["pull", "-q", "--rebase", "--autostash", self.remote, self.branch])
                if pull.returncode == 0:
                    push = _git(["push", "-q", self.remote, "HEAD:%s" % self.branch])
                    if push.returncode == 0:
                        self.commits += 1
                        print("checkpoint: %s pushed (#%d)" % (self.label, self.commits))
                        return True
                time.sleep(2 + attempt * 3 + (os.getpid() % 3))
            self.failures += 1
            self._dirty = True
            print("checkpoint: push failed, will retry on the next tick")
            return False
