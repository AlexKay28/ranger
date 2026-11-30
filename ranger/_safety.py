"""Safety rails: allow/deny path predicates and pre/post guards around mutating commands (law 4: pure-Python predicates, never prompt politeness)."""
from __future__ import annotations

import asyncio

from pathlib import Path

from ._util import (_normalize_patterns, _path_matches, RangerError,
                    RAISED_PATHS_LISTED, _porcelain_changed_z,
                    _rails_delta_z)


class SafetyMixin:
    """Mixin — composed into ranger.Ranger (no bases)."""

    def _resolve_safety(self, ov: dict) -> tuple:
        """Effective (allow, deny, dry_run) for this call — per-call wins."""
        allow = _normalize_patterns("allow", ov.get("allow", self.allow))
        deny = _normalize_patterns("deny", ov.get("deny", self.deny))
        dry = ov.get("dry_run", self.dry_run)
        if not isinstance(dry, bool):
            raise TypeError(f"dry_run must be a bool, got {dry!r}")
        return allow, deny, dry

    def _do_rails_lock(self) -> "asyncio.Lock":
        """The per-agent serialization lock for RAILED do_async() runs.

        The honest contract (issue #46): one railed do at a time per
        agent. Full baseline scoping for interleaved railed do()s was
        rejected — the rails judge a `git status` delta against a
        pre-run baseline, and no per-call scoping could honestly tell
        which of two in-flight runs mutated a shared path; a lock makes
        each baseline/delta pair atomic and kills the false-attribution
        class instead of out-clevering it.

        Python 3.9 binds an asyncio.Lock to the loop current at
        CONSTRUCTION time (3.10+ defers to first use), so the lock is
        created lazily INSIDE the running loop (the #19 CI rule) and
        rebuilt whenever the running loop changes — a Ranger reused
        across `asyncio.run()` calls must never inherit a lock bound to
        a dead loop. The `_rails_state` holder is created at
        construction and SHARED by `with_config()` clones by reference:
        a configured variant IS the same agent for rails purposes (same
        cwd, same tree), so its railed do sections queue with the
        original's — exactly the cross-talk the lock exists to kill.
        Two Rangers on one repo each own their own state: the promise
        is per agent, never per repository.
        """
        state = self._rails_state
        loop = asyncio.get_running_loop()
        if state["loop"] is not loop:
            state["loop"] = loop
            state["lock"] = asyncio.Lock()
        return state["lock"]

    def _assert_path_allowed(self, path, allow, deny, root=None) -> None:
        """Pure-Python path predicate — deny wins, then allow restricts."""
        if deny and _path_matches(path, deny, root):
            raise RangerError(
                f"path is denied by the safety rails: {Path(path)} "
                f"(deny: {', '.join(deny)})")
        if allow and not _path_matches(path, allow, root):
            raise RangerError(
                f"path is outside the allow safety rails: {Path(path)} "
                f"(allow: {', '.join(allow)})")

    def _guard_do(self, ov: dict) -> tuple:
        """Pre-spawn guard for TARGET-LESS mutating commands (do twins).

        The paths a do() will touch cannot be known before the spawn,
        so with rails active the tree MUST be mechanically verifiable
        (a git repo, for the post-run changed-path check) — otherwise
        the call is refused up front, never allowed-and-hoped. Returns
        (allow, deny, dry_run, root, baseline) for the post-run check,
        where baseline is the pre-run `{path: XY status}` map from one
        `status --porcelain -z` snapshot — the post-run check flags
        only the DELTA against it, so pre-existing dirt can never be
        blamed on the agent.
        """
        allow, deny, dry = self._resolve_safety(ov)
        root = baseline = None
        if not dry and (allow or deny):
            root = self._git("rev-parse", "--show-toplevel").strip() or None
            if root:
                # audit fix (issue #34): plain porcelain collapses a
                # fully-untracked directory to ONE record `?? dir\0` —
                # `-uall` lists the files individually, so a brand-new
                # `secrets/` under a `deny=["secrets/**"]` rail lands
                # in the baseline as a matchable path, not the bare
                # directory name that the glob never matches.
                baseline = _porcelain_changed_z(
                    self._git("-c", "core.quotepath=false",
                              "status", "--porcelain", "-z", "-uall"))
        return allow, deny, dry, root, baseline

    def _path_violations(self, allow, deny, root,
                         baseline=None) -> "list[str]":
        """Changed paths that fall outside the rails, from git status.

        `status --porcelain -z` (issue #25): NUL-delimited records
        keep paths with spaces, quote-needing names and rename pairs
        whole, and `-c core.quotepath=false` keeps the bytes literal.
        A rename counts BOTH its sides — a change away from a denied
        path is as much a rail violation as a change into one. A path
        violates when it matches the deny list, or when an allow list
        exists and it does not match it.

        `baseline` (audit fix): the pre-run `{path: XY}` map captured
        by `_guard_do`. When present, ONLY the delta counts — see
        `_rails_delta_z` (_util.py): entries new to the baseline, XY
        pairs changed vs it, PLUS (issue #47) baseline-`??` paths
        ABSENT from the post-run records, i.e. untracked files the
        run DELETED (their records vanish, so the two maps are
        key-diffed; tracked deletions stay visible as ` D` and need
        no lift). Pre-existing dirt outside the rails must never be
        blamed on the agent.
        """
        # audit fix (issue #34): same `-uall` as `_guard_do` — without
        # it a brand-new untracked directory arrives as ONE collapsed
        # `?? dir\0` record, so the rails saw the bare name `src` (which
        # an `allow=["src/**"]` glob does not match → false violation)
        # or `secrets` (which a `deny=["secrets/**"]` glob does not
        # match → silent deny bypass).
        porcelain = self._git("-c", "core.quotepath=false",
                              "status", "--porcelain", "-z", "-uall")
        post = _porcelain_changed_z(porcelain)
        changed = post if baseline is None \
            else _rails_delta_z(baseline, post)
        violations = []
        for p in changed:
            if deny and _path_matches(p, deny, root) \
                    or allow and not _path_matches(p, allow, root):
                violations.append(p)
        return violations

    def _check_do_after(self, allow, deny, dry_run, root,
                        baseline=None) -> None:
        """Post-run boundary for do twins: git status vs the rails.

        Law 5 honesty: a violation RAISES and names the paths; the tree
        is left mutated (our word is not a rollback) — pair with
        `snapshots=True` / `rollback()` for recovery.

        Delta rule (stated honestly): the rails judge only what the
        run CHANGED vs the pre-run baseline — a path whose (path, XY)
        entry is new, whose XY pair differs from its baseline entry,
        or (issue #47) a baseline-`??` UNTRACKED path absent from the
        post-run records: a deleted untracked file leaves no record
        at all, so the two record maps are key-diffed and the vanished
        entry counts as touched. Tracked deletions stay visible as a
        ` D` record and ride the ordinary delta. A file that was
        ALREADY modified before the run and that the agent modified
        again WITHOUT changing its XY pair (e.g. both snapshots say
        " M") looks identical in `git status` to the pre-existing
        dirt, so this check cannot catch it — a stated limit of
        judging by porcelain status alone, not a lie.
        """
        if dry_run or not (allow or deny):
            return
        violations = self._path_violations(allow, deny, root, baseline)
        if violations:
            raise RangerError(
                "do() touched paths outside the safety rails: "
                + ", ".join(violations[:RAISED_PATHS_LISTED])
                + " — the working tree is LEFT MUTATED; pair rails with "
                  "snapshots=True / rollback() to recover")
