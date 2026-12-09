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


def _run_git(args, env, timeout=90):
    try:
        return subprocess.run(["git"] + args, capture_output=True, text=True,
                              timeout=timeout, env=env)
    except Exception as e:
        class _R:
            returncode = 1
            stdout = ""
            stderr = str(e)
        return _R()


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
            ok, why = self._publish()
            if ok:
                self.commits += 1
                print("checkpoint: %s pushed (#%d)" % (self.label, self.commits))
                return True
            self.failures += 1
            self._dirty = True
            print("checkpoint: push failed, will retry on the next tick (%s)" % why)
            return False

    def _publish(self, attempts=6):
        """Publish the state on top of the newest origin branch.

        The old code pulled with --rebase --autostash in the live worktree while
        the radar was still writing the same file. A write landing between the
        stash and its pop made the rebase fail, and three jobs ticking on the
        same 120s cadence kept colliding, so the checkpoint - the only thing
        standing between a killed round and lost sent-keys - kept failing while
        the state was fine on disk. This builds the commit with plumbing
        instead: the file bytes are hashed, put into a tree on top of the newest
        origin tip in a throwaway index, committed and pushed. The worktree is
        never touched, so nothing races with the radar, and a rival push just
        means another pass.
        """
        last = "no attempt"
        for attempt in range(attempts):
            fetch = _git(["fetch", "-q", self.remote, self.branch])
            if fetch.returncode != 0:
                last = "fetch: %s" % (fetch.stderr or "").strip().replace("\n", " ")[:180]
                time.sleep(1 + attempt * 2 + (os.getpid() % 3))
                continue
            base = (_git(["rev-parse", "FETCH_HEAD"]).stdout or "").strip()
            if not base:
                last = "rev-parse FETCH_HEAD returned nothing"
                break
            idx = "/tmp/ckpt-%d-%s.idx" % (os.getpid(), self.label)
            env = dict(os.environ, GIT_INDEX_FILE=idx)
            try:
                if _run_git(["read-tree", base], env).returncode != 0:
                    last = "read-tree failed"
                    continue
                bad = None
                for path in self.paths:
                    if not os.path.exists(path):
                        continue
                    blob = _run_git(["hash-object", "-w", path], env)
                    sha = (blob.stdout or "").strip()
                    if blob.returncode != 0 or not sha:
                        bad = "hash-object %s: %s" % (path, (blob.stderr or "").strip()[:120])
                        break
                    add = _run_git(["update-index", "--add", "--cacheinfo",
                                    "100644,%s,%s" % (sha, path)], env)
                    if add.returncode != 0:
                        bad = "update-index %s: %s" % (path, (add.stderr or "").strip()[:120])
                        break
                if bad:
                    last = bad
                    continue
                tree = _run_git(["write-tree"], env)
                if tree.returncode != 0:
                    last = "write-tree: %s" % (tree.stderr or "").strip()[:180]
                    continue
                cenv = dict(os.environ,
                            GIT_AUTHOR_NAME="radar-bot",
                            GIT_AUTHOR_EMAIL="radar-bot@users.noreply.github.com",
                            GIT_COMMITTER_NAME="radar-bot",
                            GIT_COMMITTER_EMAIL="radar-bot@users.noreply.github.com")
                commit = _run_git(["commit-tree", (tree.stdout or "").strip(), "-p", base,
                                   "-m", "checkpoint: %s state mid-round" % self.label], cenv)
                sha = (commit.stdout or "").strip()
                if commit.returncode != 0 or not sha:
                    last = "commit-tree: %s" % (commit.stderr or "").strip()[:180]
                    continue
                push = _git(["push", "-q", self.remote, "%s:refs/heads/%s" % (sha, self.branch)])
                if push.returncode == 0:
                    # keep the local branch in step with what we just published,
                    # so the round's own final save does not push an older base
                    _git(["update-ref", "refs/heads/%s" % self.branch, sha])
                    return True, ""
                last = "push: %s" % (push.stderr or "").strip().replace("\n", " ")[:180]
            finally:
                try:
                    os.unlink(idx)
                except OSError:
                    pass
            time.sleep(1 + attempt * 2 + (os.getpid() % 3))
        return False, last
