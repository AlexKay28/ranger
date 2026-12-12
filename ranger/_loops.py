"""Bounded agent loops: gates and verdicts, until/attempt/resolve/fix — mechanical verdicts, honest budgets, never a sympathy pass."""
from __future__ import annotations

import asyncio
import itertools
import os
import subprocess
import time

from ._util import (_LOG, _clip, _interrupt_payload, _kill_tree,
                    RangerError, GATE_OUT_CLIP,
                    DIAGNOSIS_CLIP, APPROX_CHARS_PER_TOKEN)
from ._contracts import (_exec_prompt, _plan_prompt, _plan_step_prompt,
                         _resolve_step_prompt)
from ._runlog import append_run_log, loop_outcome_record

# process-wide pre-loop tag counter: two rollback loops started inside
# the same second (or two agents in one process) can never collide (#23)
_PRELOOP_TAG_SEQ = itertools.count(1)


def _predicate_text(goal: str, gate_cmd, condition) -> str:
    """The caller's DECLARED definition-of-done, verbatim (issue #76).

    One resolver for every bounded loop's bar, reused by the
    `_verdict` twins (the knowledge lives HERE, next to them — law 5):
    a gate_cmd string is the command line; a gate_cmd SEQUENCE is its
    documented semantics ``part1 && part2 && ...`` (exactly what
    `_gate_sequence` runs — a short-circuit AND, see its docstring);
    else the condition claim the agent verdicts YES/NO on; else the
    frozen goal-fallback sentence `_verdict` itself checks. Never an
    invention: every branch quotes machinery that already gates the
    loop mechanically (law 3), so the audit trail records the bar the
    loop actually shipped against — the string, plus its
    `digest_prefix` digest at the record seam — never a paraphrase.
    """
    if gate_cmd is not None:
        if isinstance(gate_cmd, str):
            return gate_cmd
        return " && ".join(gate_cmd)
    if condition is not None:
        return condition
    return f"the goal is fully achieved: {goal}"


def _validate_gate_timeout(timeout) -> None:
    """Refuse an invalid gate timeout BEFORE any subprocess spawn.

    gate()'s contract is a positive number of seconds (or None for the
    instance default); anything else would only blow up inside
    `communicate()` AFTER the gate process is already running — an
    orphaned child for a caller who never got a real chance. Rejects
    non-numbers and numbers <= 0 (bools are ints, but never a sane
    timeout — they refuse like any other non-number).
    """
    if timeout is None:
        return
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ValueError(
            f"gate timeout must be None (instance default) or a number "
            f"of seconds, got {timeout!r}")
    if timeout <= 0:
        raise ValueError(
            f"gate timeout must be a positive number of seconds, "
            f"got {timeout!r}")


class LoopsMixin:
    """Mixin — composed into ranger.Ranger (no bases)."""

    def _gate_ev(self, command: str, timeout: float | None = None) -> tuple[bool, str]:
        """gate() with evidence: returns (ok, clipped output tail).

        The tail is stdout+stderr, clipped, so until() can report WHY
        the gate stayed red — a boolean alone is not a diagnosis. The
        gate timeout validates here, at the one shared gate spawn
        seam: an invalid value refuses BEFORE any subprocess exists
        (a direct gate() call and every loop round raise the same
        ValueError).
        """
        _validate_gate_timeout(timeout)
        try:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=self.cwd,
                env=self._child_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,  # own pg: cleanup has a real target
            )
        except FileNotFoundError:
            raise RangerError(
                f"gate() could not spawn a shell for: {command}"
            ) from None
        except OSError as exc:
            raise RangerError(f"gate() could not run {command!r}: {exc}") from None
        try:
            out, err = proc.communicate(
                timeout=timeout if timeout is not None else self.timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            return False, f"gate timed out after {timeout if timeout is not None else self.timeout}s"
        except KeyboardInterrupt:
            _kill_tree(proc)
            raise
        return proc.returncode == 0, _clip((out or "") + (err or ""), GATE_OUT_CLIP)

    def _gate_sequence(self, gate_cmd, timeout):
        """Run a gate SEQUENCE: short-circuit on the first red part.

        The semantics of `part1 && part2 && ...` with a per-part
        breakdown, so a red verdict names the exact sub-check that
        failed (the false-red lesson: never diagnose a compound gate
        from one blended blob).
        """
        if not gate_cmd:
            raise RangerError("gate_cmd sequence must not be empty")
        parts = []
        for cmd in gate_cmd:
            self._gate_last = None
            ok = self.gate(cmd, timeout=timeout)
            ev = self._gate_last
            parts.append({"cmd": cmd, "ok": ok,
                          "output": ev[1] if ev else ""})
            _LOG.info("gate sequence %d/%d · %s · %s", len(parts),
                      len(gate_cmd), cmd, "ok" if ok else "RED")
            if not ok:
                break
        failed = next((p for p in parts if not p["ok"]), None)
        all_ok = failed is None
        out = failed["output"] if failed else parts[-1]["output"]
        return all_ok, out, parts

    def _gate_evidence(self, gate_cmd, timeout: float | None = None):
        """Evaluate gate_cmd — a single command string OR a sequence.

        Returns (ok, output_tail, parts) — parts is None for a plain
        string gate, and a list of {"cmd", "ok", "output"} for a list.
        """
        if isinstance(gate_cmd, str):
            self._gate_last = None
            ok = self.gate(gate_cmd, timeout=timeout)
            ev = self._gate_last
            return ok, (ev[1] if ev else ""), None
        return self._gate_sequence(gate_cmd, timeout)

    def _verdict(self, goal, gate_cmd, condition, **ov):
        """One mechanical verdict, shared by until()/attempt()/resolve().

        Returns (ok, last_gate_dict). For a gate_cmd sequence, last_gate
        gains a "parts" breakdown naming the sub-check that failed — for
        a plain string gate the dict stays exactly {"kind", "ok",
        "output"} (backward compatible).
        """
        if gate_cmd is not None:
            ok, out, parts = self._gate_evidence(gate_cmd,
                                                 timeout=ov.get("timeout"))
            last_gate = {"kind": "gate_cmd", "ok": ok, "output": out}
            if parts is not None:
                last_gate["parts"] = parts
            return ok, last_gate
        # mechanical verdicts never read a presentation option: the
        # internal check() calls force evidence=None so a policy
        # with_config(evidence=True) can never turn a RED gate green
        # (a non-empty evidence dict is always truthy) — bare bool only.
        ov_mechanical = {**ov, "evidence": None}
        if condition is not None:
            ok = self.check(condition, **ov_mechanical)
            return ok, {"kind": "condition", "ok": ok, "output": ""}
        ok = self.check(
            _predicate_text(goal, gate_cmd, condition), **ov_mechanical)
        return ok, {"kind": "check", "ok": ok, "output": ""}

    async def _verdict_async(self, goal, gate_cmd, condition, **ov):
        """One mechanical verdict on the async seam — twin of _verdict().

        The gate keeps its BLOCKING subprocess seam exactly as today
        (no thread executor, no second transport) — `_gate_ev` rides
        the same `ranger._engine._Popen`-adjacent subprocess seam here
        too. `check_async` runs its sync verdict shaping inline;
        `do_async` (issue #46) keeps the identical rails subprocess
        calls but runs them off the event loop via `asyncio.to_thread`,
        serialized per agent while its rails are active. Only the
        agent verdicts (`condition` / the check fallback) move to
        `check_async`, because only those are model calls. Returns
        (ok, last_gate_dict) with the identical
        shape: {"kind", "ok", "output"} (+ "parts" for gate lists).
        """
        if gate_cmd is not None:
            # blocking, by parity with the sync loop — a gate spawn is
            # a shell run, never a harness CLI call (do_async's rails
            # git helpers are the to_thread exception, not this seam)
            ok, out, parts = self._gate_evidence(gate_cmd,
                                                 timeout=ov.get("timeout"))
            last_gate = {"kind": "gate_cmd", "ok": ok, "output": out}
            if parts is not None:
                last_gate["parts"] = parts
            return ok, last_gate
        # same evidence=None pin as _verdict: a policy
        # with_config(evidence=True) must not be able to turn a RED
        # gate green (a non-empty evidence dict is always truthy)
        ov_mechanical = {**ov, "evidence": None}
        if condition is not None:
            ok = await self.check_async(condition, **ov_mechanical)
            return ok, {"kind": "condition", "ok": ok, "output": ""}
        ok = await self.check_async(
            _predicate_text(goal, gate_cmd, condition), **ov_mechanical)
        return ok, {"kind": "check", "ok": ok, "output": ""}

    def _pre_loop_snapshot(self, who: str):
        """Best-effort pre-loop snapshot for rollback_on_fail (None=absent).

        Tags append pid + a process-wide monotonic counter after the
        timestamp (issue #23): same-second loop starts used to collide
        on the bare-second tag and crash through this guard. ValueError
        is caught alongside RangerError — the only honest outcomes are
        a tag or None, never an exception.
        """
        tag = (f"pre-{who}-{time.strftime('%Y%m%d%H%M%S')}"
               f"-{os.getpid()}-{next(_PRELOOP_TAG_SEQ)}")
        try:
            return self.snapshot(tag)["tag"]
        except (RangerError, ValueError) as exc:
            # best-effort and logged — never claimed when absent
            _LOG.info("%s rollback_on_fail: no snapshot (%s)", who, exc)
            return None

    def _rollback_on_red(self, result: dict, snap_tag) -> None:
        """Attach honest rollback evidence to a red-budget result.

        Mutates `result` in place: rolled_back True/False plus the
        snapshot tag and either the restored paths or the error —
        absent snap_tag leaves both keys out (nothing claimed).
        """
        try:
            rb = self.rollback(snap_tag)
            result["rolled_back"] = True
            result["rollback"] = {"tag": snap_tag,
                                   "restored": rb["restored"]}
        except RangerError as exc:
            result["rolled_back"] = False
            result["rollback"] = {"tag": snap_tag, "error": str(exc)}

    def _loop_run_log(self, ov: dict):
        """The loop's own run_log: per-call ov beats the instance
        attribute — the same precedence the merged options seam
        gives every run key (a per-call run_log=None turns the
        outcome row off under an on-policy agent, like any run)."""
        return ov["run_log"] if "run_log" in ov else self.run_log

    def _outcome_trace(self, ov: dict, loop_kind: str, predicate: str) -> dict:
        """The exit seams' loop-outcome trace (issue #76): what to
        record, precomputed so the shared seams stay parameter-lean.
        `predicate` is the caller's declared bar — see
        `_predicate_text`; `run_log` decides alone whether anything
        is appended (None = off, the loop records nothing)."""
        return {"run_log": self._loop_run_log(ov),
                "kind": loop_kind, "predicate": predicate}

    def _log_loop_outcome(self, trace: dict, ok: bool, iterations: int,
                          budget_exhausted: bool = False) -> None:
        """Append the loop's ONE outcome row — issue #76, inert when off.

        Called at every COMPLETED bounded-loop exit (achieved,
        exhausted-red, vacuous-green, zero-round budget) so the
        declared predicate + digest + verdict always land together;
        an interrupted loop never completes and appends nothing.
        Strict append like every completion seam: with a run_log
        armed, a refused record refuses the call (never a silent
        skip); with none armed this is a one-line no-op.
        """
        if trace["run_log"] is None:
            return
        append_run_log(trace["run_log"], loop_outcome_record(
            trace["kind"], ok, iterations, trace["predicate"],
            budget_exhausted))

    def _red_result(self, bounded: tuple, base_for, snap_tag,
                    outcome: "dict | None" = None) -> dict:
        """Compose a bounded loop's final result, red or green.

        The ONE loop-exit composition every bounded pair shares (law
        5): a completed round's result returns as-is; a red budget
        instead gets the caller's base dict — `base_for(executed)` is
        the honest FAILED/not-achieved shape as a function of the
        executed round count — gains ``budget_exhausted: True`` when
        the spend budget (not max_iter) stopped it, and restores the
        tree when rollback_on_fail armed a snapshot (``snap_tag`` is
        armed only when it did, so it decides alone). Byte-identical
        compositions for sync and async twins by construction, and
        never a fabricated success (law 3).

        Issue #76: this is also the audit trail's loop-outcome seam —
        every rounds-concluding exit appends ONE outcome row carrying
        the declared predicate beside the final verdict (`outcome` is
        the `_outcome_trace` dict; None keeps the composition
        byte-identical, like an off run_log).
        """
        done, green, executed, budget_exhausted = bounded
        if done:
            result = green
        else:
            result = base_for(executed)
            if budget_exhausted:
                result["budget_exhausted"] = True
            if snap_tag is not None:
                self._rollback_on_red(result, snap_tag)
        if outcome is not None:
            self._log_loop_outcome(outcome, done, executed,
                                   budget_exhausted)
        return result

    def _until_round(self, goal, gate_cmd, condition, steps, ov,
                     last_gate=None):
        """One until() round: ask a step, do it, gate it.

        The do() prompt is built from the frozen `_exec_prompt` (law 1):
        the COMPLETE goal plus the planned step — and on retries the
        latest gate diagnostic — so a memoryless execution call still
        sees the full contract, never a collapsed one-liner (issue #41).
        The planning ask keeps its one-line step; the `steps` list
        stays one-liners. Returns (step, report, ok, last_gate) — the
        caller owns budget and honesty rules; this helper never
        decides them.
        """
        attempted = "\n".join(f"- {s}" for s in steps) or "- none"
        step = self.ask(_plan_step_prompt(goal, attempted), **ov).strip()
        report = self.do(_exec_prompt(goal, step, last_gate), **ov)
        return step, report, *self._verdict(goal, gate_cmd, condition, **ov)

    @staticmethod
    def _validate_max_iter(value, minimum: int = 0) -> None:
        """max_iter: a real int >= minimum — bools refused everywhere.

        One guard for every bounded loop (issue #26): until/resolve/
        refine_with document minimum=0 (a valid zero-round budget),
        fix demands minimum=1 — whichever loop, the SAME bad value
        raises the SAME ValueError shape.
        """
        if (not isinstance(value, int) or isinstance(value, bool)
                or value < minimum):
            raise ValueError(
                f"max_iter must be an int >= {minimum}, got {value!r}")

    @staticmethod
    def _validate_token_budget(token_budget) -> None:
        """token_budget: None (off) or a positive int — refuse the rest."""
        if token_budget is None:
            return
        if (not isinstance(token_budget, int) or isinstance(token_budget, bool)
                or token_budget < 1):
            raise ValueError(
                f"token_budget must be a positive int, got {token_budget!r}")

    def _budget_guard(self, token_budget):
        """Predicate: True while the loop may run another round.

        Charges the cumulative `agent.costs` ledger: when the backend
        reports real tokens they decide, else chars divided by
        APPROX_CHARS_PER_TOKEN (the quote() estimate — a preview, not a
        bill). The metric is FIXED at loop entry so tokens/chars can
        never mix mid-flight. Checked BEFORE each round: a round in
        flight is never cancelled — see the KeyboardInterrupt contract.
        """
        if token_budget is None:
            return None
        c0 = self.costs
        use_tokens = c0["tokens_in"] is not None
        tokens0 = c0["tokens_in"] or 0
        chars0 = c0["chars_in"]

        def may_continue():
            c = self.costs
            if use_tokens and c["tokens_in"] is not None:
                spent = (c["tokens_in"] or 0) - tokens0
            else:
                spent = (c["chars_in"] - chars0) / APPROX_CHARS_PER_TOKEN
            return spent < token_budget

        return may_continue

    def _bounded_rounds(self, label: str, max_iter: int,
                        round_fn, interrupt_state, may_continue=None):
        """Shared until/resolve skeleton: rounds, interrupt, exhaustion.

        The ONE driver for both seams: a plain `round_fn(i)` runs
        synchronously (the sync loops, unchanged), while a coroutine
        `round_fn` (the async twins, issue #19) makes this method
        return an AWAITABLE of the same skeleton —
        `_bounded_rounds_awaited` below — so rounds, budgets and the interrupt story
        are defined in one place and a twin can never fork them.

        `round_fn(i)` runs one round and returns a COMPLETED result dict
        to return immediately, or None to keep iterating (it also updates
        `interrupt_state()`-visible progress along the way).
        `interrupt_state()` yields the exact payload a cancelled loop
        must carry. `may_continue()` (optional, from `_budget_guard`) is
        checked before every round; returning (done: bool, result,
        iterations_executed, budget_exhausted: bool). Honest by
        construction: a max_iter/token budget never fabricates success —
        `done` is False and the caller composes the red result.
        """
        if asyncio.iscoroutinefunction(round_fn):
            return self._bounded_rounds_awaited(
                label, max_iter, round_fn, interrupt_state, may_continue)
        executed = 0
        try:
            for i in range(1, max_iter + 1):
                if may_continue is not None and not may_continue():
                    return False, None, executed, True
                executed = i
                done_result = round_fn(i)
                if done_result is not None:
                    return True, done_result, executed, False
        except KeyboardInterrupt:
            raise KeyboardInterrupt(
                _interrupt_payload(label, interrupt_state())) from None
        return False, None, executed, False

    async def _bounded_rounds_awaited(self, label: str, max_iter: int,
                                      round_fn, interrupt_state,
                                      may_continue=None):
        """Awaitable pass over the exact `_bounded_rounds` skeleton
        (issue #19) — reached through `_bounded_rounds` when the loop
        twin hands it a coroutine round, never called directly.

        Interrupt honesty, documented contract: `asyncio.CancelledError`
        — the asyncio world's interrupt, raised at whatever await the
        task was parked on — maps to the SAME KeyboardInterrupt payload
        story the sync skeleton raises on Ctrl+C: one honest note, the
        partial state survived, nothing claimed complete. The CLI
        subprocess was already killed by the async transport's
        CancelledError handling (`_spawn_async`), so the mapping here
        is purely about the message, never about cleanup.
        """
        executed = 0
        try:
            for i in range(1, max_iter + 1):
                if may_continue is not None and not may_continue():
                    return False, None, executed, True
                executed = i
                done_result = await round_fn(i)
                if done_result is not None:
                    return True, done_result, executed, False
        except (KeyboardInterrupt, asyncio.CancelledError):
            raise KeyboardInterrupt(
                _interrupt_payload(label, interrupt_state())) from None
        return False, None, executed, False

    def _until_loop(self, goal, gate_cmd, condition, steps, progress,
                    ov, max_iter, snap_tag, may_continue=None):
        """Closures + bounded rounds for until(); composes the red result.

        Pure until()-specific orchestration: the round body, the
        cancelled-loop payload, the exhausted-budget result and the
        optional rollback all in one place. The interrupt payload and
        the red base are the SAME honest shape — one `_red_state`
        factory builds both, so the caller's interrupt note and the
        returned red result can never disagree.
        """
        def _red_state():
            return {"achieved": False, "iterations": len(steps),
                    "steps": steps, "report": progress["report"],
                    "last_gate": progress["last_gate"]}

        def _round(i):
            step, report, ok, last_gate = self._until_round(
                goal, gate_cmd, condition, steps, ov,
                progress["last_gate"])
            steps.append(step)
            progress["report"], progress["last_gate"] = report, last_gate
            _LOG.info("until iteration %d/%d · gate(%s) → %s",
                      i, max_iter, last_gate["kind"],
                      "achieved" if ok else "not achieved")
            if ok:
                return {"achieved": True, "iterations": i, "steps": steps,
                        "report": report, "last_gate": last_gate}
            return None

        return self._red_result(
            self._bounded_rounds("until", max_iter, _round,
                                 _red_state, may_continue),
            lambda _executed: _red_state(),
            snap_tag,
            outcome=self._outcome_trace(
                ov, "until",
                _predicate_text(goal, gate_cmd, condition)))

    def until(
        self,
        goal: str,
        max_iter: int = 5,
        gate_cmd: str | list | None = None,
        condition: str | None = None,
        rollback_on_fail: bool = False,
        token_budget: int | None = None,
        **ov,
    ) -> dict:
        """The loop primitive: plan → do → verify, repeated until green.

        Each iteration asks for ONE concrete next step toward the goal,
        executes it with do(), then decides achieved/not via a mechanical
        gate — either `gate_cmd` (shell command, exit code decides; or a
        list of commands, run in order, short-circuiting on the first
        red — last_gate then carries a per-part breakdown) or `condition`
        (agent-verified YES/NO). With neither, the gate falls
        back to `check("the goal is fully achieved: {goal}")`. The do()
        prompt is the COMPLETE goal plus the planned step — and, on
        retries, the latest gate diagnostic — so a memoryless
        execution call still sees the full contract, never a
        collapsed one-liner (#41).

        Honesty rule 1: the gate is evaluated BEFORE any agent work. A
        gate that is green before iteration 1 is vacuous — the return is
        `{"achieved": True, "iterations": 0, "steps": [],
        "report": "", "already_green": True}` so "it was green all
        along" can never masquerade as "the agent made it green". The
        pre-check costs one gate evaluation (a shell run for gate_cmd,
        one model run for condition) and is refunded whenever it saves a
        wasted iteration.

        Every return also carries `last_gate`: `{"kind", "ok", "output"}`
        — the mechanical verdict's own evidence (gate_cmd output tail,
        or "" for agent-verified conditions), so a red outcome is a
        diagnosis, not a dead end.

        Honesty rule 2 (unchanged): max_iter exhausted -> achieved=False,
        never a sympathy iteration because the agent says it's "almost
        done". max_iter must be a real int >= 0 — bools are refused
        (`True` is not a 1-iteration budget); 0 is a valid zero-round
        budget that spends nothing beyond the pre-verdict.

        `token_budget=N` bounds the loop by SPEND as well: the
        cumulative `agent.costs` ledger is charged per round — real
        tokens when the backend reports them, else chars/4 (the same
        quote() estimate — a preview, not a bill). Checked BEFORE each
        round, so a round in flight is never cancelled; when the
        budget — not max_iter — stops the loop, the red result carries
        `budget_exhausted: True`. The metric (tokens vs chars) is fixed
        at loop entry; none of this fabricates success.

        Recoverability (issue #7): `rollback_on_fail=True` takes a git
        snapshot before round 1 and, when the budget ends red, restores
        the working tree to it — the result then carries
        `rolled_back: True` plus `rollback: {"tag", "restored"}`. Best
        effort and honest: with no git repo (or a failed snapshot) the
        outcome records `rolled_back: False` and never claims a restore.

            agent.until("tests folder has coverage for parse()",
                        gate_cmd="python -m pytest -q",
                        rollback_on_fail=True)
        """
        self._validate_max_iter(max_iter)
        self._validate_token_budget(token_budget)
        # keys AND values refuse-early too (bad effort/typo kwarg must
        # never leave a phantom pre-loop snapshot ref behind)
        self._validate_ov(ov)
        # -- gate sanity pre-check: vacuous-green detection ------------ #
        pre_ok, pre_gate = self._verdict(goal, gate_cmd, condition, **ov)
        if pre_ok:
            _LOG.info("until pre-check · gate(%s) already green — no work needed",
                      pre_gate["kind"])
            self._log_loop_outcome(self._outcome_trace(
                ov, "until",
                _predicate_text(goal, gate_cmd, condition)), True, 0)
            return {"achieved": True, "iterations": 0, "steps": [],
                    "report": "", "already_green": True,
                    "last_gate": pre_gate}
        steps: list[str] = []
        progress = {"report": "", "last_gate": {}}
        snap_tag = self._pre_loop_snapshot("until") if rollback_on_fail else None
        may_continue = self._budget_guard(token_budget)
        return self._until_loop(goal, gate_cmd, condition, steps, progress,
                                ov, max_iter, snap_tag, may_continue)

    async def _until_loop_async(self, goal, gate_cmd, condition, steps,
                                progress, ov, max_iter, snap_tag,
                                may_continue=None):
        """Closures + bounded rounds for until_async(); composes red.

        Twin of `_until_loop()`: the round body (ask_async → do_async →
        verdict, i.e. `_until_round()` with the two model calls on the
        async transports — law 1, same frozen prompts) is a coroutine
        inline, so `_bounded_rounds` hands back its awaitable skeleton
        (`_bounded_rounds_awaited`) — same rounds counter, same budget
        guard, same KeyboardInterrupt payload contract, one definition.
        The red/budget_exhausted result and the optional rollback are
        composed through the shared `_red_result` seam, byte-identical
        to the sync loop's result dict.
        """
        def _red_state():
            return {"achieved": False, "iterations": len(steps),
                    "steps": steps, "report": progress["report"],
                    "last_gate": progress["last_gate"]}

        async def _round(i):
            attempted = "\n".join(f"- {s}" for s in steps) or "- none"
            step = (await self.ask_async(
                _plan_step_prompt(goal, attempted), **ov)).strip()
            report = await self.do_async(
                _exec_prompt(goal, step, progress["last_gate"]), **ov)
            ok, last_gate = await self._verdict_async(
                goal, gate_cmd, condition, **ov)
            steps.append(step)
            progress["report"], progress["last_gate"] = report, last_gate
            _LOG.info("until iteration %d/%d · gate(%s) → %s",
                      i, max_iter, last_gate["kind"],
                      "achieved" if ok else "not achieved")
            if ok:
                return {"achieved": True, "iterations": i, "steps": steps,
                        "report": report, "last_gate": last_gate}
            return None

        return self._red_result(
            await self._bounded_rounds("until", max_iter, _round,
                                       _red_state, may_continue),
            lambda _executed: _red_state(),
            snap_tag,
            outcome=self._outcome_trace(
                ov, "until",
                _predicate_text(goal, gate_cmd, condition)))

    async def until_async(
        self,
        goal: str,
        max_iter: int = 5,
        gate_cmd: str | list | None = None,
        condition: str | None = None,
        rollback_on_fail: bool = False,
        token_budget: int | None = None,
        **ov,
    ) -> dict:
        """Async twin of until(): plan → do → verify, repeated until green.

        Same contract, same frozen prompts, byte-identical result dicts
        as until() — the round body awaits the primitive async twins
        (`ask_async`, `do_async`, and `check_async` for condition /
        check-fallback verdicts), building the planning and execution
        prompts from the SAME frozen `_plan_step_prompt` /
        `_exec_prompt` templates as the sync round (#41) — the full
        goal, the planned step and the latest gate diagnostic travel
        with do_async() too. The `gate_cmd` verdict keeps the
        BLOCKING subprocess seam exactly as the sync path runs it (no
        thread executor; `do_async`'s own rails helpers — the identical
        git calls — run off the loop via `asyncio.to_thread`, issue
        #46). One round = one ask + one do + one gate, unchanged economics.

        Honesty rules, mirrored one for one (law 3: budgets never
        fabricate success): the vacuous-green pre-check runs before any
        agent work; `max_iter` must be a real int >= 0 (bools refused);
        `token_budget=N` charges the `agent.costs` ledger before each
        round and a budget stop returns `budget_exhausted: True`, never
        `achieved: True`; `rollback_on_fail=True` snapshots before round
        1 and restores on a red budget, exactly like until().

        Interrupt honesty — the documented mapping: the sync loop
        raises `KeyboardInterrupt` carrying the partial-state payload;
        here `asyncio.CancelledError` (the asyncio world's interrupt)
        is caught by the shared skeleton and re-raised as the SAME
        `KeyboardInterrupt` with the SAME payload note — nothing claimed
        complete, the steps already paid for survive in the message.
        The CLI subprocess kill on cancellation is the transport's own
        contract (`_spawn_async`), shared with every async twin.

            asyncio.run(agent.until_async("tests pass",
                                           gate_cmd="python -m pytest -q",
                                           max_iter=3, token_budget=20_000))
        """
        self._validate_max_iter(max_iter)
        self._validate_token_budget(token_budget)
        # keys AND values refuse-early too (law 5: a bad effort/typo
        # kwarg must never leave a phantom pre-loop snapshot ref behind)
        self._validate_ov(ov)
        # -- gate sanity pre-check: vacuous-green detection ------------ #
        pre_ok, pre_gate = await self._verdict_async(
            goal, gate_cmd, condition, **ov)
        if pre_ok:
            _LOG.info("until pre-check · gate(%s) already green — no work needed",
                      pre_gate["kind"])
            self._log_loop_outcome(self._outcome_trace(
                ov, "until",
                _predicate_text(goal, gate_cmd, condition)), True, 0)
            return {"achieved": True, "iterations": 0, "steps": [],
                    "report": "", "already_green": True,
                    "last_gate": pre_gate}
        steps: list[str] = []
        progress = {"report": "", "last_gate": {}}
        snap_tag = self._pre_loop_snapshot("until") if rollback_on_fail else None
        may_continue = self._budget_guard(token_budget)
        return await self._until_loop_async(
            goal, gate_cmd, condition, steps, progress,
            ov, max_iter, snap_tag, may_continue)

    def attempt(
        self,
        goal: str,
        gate_cmd: str | list | None = None,
        condition: str | None = None,
        **ov,
    ) -> dict:
        """The single-shot honest sibling of until(): ONE do(), one verdict.

        Runs `do(goal)` exactly once, then decides passed/not via the
        same mechanical gate as until() — `gate_cmd` (shell command, or
        a list of commands run in order with a per-part breakdown in
        last_gate, exit code decides), else `condition` (agent-verified
        YES/NO), else `check("the goal is fully achieved: {goal}")`.

        Like until(), the gate is evaluated BEFORE any agent work: an
        already-green gate returns
        `{"passed": True, "already_green": True, "goal": goal,
        "report": "", "last_gate": {...}}` and runs NO agent work —
        "it was green all along" can never masquerade as "the agent
        made it green".

        The normal return carries `last_gate: {"kind", "ok", "output"}`
        — the mechanical verdict's own evidence, so a red outcome is a
        diagnosis, not a dead end.

            agent.attempt("add __repr__ to Parser",
                          gate_cmd="python -m pytest -q tests/test_parser.py")
        """
        self._validate_ov(ov)  # keys AND values refuse-early — see until()
        # -- gate sanity pre-check: vacuous-green detection -------------- #
        pre_ok, pre_gate = self._verdict(goal, gate_cmd, condition, **ov)
        if pre_ok:
            _LOG.info("attempt pre-check · gate(%s) already green — no work needed",
                      pre_gate["kind"])
            return {"passed": True, "already_green": True, "goal": goal,
                    "report": "", "last_gate": pre_gate}
        report = self.do(goal, **ov)
        ok, last_gate = self._verdict(goal, gate_cmd, condition, **ov)
        _LOG.info("attempt · gate(%s) → %s", last_gate["kind"],
                  "passed" if ok else "not passed")
        return {"passed": ok, "already_green": False, "goal": goal,
                "report": report, "last_gate": last_gate}

    def _resolve_round(self, goal, plan_text, gate_cmd, condition, ov):
        """One resolve() round: execute the next plan step, gate it.

        Returns (report, ok, last_gate) — budget and honesty rules stay
        with the caller.
        """
        report = self.do(_resolve_step_prompt(goal, plan_text), **ov)
        ok, last_gate = self._verdict(goal, gate_cmd, condition, **ov)
        return report, ok, last_gate

    def _resolve_loop(self, goal, plan_text, gate_cmd, condition, ov,
                      max_iter, progress, snap_tag, may_continue):
        """Closures + bounded rounds for resolve(); composes FAILED.

        Pure resolve()-specific orchestration: the round body, the
        cancelled-loop payload, the exhausted-budget result and the
        optional rollback all in the shared `_red_result` seam.
        """
        def _interrupt_state():
            return {"status": "FAILED", "goal": goal, "plan": plan_text,
                    "iterations": progress["iterations"],
                    "report": progress["report"],
                    "last_gate": progress["last_gate"]}

        def _round(i):
            progress["iterations"] = i
            report, ok, last_gate = self._resolve_round(
                goal, plan_text, gate_cmd, condition, ov)
            progress["report"], progress["last_gate"] = report, last_gate
            _LOG.info("resolve iteration %d/%d · gate(%s) → %s", i,
                      max_iter, last_gate["kind"],
                      "PASS" if ok else "not yet")
            if ok:
                return {"status": "PASS", "goal": goal,
                        "plan": plan_text, "iterations": i,
                        "report": report, "last_gate": last_gate}
            return None

        return self._red_result(
            self._bounded_rounds("resolve", max_iter, _round,
                                 _interrupt_state, may_continue),
            lambda executed: {"status": "FAILED", "goal": goal,
                             "plan": plan_text, "iterations": executed,
                             "report": progress["report"],
                             "last_gate": progress["last_gate"]},
            snap_tag,
            outcome=self._outcome_trace(
                ov, "resolve",
                _predicate_text(goal, gate_cmd, condition)))

    def resolve(
        self,
        goal: str,
        max_iter: int = 3,
        gate_cmd: str | list | None = None,
        condition: str | None = None,
        rollback_on_fail: bool = False,
        token_budget: int | None = None,
        **ov,
    ) -> dict:
        """The resolver distilled: plan once, then bounded honest attempts.

        The command the resolved-sprint scripts were hand-rolling every
        time. Protocol — all honesty rules of until()/attempt() intact:

        1. pre-flight: the gate runs BEFORE any work; an already-green
           goal returns status "ALREADY_GREEN" with zero model calls
        2. plan() once: think without touching, before any file changes
        3. bounded do()→verdict loop (max_iter times): the plan travels
           with every iteration, every verdict is mechanical, never a
           sympathy pass — the loop ends at the budget, not at the
           agent's word

        `max_iter=0` is a valid zero-round budget: a red gate returns
        status "FAILED" up front, without the plan() call — nothing is
        spent beyond the pre-verdict. max_iter must be a real int >= 0
        (bools are refused — `True` is not a 1-iteration budget).

        status is exactly one of "ALREADY_GREEN" | "PASS" | "FAILED".
        The result carries the plan, the iteration count, the last do()
        report and last_gate evidence ({"kind", "ok", "output"}, plus a
        "parts" breakdown when gate_cmd is a list — a red names the
        exact sub-check that failed). gates must assert contracts, not
        prose.

        `token_budget=N` additionally bounds the loop by SPEND (the
        `agent.costs` ledger — real tokens when reported, else the
        chars/4 quote() estimate), checked before each round; a FAILED
        stopped by the budget rather than max_iter carries
        `budget_exhausted: True`. Never a sympathy pass either way.

            agent.resolve("add coverage for parse()",
                          gate_cmd=["python -m pytest -q",
                                    "python -m pytest -q -k parse"])
        """
        self._validate_max_iter(max_iter)
        self._validate_token_budget(token_budget)
        self._validate_ov(ov)  # keys AND values refuse-early — see until()
        pre_ok, pre_gate = self._verdict(goal, gate_cmd, condition, **ov)
        if pre_ok:
            _LOG.info("resolve pre-check · gate(%s) already green — no work needed",
                      pre_gate["kind"])
            self._log_loop_outcome(self._outcome_trace(
                ov, "resolve",
                _predicate_text(goal, gate_cmd, condition)), True, 0)
            return {"status": "ALREADY_GREEN", "goal": goal, "plan": "",
                    "iterations": 0, "report": "", "last_gate": pre_gate}
        if max_iter == 0:
            # zero-round budget: FAILED up front — no plan() call, no
            # snapshot, nothing spent beyond the pre-verdict (#26)
            _LOG.info("resolve zero-round budget · FAILED before any plan() call")
            self._log_loop_outcome(self._outcome_trace(
                ov, "resolve",
                _predicate_text(goal, gate_cmd, condition)), False, 0)
            return {"status": "FAILED", "goal": goal, "plan": "",
                    "iterations": 0, "report": "", "last_gate": pre_gate}
        snap_tag: str | None = None
        if rollback_on_fail:
            snap_tag = self._pre_loop_snapshot("resolve")
        plan_text = self.plan(goal, **ov)
        progress = {"report": "", "last_gate": pre_gate,
                    "iterations": 0}
        may_continue = self._budget_guard(token_budget)
        return self._resolve_loop(goal, plan_text, gate_cmd, condition,
                                  ov, max_iter, progress,
                                  snap_tag, may_continue)

    async def _resolve_loop_async(self, goal, plan_text, gate_cmd, condition,
                                  ov, max_iter, progress, snap_tag,
                                  may_continue):
        """Closures + bounded rounds for resolve_async(); the loop twin.

        Mirrors `_resolve_loop()` round for round (the round body is
        `_resolve_round()` with the do() on the async transport — same
        frozen prompt, law 1 — and the verdict on `_verdict_async`);
        awaited by the shared `_bounded_rounds` skeleton. The FAILED
        result, `budget_exhausted` flag and the optional rollback are
        composed through the shared `_red_result` seam, exactly like
        the sync loop's.
        """
        def _interrupt_state():
            return {"status": "FAILED", "goal": goal, "plan": plan_text,
                    "iterations": progress["iterations"],
                    "report": progress["report"],
                    "last_gate": progress["last_gate"]}

        async def _round(i):
            progress["iterations"] = i
            report = await self.do_async(
                _resolve_step_prompt(goal, plan_text), **ov)
            ok, last_gate = await self._verdict_async(goal, gate_cmd,
                                                      condition, **ov)
            progress["report"], progress["last_gate"] = report, last_gate
            _LOG.info("resolve iteration %d/%d · gate(%s) → %s", i,
                      max_iter, last_gate["kind"],
                      "PASS" if ok else "not yet")
            if ok:
                return {"status": "PASS", "goal": goal,
                        "plan": plan_text, "iterations": i,
                        "report": report, "last_gate": last_gate}
            return None

        return self._red_result(
            await self._bounded_rounds("resolve", max_iter, _round,
                                        _interrupt_state, may_continue),
            lambda executed: {"status": "FAILED", "goal": goal,
                             "plan": plan_text, "iterations": executed,
                             "report": progress["report"],
                             "last_gate": progress["last_gate"]},
            snap_tag,
            outcome=self._outcome_trace(
                ov, "resolve",
                _predicate_text(goal, gate_cmd, condition)))

    async def resolve_async(
        self,
        goal: str,
        max_iter: int = 3,
        gate_cmd: str | list | None = None,
        condition: str | None = None,
        rollback_on_fail: bool = False,
        token_budget: int | None = None,
        **ov,
    ) -> dict:
        """Async twin of resolve(): plan once, bounded honest attempts.

        Same protocol and result dicts as resolve(), byte for byte:
        pre-flight verdict, one plan() (built from the same frozen
        `_plan_prompt` template, rode through `_run_async` — the shared
        `_prepare_run` seam keeps the argv identical, law 1), then at
        most `max_iter` do→verdict rounds whose model calls await
        `do_async` / `check_async`. The `gate_cmd` verdict keeps the
        BLOCKING subprocess seam exactly as the sync path runs it — no
        thread executor; `do_async`'s rails helpers stay the identical
        git calls, run off the loop via `asyncio.to_thread` (#46).

        status is exactly "ALREADY_GREEN" | "PASS" | "FAILED";
        max_iter=0 is a valid zero-round budget (FAILED up front, no
        plan call); `token_budget=N` charges `agent.costs` before every
        round and a budget stop carries `budget_exhausted: True` —
        never a sympathy pass (law 3).

        Interrupt honesty — the documented mapping: the sync loop
        raises `KeyboardInterrupt` with the partial-state payload;
        here `asyncio.CancelledError` is caught by the shared skeleton
        and re-raised as the SAME `KeyboardInterrupt` with the SAME
        note (plan, iterations and last verdict survive; nothing is
        claimed complete). The subprocess kill is the async transport's
        own cancellation contract.

            asyncio.run(agent.resolve_async("add coverage for parse()",
                                             gate_cmd=["python -m pytest -q",
                                                       "pytest -q -k parse"]))
        """
        self._validate_max_iter(max_iter)
        self._validate_token_budget(token_budget)
        self._validate_ov(ov)  # keys AND values refuse-early — see until()
        pre_ok, pre_gate = await self._verdict_async(
            goal, gate_cmd, condition, **ov)
        if pre_ok:
            _LOG.info("resolve pre-check · gate(%s) already green — no work needed",
                      pre_gate["kind"])
            self._log_loop_outcome(self._outcome_trace(
                ov, "resolve",
                _predicate_text(goal, gate_cmd, condition)), True, 0)
            return {"status": "ALREADY_GREEN", "goal": goal, "plan": "",
                    "iterations": 0, "report": "", "last_gate": pre_gate}
        if max_iter == 0:
            # zero-round budget: FAILED up front — no plan call, no
            # snapshot, nothing spent beyond the pre-verdict (#26)
            _LOG.info("resolve zero-round budget · FAILED before any plan() call")
            self._log_loop_outcome(self._outcome_trace(
                ov, "resolve",
                _predicate_text(goal, gate_cmd, condition)), False, 0)
            return {"status": "FAILED", "goal": goal, "plan": "",
                    "iterations": 0, "report": "", "last_gate": pre_gate}
        snap_tag: str | None = None
        if rollback_on_fail:
            snap_tag = self._pre_loop_snapshot("resolve")
        plan_text = await self._run_async(_plan_prompt(goal),
                                          label="plan", **ov)
        progress = {"report": "", "last_gate": pre_gate,
                    "iterations": 0}
        may_continue = self._budget_guard(token_budget)
        return await self._resolve_loop_async(
            goal, plan_text, gate_cmd, condition, ov, max_iter, progress,
            snap_tag, may_continue)

    def _fix_loop(self, problem, diagnosis, gate_cmd, condition, ov,
                  max_iter, progress, snap_tag, may_continue):
        """Closures + bounded rounds for fix(); composes FAILED.

        Same contract as until()/resolve(): rounds are bounded by
        max_iter and token_budget; interruption preserves the partial
        payload; a red budget may restore the tree; FAILED is honest.
        The FAILED result, `budget_exhausted` flag and the optional
        rollback compose through the shared `_red_result` seam.
        """
        clipped = _clip(diagnosis, DIAGNOSIS_CLIP)

        def _interrupt_state():
            return {"status": "FAILED", "problem": problem,
                    "diagnosis": diagnosis,
                    "iterations": progress["iterations"],
                    "last_gate": progress["last_gate"]}

        def _round(i):
            progress["iterations"] = i
            work = (
                "Repair this problem until the mechanical verdict passes.\n\n"
                f"Problem: {problem}\n\n"
                "Diagnosis from a read-only pass:\n"
                f"{clipped}\n\n"
                "Make the smallest correct fix, then rerun only the "
                "relevant checks before reporting."
            )
            self.do(work, **ov)
            ok, last_gate = self._verdict(problem, gate_cmd, condition, **ov)
            progress["last_gate"] = last_gate
            _LOG.info("fix iteration %d/%d · gate(%s) → %s", i, max_iter,
                      last_gate["kind"], "FIXED" if ok else "not yet")
            if ok:
                return {"status": "FIXED", "problem": problem,
                        "diagnosis": diagnosis, "iterations": i,
                        "last_gate": last_gate}
            return None

        return self._red_result(
            self._bounded_rounds("fix", max_iter, _round,
                                 _interrupt_state, may_continue),
            lambda executed: {"status": "FAILED", "problem": problem,
                              "diagnosis": diagnosis, "iterations": executed,
                              "last_gate": progress["last_gate"]},
            snap_tag,
            outcome=self._outcome_trace(
                ov, "fix",
                _predicate_text(problem, gate_cmd, condition)))

    def fix(self, problem: str, gate_cmd: "str | list | None" = None,
            condition: str | None = None, max_iter: int = 3,
            rollback_on_fail: bool = False,
            token_budget: "int | None" = None,
            **ov) -> dict:
        """Diagnose once, then bounded repair rounds — evidence-carrying.

        The tier's bounded repair: (1) mechanical pre-verdict (gate_cmd /
        condition / check fallback — green means ALREADY_GREEN, zero
        work: never invent work); (2) ONE read-only `diagnose()` pass;
        (3) at most `max_iter` `do()` repair rounds, each ending in a
        mechanical verdict — no sympathy pass when the budget ends.
        max_iter must be a real int >= 1 (bools refused — `True` is not
        a 1-round budget; 0 refused: zero repair rounds have nothing to
        gate).

        status is exactly "ALREADY_GREEN" | "FIXED" | "FAILED"; the
        result carries the diagnosis and last_gate evidence.
        `token_budget=N` bounds the rounds by SPEND too (the
        `agent.costs` ledger, checked before every round, exactly like
        until()/resolve() — see there); a FAILED the budget stopped
        carries `budget_exhausted: True`. `rollback_on_fail=True`
        snapshots before round 1 and restores the tree when the budget
        ends red (`rolled_back: True` + `rollback: {"tag", "restored"}`),
        best-effort and honest like until(); cancellation raises
        KeyboardInterrupt with the partial payload — diagnosis and the
        last verdict survive instead of evaporating.

            agent.fix("tests/test_parser.py::test_tokens fails",
                      gate_cmd="python -m pytest -q -k tokens")
        """
        self._validate_max_iter(max_iter, minimum=1)
        self._validate_token_budget(token_budget)
        self._validate_ov(ov)  # keys AND values refuse-early — see until()
        pre_ok, pre_gate = self._verdict(problem, gate_cmd, condition, **ov)
        if pre_ok:
            _LOG.info("fix pre-check · already green — no work needed")
            self._log_loop_outcome(self._outcome_trace(
                ov, "fix",
                _predicate_text(problem, gate_cmd, condition)), True, 0)
            return {"status": "ALREADY_GREEN", "problem": problem,
                    "diagnosis": "", "iterations": 0, "last_gate": pre_gate}
        diagnosis = self.diagnose(problem, **ov)
        progress = {"iterations": 0, "last_gate": pre_gate}
        snap_tag = self._pre_loop_snapshot("fix") if rollback_on_fail else None
        may_continue = self._budget_guard(token_budget)
        return self._fix_loop(problem, diagnosis, gate_cmd, condition, ov,
                              max_iter, progress, snap_tag,
                              may_continue)
