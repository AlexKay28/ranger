"""Git snapshots & rollback (issue #7) — fully mocked, no real git.

The _git plumbing rides the same `ranger.subprocess.run` seam as the
harness runs; a dispatcher fakes git replies by argv[0]. Everything else
is flow truth: pre-round snapshots are best-effort, explicit calls raise
honestly, rollback_on_fail restores only when a snapshot exists.
"""

import os
import subprocess
from contextlib import contextmanager
from functools import partial
from unittest import mock

import pytest

import ranger
from ranger import Ranger, RangerError

from _fakes import git_sub

RANGER_MOD = "ranger.subprocess"


class FakeGit:
    """Dispatches mocked subprocess.run replies: git vs harness."""

    def __init__(self, agent_replies=None, git_replies=None, git_fails=False):
        self.runs = []                 # every cmd seen, in order
        self.kws = []                  # kwargs per call (env etc.)
        self.agent_replies = list(agent_replies or [])
        # replies keyed by git SUBCOMMAND, overridable per test;
        # issue #25: the path listings answer in -z form (NUL-delim)
        self.git_replies = {
            "rev-parse": ("/repo", 0),
            "add": ("", 0),
            "write-tree": ("TREE1", 0),
            "commit-tree": ("SHA1", 0),
            "update-ref": ("", 0),
            "diff": ("a.py\x00b.py\x00", 0),
            "ls-files": ("new1.py\x00kept.py\x00", 0),
            "ls-tree": ("kept.py\x00a.py\x00", 0),
            "read-tree": ("", 0),
            "clean": ("", 0),
            "for-each-ref": ("", 0),
        }
        for k, v in (git_replies or {}).items():
            self.git_replies[k] = (v, 0) if isinstance(v, str) else v
        self.git_fails = git_fails     # True → rev-parse exit 128 (non-repo)

    def __call__(self, cmd, **kw):
        self.runs.append(list(cmd))
        self.kws.append(dict(kw))
        if cmd[0] != "git":
            reply = self.agent_replies.pop(0) if self.agent_replies else "ok\n"
            return subprocess.CompletedProcess(cmd, 0, stdout=reply, stderr="")
        sub = git_sub(cmd)
        if sub == "rev-parse" and self.git_fails:
            return subprocess.CompletedProcess(cmd, 128, stdout="",
                                               stderr="fatal: not a git repository")
        # the temp-index plumbing probes the REAL git dir (audit A: a
        # linked worktree's .git is a file, root/.git would be wrong)
        if "--absolute-git-dir" in cmd:
            out, rc = self.git_replies.get("absolute-git-dir",
                                           ("/repo/.git", 0))
            return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")
        out, rc = self.git_replies[sub]
        return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")


def git_calls(fake):
    return [c for c in fake.runs if c[0] == "git"]


def git_kw(fake, *prefix):
    """kwargs (env, cwd, ...) of the first git call matching a prefix."""
    for cmd, kw in zip(fake.runs, fake.kws):
        if cmd[0] == "git" and cmd[:len(prefix)] == list(prefix):
            return kw
    return None


class _AgentPopenFake:
    """Popen stand-in for the sync harness seam (ranger._engine._Popen).

    Scripts the agent replies in call order and records every spawn in
    the SAME fake.runs log the git seam uses — one log, so cross-seam
    ordering assertions (a snapshot predating round 1, a git-only run…)
    keep their meaning.
    """

    def __init__(self, fake, cmd, **kw):
        self.args = list(cmd)
        self.pid = 777
        self.returncode = 0
        reply = fake.agent_replies.pop(0) if fake.agent_replies else "ok\n"
        self._pair = (reply, "")
        fake.runs.append(list(cmd))       # same log: ordering survives
        fake.kws.append(kw)

    def communicate(self, timeout=None):
        return self._pair


@contextmanager
def harness_and_git(fake):
    """Patch both spawn seams for one test: git plumbing still rides
    subprocess.run; agent spawns ride the engine's Popen seam."""
    with mock.patch(f"{RANGER_MOD}.run", side_effect=fake), \
         mock.patch("ranger._engine._Popen", side_effect=partial(
             _AgentPopenFake, fake)):
        yield


# --------------------------------------------------------------------- #
# snapshot()

class TestSnapshot:
    def test_needs_a_git_repository(self):
        agent = Ranger(cwd=".")
        fake = FakeGit(git_fails=True)
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            with pytest.raises(RangerError, match="git rev-parse"):
                agent.snapshot("t1")

    def test_plumbing_shapes_and_temp_index(self):
        agent = Ranger(cwd="/repo")
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            snap = agent.snapshot("before-refactor")
        assert snap == {"tag": "before-refactor", "sha": "SHA1",
                        "tree": "TREE1", "root": "/repo"}
        argvs = git_calls(fake)
        assert argvs[0] == ["git", "rev-parse", "--show-toplevel"]
        # the REAL git dir, not root/.git — linked worktrees' .git is a file
        assert argvs[1] == ["git", "rev-parse", "--absolute-git-dir"]
        assert argvs[2] == ["git", "add", "-A", "--"]
        assert argvs[3] == ["git", "write-tree"]
        assert argvs[4][:2] == ["git", "commit-tree"]
        assert "TREE1" in argvs[4] and "ranger snapshot before-refactor" in argvs[4]
        assert argvs[5] == ["git", "update-ref",
                            "refs/ranger/snapshots/before-refactor", "SHA1"]
        # the index used is TEMPORARY — the real index is never touched
        add_kw = fake.kws[2]
        assert add_kw["env"]["GIT_INDEX_FILE"].startswith("/repo/.git/ranger-index-")
        assert agent.snapshot_log == [
            {"tag": "before-refactor", "sha": "SHA1", "tree": "TREE1",
             "time": agent.snapshot_log[0]["time"]}]

    def test_auto_tags_increment(self):
        agent = Ranger(cwd="/repo")
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            agent.snapshot()
            agent.snapshot()
        assert [s["tag"] for s in agent.snapshot_log] == ["snap-1", "snap-2"]

    def test_tag_validation_and_uniqueness(self):
        agent = Ranger(cwd="/repo")
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            agent.snapshot("t1")
            with pytest.raises(ValueError, match="already used"):
                agent.snapshot("t1")
            for bad in ("", "has spaces", "..", "-lead", "ok; rm -rf"):
                with pytest.raises(ValueError, match="invalid snapshot tag"):
                    agent.snapshot(bad)

    def test_refused_bad_tag_leaves_no_phantom_sequence_state(self):
        # issue #49: a refused call ran `self._snap_seq += 1` BEFORE the
        # tag checks, so the next auto tag jumped (snap-3 after one ok
        # call) — a doomed call leaving state behind is a law-5 bug.
        agent = Ranger(cwd="/repo")
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            agent.snapshot("ok")
            with pytest.raises(ValueError, match="invalid snapshot tag"):
                agent.snapshot("bad tag!")
            nxt = agent.snapshot()          # auto-named
        assert nxt["tag"] == "snap-2"       # pre-fix: "snap-3"
        assert [s["tag"] for s in agent.snapshot_log] == ["ok", "snap-2"]

    def test_refused_duplicate_tag_leaves_no_phantom_sequence_state(self):
        agent = Ranger(cwd="/repo")
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            agent.snapshot("t1")
            agent.snapshot("t2")
            with pytest.raises(ValueError, match="already used"):
                agent.snapshot("t1")         # duplicate refused
            nxt = agent.snapshot()
        assert nxt["tag"] == "snap-3"        # as if the refusal never ran
        assert [s["tag"] for s in agent.snapshot_log] == ["t1", "t2",
                                                          "snap-3"]

    def test_refused_auto_tag_duplicate_leaves_no_phantom_sequence_state(self):
        # the auto name itself can collide (a pre-registered "snap-1"):
        # the refusal must not consume the number either
        agent = Ranger(cwd="/repo")
        agent.snapshot_log.append({"tag": "snap-1", "sha": "S",
                                   "tree": "T", "time": 0.0})
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            with pytest.raises(ValueError, match="already used"):
                agent.snapshot()             # would auto-name "snap-1"
            mine = agent.snapshot("mine")
            nxt = agent.snapshot()
        assert mine["tag"] == "mine"
        assert nxt["tag"] == "snap-2"        # pre-fix: "snap-3"

    def test_successful_numbering_is_byte_identical_to_the_old_order(self):
        # pin of the SUCCESS path: ok, ok2, auto — exactly today's tags
        agent = Ranger(cwd="/repo")
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            a = agent.snapshot("ok")
            b = agent.snapshot("ok2")
            c = agent.snapshot()
            d = agent.snapshot()
        assert [a["tag"], b["tag"], c["tag"], d["tag"]] == [
            "ok", "ok2", "snap-3", "snap-4"]

    def test_auto_snapshot_numbering_unchanged_after_a_refused_call(self):
        # _auto_snapshot names pre-do-{_snap_seq + 1}: a refused
        # snapshot() earlier must not skip the first do() round's number
        agent = Ranger(cwd="/repo", snapshots=True)
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            with pytest.raises(ValueError, match="invalid snapshot tag"):
                agent.snapshot("bad tag!")
        fake2 = FakeGit(agent_replies=["did it\n"])
        with harness_and_git(fake2):
            assert agent.do("fix things") == "did it"
        assert [s["tag"] for s in agent.snapshot_log] == ["pre-do-1"]

    def test_temp_index_env_inherits_child_env_defaults(self):
        # audit A, the hollow test made real: cwd=None + no overlay →
        # _child_env() is None, and the OLD spread handed git an env
        # with NO PATH/HOME — snapshots silently never ran (git not
        # found) for the DEFAULT Ranger(). Inherit FIRST, then overlay.
        agent = Ranger()          # cwd=None — the package default agent
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            agent.snapshot("t")
        env = git_kw(fake, "git", "add", "-A")["env"]
        assert env["PATH"] == os.environ.get("PATH")
        assert env["HOME"] == os.environ.get("HOME")
        assert env["GIT_INDEX_FILE"].startswith("/repo/.git/ranger-index-")

    def test_temp_index_env_overlay_wins_over_os_environ(self):
        # an explicit env= key OVERRIDES the inherited value — merging,
        # not clobbering, in both directions
        agent = Ranger(cwd="/repo",
                       env={"RANGER_TEST_MARKER": "42", "PATH": "/custom"})
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            agent.snapshot("t")
        env = git_kw(fake, "git", "add", "-A")["env"]
        assert env["RANGER_TEST_MARKER"] == "42"
        assert env["PATH"] == "/custom"    # the overlay wins, not os.environ
        assert env["GIT_INDEX_FILE"].startswith("/repo/.git/ranger-index-")

    def test_env_deny_rail_holds_on_the_temp_index_env(self):
        # with_config(env_deny=[...]) strips names from the git child
        # too — a rail the snapshot env could bypass is not a rail
        agent = Ranger().with_config(env_deny=["RANGER_TEST_SECRET"])
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake), \
             mock.patch.dict(os.environ, {"RANGER_TEST_SECRET": "shh"}):
            agent.snapshot("t")
        env = git_kw(fake, "git", "add", "-A")["env"]
        assert "RANGER_TEST_SECRET" not in env
        assert env["PATH"] == os.environ.get("PATH")   # the rest survives

    def test_temp_index_lives_in_the_real_git_dir(self):
        # linked worktree: .git is a FILE, so root/.git was never the
        # git dir — the index follows rev-parse --absolute-git-dir
        agent = Ranger(cwd="/repo")
        fake = FakeGit(git_replies={"absolute-git-dir":
                                    "/repo/.git/worktrees/wt"})
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            agent.snapshot("t")
        index = git_kw(fake, "git", "add", "-A")["env"]["GIT_INDEX_FILE"]
        assert index.startswith("/repo/.git/worktrees/wt/ranger-index-")


# --------------------------------------------------------------------- #
# rollback()

class TestRollback:
    def test_no_snapshot_is_honest_refusal(self):
        agent = Ranger(cwd=".")
        with mock.patch(f"{RANGER_MOD}.run"):
            with pytest.raises(RangerError, match="no snapshot recorded"):
                agent.rollback()

    def test_unknown_tag_is_honest_refusal(self):
        agent = Ranger(cwd=".")
        agent.snapshot_log.append({"tag": "real", "sha": "S", "tree": "T",
                                   "time": 0.0})
        with mock.patch(f"{RANGER_MOD}.run"):
            with pytest.raises(RangerError, match="unknown snapshot tag"):
                agent.rollback("ghost")

    def test_restore_shapes_and_restored_list(self):
        agent = Ranger(cwd="/repo")
        agent.snapshot_log.append({"tag": "t1", "sha": "SHA1", "tree": "TREE1",
                                   "time": 0.0})
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            rb = agent.rollback("t1")
        assert rb["tag"] == "t1" and rb["sha"] == "SHA1"
        assert rb["restored"] == ["a.py", "b.py", "new1.py"]
        argvs = git_calls(fake)
        # diff vs the snapshot decides the "restored" report — BEFORE
        # restoring; issue #25: every path listing is -z NUL-delimited
        # and runs with literal output bytes
        assert ["git", "-c", "core.quotepath=false",
                "diff", "--name-only", "-z", "SHA1"] in argvs
        assert ["git", "-c", "core.quotepath=false",
                "ls-files", "--others", "--exclude-standard", "-z"] in argvs
        assert ["git", "-c", "core.quotepath=false",
                "ls-tree", "-r", "--name-only", "-z", "TREE1"] in argvs
        # the rewind: index+worktree <- snapshot tree, HEAD untouched
        assert ["git", "read-tree", "--reset", "-u", "TREE1"] in argvs
        # leftovers die by exact path, never a shotgun clean
        assert ["git", "clean", "-fd", "--", "new1.py"] in argvs
        assert not any(c[:2] == ["git", "reset"] for c in argvs)
        assert not any("checkout" in c for c in argvs)

    def test_rollback_to_last_snapshot_by_default(self):
        agent = Ranger(cwd="/repo")
        agent.snapshot_log.append({"tag": "older", "sha": "S1", "tree": "T1",
                                   "time": 0.0})
        agent.snapshot_log.append({"tag": "newer", "sha": "S2", "tree": "T2",
                                   "time": 1.0})
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            rb = agent.rollback()
        assert rb["tag"] == "newer"
        assert ["git", "read-tree", "--reset", "-u", "T2"] in git_calls(fake)

    def test_subdir_rollback_covers_the_whole_tree_not_the_subtree(self):
        # audit B: the listings used to run in the SUBDIR cwd, so git
        # answered cwd-relative and root-level leftovers survived
        # while "restored" claimed completeness. snapshot() captures
        # tree-wide (add -A), so the rewind must list and clean from
        # the ROOT: untracked extras BOTH at root and inside the
        # subtree go away, and the tracked rewind stays tree-wide.
        agent = Ranger(cwd="/repo/sub")
        agent.snapshot_log.append({"tag": "t1", "sha": "SHA1",
                                   "tree": "TREE1", "time": 0.0})
        fake = FakeGit(git_replies={
            "diff": "sub/inside.py\x00",
            "ls-files": "root_extra.py\x00sub/inner.py\x00",
            "ls-tree": "",
        })
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            rb = agent.rollback("t1")
        # every listing runs FROM THE REPO ROOT (root-relative paths)
        assert git_kw(fake, "git", "-c", "core.quotepath=false",
                      "diff")["cwd"] == "/repo"
        assert git_kw(fake, "git", "-c", "core.quotepath=false",
                      "ls-files")["cwd"] == "/repo"
        assert git_kw(fake, "git", "-c", "core.quotepath=false",
                      "ls-tree")["cwd"] == "/repo"
        # BOTH extras — root-level AND inside the subtree — die by path
        assert ["git", "clean", "-fd", "--",
                "root_extra.py", "sub/inner.py"] in git_calls(fake)
        assert git_kw(fake, "git", "clean")["cwd"] == "/repo"
        # the tracked rewind stays TREE-WIDE: the whole snapshot tree
        assert ["git", "read-tree", "--reset", "-u", "TREE1"] in git_calls(fake)
        assert git_kw(fake, "git", "read-tree")["cwd"] == "/repo"
        assert rb["restored"] == ["root_extra.py", "sub/inner.py",
                                  "sub/inside.py"]


# --------------------------------------------------------------------- #
# snapshots_prune() — bound the hidden-ref registry (issue #33)

class TestSnapshotsPrune:
    """Prune is ref plumbing only: `git for-each-ref --sort=creatordate`
    lists the ranger namespace oldest-first (each ref's own commit
    records when snapshot() created it), `update-ref -d` deletes the
    surplus oldest refs, and the working tree / index / results are
    never touched."""

    REFS = ("refs/ranger/snapshots/snap-1\n"
            "refs/ranger/snapshots/snap-2\n"
            "refs/ranger/snapshots/pre-until-20260101000000-1-1\n")

    def test_prunes_oldest_refs_beyond_keep_in_order(self):
        agent = Ranger(cwd="/repo")
        agent.snapshot_log = [
            {"tag": "snap-1", "sha": "S1", "tree": "T1", "time": 1.0},
            {"tag": "snap-2", "sha": "S2", "tree": "T2", "time": 2.0},
        ]
        fake = FakeGit(git_replies={"for-each-ref": self.REFS})
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            out = agent.snapshots_prune(keep=2)
        assert out == {"pruned": ["snap-1"],
                       "kept": ["snap-2", "pre-until-20260101000000-1-1"]}
        # ref-deletion evidence: the exact update-ref -d plumbing
        assert ["git", "update-ref", "-d",
                "refs/ranger/snapshots/snap-1"] in git_calls(fake)
        # pruned tags leave the registry — no ghost rollback targets
        assert [s["tag"] for s in agent.snapshot_log] == ["snap-2"]

    def test_ref_not_in_the_log_prunes_by_its_own_recorded_order(self):
        # log gaps (restarts, entries pruned elsewhere) are fine: the
        # order comes from the refs' recorded creation times, not the log
        agent = Ranger(cwd="/repo")
        fake = FakeGit(git_replies={"for-each-ref": self.REFS})
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            out = agent.snapshots_prune(keep=1)
        assert out == {"pruned": ["snap-1", "snap-2"],
                       "kept": ["pre-until-20260101000000-1-1"]}
        deletions = [c for c in git_calls(fake)
                     if c[1:3] == ["update-ref", "-d"]]
        assert deletions == [
            ["git", "update-ref", "-d", "refs/ranger/snapshots/snap-1"],
            ["git", "update-ref", "-d", "refs/ranger/snapshots/snap-2"]]

    def test_keep_covers_everything_prunes_nothing(self):
        agent = Ranger(cwd="/repo")
        fake = FakeGit(git_replies={"for-each-ref": self.REFS})
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            out = agent.snapshots_prune(keep=10)
        assert out["pruned"] == []
        assert not any(c[1:3] == ["update-ref", "-d"]
                      for c in git_calls(fake))

    def test_foreign_refs_are_never_considered_or_deleted(self):
        agent = Ranger(cwd="/repo")
        refs = ("refs/heads/main\nrefs/remotes/origin/main\n"
                "refs/ranger/other\n" + self.REFS)
        fake = FakeGit(git_replies={"for-each-ref": refs})
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            out = agent.snapshots_prune(keep=2)
        deletions = [c for c in git_calls(fake)
                     if c[1:3] == ["update-ref", "-d"]]
        assert deletions == [["git", "update-ref", "-d",
                              "refs/ranger/snapshots/snap-1"]]
        # foreign refs are also absent from the summary — less is more
        assert "main" not in "".join(out["kept"] + out["pruned"])

    def test_non_positive_or_non_int_keep_refuses(self):
        agent = Ranger(cwd="/repo")
        for bad in (0, -3, True, "3", 2.0, None):
            with pytest.raises(ValueError, match="keep must be a positive"):
                agent.snapshots_prune(keep=bad)
        # keep=0 would wipe EVERY safety buffer in one call — minimum 1

    def test_git_failure_is_an_honest_ranger_error(self):
        agent = Ranger(cwd="/repo")
        fake = FakeGit(git_replies={"for-each-ref": ("", 128)})
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            with pytest.raises(RangerError, match="for-each-ref"):
                agent.snapshots_prune(keep=2)
        assert agent.snapshot_log == []    # nothing was claimed pruned


class TestPathsChangedSinceNulDelimited:
    """issue #25: the `-z` path listings keep spaced, non-ASCII and
    renamed paths whole. Fixtures mirror REAL captured output —
    `git diff --name-only -z` emits a rename's two paths as two
    NUL-separated fields (e.g. `deny_target.py\\0deny_me.py\\0`),
    never a merged `old -> new` line; all listings end in a bare NUL.
    """

    def _rolled_back(self, agent, fake):
        agent.snapshot_log.append({"tag": "t1", "sha": "SHA1",
                                   "tree": "TREE1", "time": 0.0})
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            return agent.rollback("t1")

    def test_spaced_and_non_ascii_paths_stay_whole(self):
        agent = Ranger(cwd="/repo")
        # REAL -z formats: spaces never quoted, ü rendered as literal
        # UTF-8 (verified: -z leaves `ünïcode.py` whole, never
        # "\"\\303\\274n\\303\\257code.py\"")
        fake = FakeGit(git_replies={
            "diff": "src/has space.py\x00data/ünïcode.py\x00",
            "ls-files": "new dir/spaced out.py\x00",
            "ls-tree": "data/ünïcode.py\x00",
        })
        rb = self._rolled_back(agent, fake)
        # changed (both) + untracked extra (absent from the tree)
        assert rb["restored"] == sorted(
            ["src/has space.py", "data/ünïcode.py",
             "new dir/spaced out.py"])
        # leftovers die by EXACT whole path — the old newline/space
        # parsing would have shredded both of these on their spaces
        assert ["git", "clean", "-fd", "--",
                "new dir/spaced out.py"] in git_calls(fake)

    def test_rename_pairs_list_both_paths(self):
        agent = Ranger(cwd="/repo")
        # REAL `git diff --name-only -z` bytes after `git mv
        # deny_me.py deny_target.py` plus a plain modification: the
        # rename shows BOTH paths as separate fields; both belong in
        # "restored"
        fake = FakeGit(git_replies={
            "diff": "deny_target.py\x00deny_me.py\x00ok.py\x00",
            "ls-files": "",
            "ls-tree": "",
        })
        rb = self._rolled_back(agent, fake)
        assert rb["restored"] == ["deny_me.py", "deny_target.py", "ok.py"]


# --------------------------------------------------------------------- #
# best-effort hooks and loop integration

class TestAutoSnapshotAndLoops:
    def test_snapshots_off_means_no_git_calls(self):
        agent = Ranger(cwd=".", snapshots=False)
        fake = FakeGit(agent_replies=["did it\n"])
        with harness_and_git(fake):
            assert agent.do("fix things") == "did it"
        assert git_calls(fake) == []
        assert len(fake.runs) == 1 and fake.runs[0][0] == "opencode"

    def test_do_snapshots_best_effort(self):
        agent = Ranger(cwd="/repo", snapshots=True)
        fake = FakeGit(agent_replies=["did it\n"])
        with harness_and_git(fake):
            assert agent.do("fix things") == "did it"
        assert argv_of(fake, "git", "update-ref")
        assert [s["tag"] for s in agent.snapshot_log] == ["pre-do-1"]

    def test_do_survives_non_git_cwd(self):
        agent = Ranger(cwd=".", snapshots=True)
        fake = FakeGit(agent_replies=["did it\n"], git_fails=True)
        with harness_and_git(fake):
            assert agent.do("fix things") == "did it"   # never claimed
        assert agent.snapshot_log == []

    def test_until_rollback_on_fail_restores_tree(self):
        agent = Ranger(cwd="/repo", timeout=30, retries=0)
        # agent answers in order: pre-check NO, ask step, do report, NO
        fake = FakeGit(agent_replies=["NO\n", "one more step\n",
                                      "changed stuff\n", "NO\n"])
        with harness_and_git(fake):
            result = agent.until("goal", max_iter=1, condition="c",
                                 rollback_on_fail=True)
        assert result["achieved"] is False
        assert result["rolled_back"] is True
        assert result["rollback"]["tag"] == result["rollback"]["tag"].strip()
        assert result["rollback"]["restored"] == ["a.py", "b.py", "new1.py"]
        assert argv_of(fake, "git", "read-tree")
        # the snapshot predates round 1: update-ref arrives before the ask
        assert idx_of(fake, "git", "update-ref") < idx_of_agent_call(fake, 2)

    def test_until_rollback_on_fail_without_git_is_honest(self):
        agent = Ranger(cwd="/somewhere", timeout=30, retries=0)
        fake = FakeGit(agent_replies=["NO\n", "step\n", "report\n", "NO\n"],
                       git_fails=True)
        with harness_and_git(fake):
            result = agent.until("goal", max_iter=1, condition="c",
                                 rollback_on_fail=True)
        assert result["achieved"] is False
        assert "rolled_back" not in result       # nothing was claimed
        assert "rollback" not in result

    def test_until_green_never_rolls_back(self):
        agent = Ranger(cwd="/repo", timeout=30, retries=0)
        fake = FakeGit(agent_replies=["NO\n", "step\n", "report\n", "YES\n"])
        with harness_and_git(fake):
            result = agent.until("goal", max_iter=1, condition="c",
                                 rollback_on_fail=True)
        assert result["achieved"] is True
        assert "rolled_back" not in result
        assert not any("read-tree" in c for c in git_calls(fake))

    def test_pre_loop_tags_stay_unique_within_the_same_second(self):
        # issue #23: bare second-resolution tags collided — two
        # snapshots in one second raised and crashed the loop
        agent = Ranger(cwd="/repo")
        fake = FakeGit()
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            t1 = agent._pre_loop_snapshot("until")
            t2 = agent._pre_loop_snapshot("until")
        assert t1 != t2
        assert t1.startswith("pre-until-") and t2.startswith("pre-until-")
        assert [s["tag"] for s in agent.snapshot_log] == [t1, t2]

    def test_two_rollback_loops_in_one_second_both_restore(self):
        # the exact #23 crash: two rollback_on_fail loops started fast
        agent = Ranger(cwd="/repo", timeout=30, retries=0)
        fake = FakeGit(agent_replies=["NO\n"] * 8)
        with harness_and_git(fake):
            r1 = agent.until("goal", max_iter=1, condition="c",
                             rollback_on_fail=True)
            r2 = agent.until("goal", max_iter=1, condition="c",
                             rollback_on_fail=True)
        assert r1["achieved"] is False and r2["achieved"] is False
        assert r1["rolled_back"] is True and r2["rolled_back"] is True
        assert r1["rollback"]["tag"] != r2["rollback"]["tag"]
        assert len(agent.snapshot_log) == 2

    def test_until_survives_a_valueerror_snapshot_failure(self):
        # belt-and-braces: even a non-RangerError failure (duplicate or
        # invalid tag) degrades to the honest no-snapshot result
        agent = Ranger(cwd="/repo", timeout=30, retries=0)
        fake = FakeGit(agent_replies=["NO\n", "step\n", "report\n", "NO\n"])
        with harness_and_git(fake):
            with mock.patch.object(agent, "snapshot",
                                   side_effect=ValueError(
                                       "snapshot tag already used: x")):
                result = agent.until("goal", max_iter=1, condition="c",
                                     rollback_on_fail=True)
        assert result["achieved"] is False
        assert "rolled_back" not in result   # nothing was claimed
        assert "rollback" not in result

    def test_auto_snapshot_survives_a_duplicate_auto_tag(self):
        # _auto_snapshot's "never raises" contract vs a ValueError the
        # pre-registered user tag "pre-do-1" provokes
        agent = Ranger(cwd="/repo", snapshots=True)
        agent.snapshot_log.append({"tag": "pre-do-1", "sha": "S",
                                   "tree": "T", "time": 0.0})
        fake = FakeGit(agent_replies=["did it\n"])
        with harness_and_git(fake):
            assert agent.do("fix things") == "did it"   # skipped, logged
        assert [s["tag"] for s in agent.snapshot_log] == ["pre-do-1"]

    def test_unknown_option_fails_before_the_snapshot(self):
        # second-pass audit: _write_spec used to run the pre-write
        # auto-snapshot (a REAL ref write) before the run seam rejected
        # the typo — a refused call must never leave a phantom ref
        agent = Ranger(cwd="/repo", snapshots=True)
        fake = FakeGit()
        with harness_and_git(fake):
            with pytest.raises(TypeError, match="unknown run option"):
                agent.write("x", tiemout=5)   # typo'd timeout
        assert agent.snapshot_log == []   # no phantom snapshot recorded
        assert git_calls(fake) == []      # and no git ran at all


# --------------------------------------------------------------------- #
# commit() — the honest REPO-WIDE staging contract (audit C)

class TestCommitScope:
    """Audit C decision: staging stays tree-wide (`git add -A --` with
    NO pathspec), pinned by tests outside this file; the docstring and
    API.md now SAY so instead of claiming "the agent's work in cwd".
    cwd decides where git runs, not what is staged — the repo-wide
    porcelain check matches the repo-wide staging, so the rails see
    exactly what gets committed."""

    def test_add_stages_tree_wide_no_pathspec(self):
        agent = Ranger(cwd="/repo/sub")
        fake = FakeGit(git_replies={
            "status": " M sub/a.py\x00?? root_outside.py\x00",
            "commit": "",
        })
        with mock.patch(f"{RANGER_MOD}.run", side_effect=fake):
            sha = agent.commit("work")
        assert sha == "/repo"    # the rev-parse reply doubles as the sha
        argvs = git_calls(fake)
        # tree-wide staging: NO pathspec limits the add to the subtree —
        # a file changed OUTSIDE cwd is staged too (the honest contract)
        assert [c for c in argvs if c[:2] == ["git", "add"]] == \
            [["git", "add", "-A", "--"]]
        assert ["git", "commit", "-m", "work"] in argvs


def argv_of(fake, *prefix):
    for c in fake.runs:
        if c[:len(prefix)] == list(prefix):
            return c
    return None


def idx_of(fake, *prefix):
    for i, c in enumerate(fake.runs):
        if c[:len(prefix)] == list(prefix):
            return i
    return -1


def idx_of_agent_call(fake, n):
    agent_calls = [i for i, c in enumerate(fake.runs) if c[0] != "git"]
    return agent_calls[n - 1] if len(agent_calls) >= n else -1
