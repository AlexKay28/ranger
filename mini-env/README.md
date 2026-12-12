# Ranger mini environment

From the checkout, run `python3 mini-env/run.py`. The default is Codex with
`gpt-6.1-terra`; a working Codex CLI, credentials, model access, and network
are required for a live call. This repository's offline tests do not need them.
Use `--backend opencode --model MODEL` for another installed backend; model
names and backend capabilities depend on the local installation.

Select tasks with `--task gate --task budget`; set `--attempts 2` for one
feedback-based retry and `--timeout 60` for a per-call time limit. The maximum
number of model calls is selected task count times attempts; rangers' own
retries are disabled. `--output-dir PATH` chooses the parent for unique run
directories (default: system temporary directory). The process exits 0 only if
all tasks pass, 1 for task or agent failures, and 2 for configuration errors.

Each run saves `skill.md`, `tasks.json` (the selected prompts and expected
answers), and `results.json` (responses, checks, errors, and timings); each
task has its own workspace. Python task source is also saved per attempt. Runs created before `tasks.json` was added
do not have a task snapshot.

After a run:

1. Open `results.json` and read each response and explanation alongside its
   prompt and expected fields in `tasks.json`. An empty `checks` list means
   only that the mechanical checks passed; verify the explanation yourself.
2. Separate model mistakes, agent-call errors, and misleading or incomplete
   checks. The original tasks test factual answers; triage requires a runnable
   program that applies the API. A pass is limited to the fixtures below.
3. If a repeatable mistake supports a guidance change, edit `SKILL.md` and
   rerun the same tasks with the same model and settings. Compare the saved
   skill, tasks, responses, and checks across runs; keep earlier results. A
   single run is not enough to establish that a change improved reliability.
4. If evidence points to a rangers bug, reproduce it independently and add a
   regression test before fixing it. Change expected answers only to correct
   the benchmark, not to make a run pass.

Checks validate exact factual fields and a nonempty explanation, not the
correctness or quality of that explanation. This is a small teaching benchmark,
not a comprehensive or adversarial evaluation. `auto=False` requests the
backend's read-only mode; workspace separation and prompt instructions are not
an OS security boundary. Backend behavior varies, and the harness does not
block network access. Run only trusted backends in an appropriately isolated
environment. Result files can contain model output and errors; choose a private
output directory and review them before sharing. Automatic analysis can suggest library issues, but does not verify or fix them.



## Opt-in post-run analysis

Add `--analyze` to run one extra rangers call after the tasks. It receives the
saved skill, tasks, responses and checks, and records its analysis and proposal
in a new `analysis-*` directory inside the run. To analyze saved evidence
instead, run `python3 mini-env/run.py --analyze-run PATH_TO_RUN` (the run must
contain `skill.md`, `tasks.json`, and `results.json`). Use the same backend,
model and timeout options as for a normal run.

Analysis alone does not edit the skill. Add `--apply-skill` to permit a complete
replacement of `mini-env/SKILL.md` when the proposal cites at least one actual
failed attempt without an agent-call error. The current skill must still match
the run's snapshot; otherwise the proposal is saved without applying it. Every
analysis preserves its prompt, response, decision and proposed skill; existing
results and snapshots are retained. An analysis error is recorded and exits 1.
The normal task exit status still reflects task checks.

Evidence references are checked mechanically, but the model's interpretation
and proposed text are not proven correct or safe by that check. Review them.
An applied edit is a candidate, not a demonstrated improvement: rerun the same
benchmark and compare results, ideally over multiple runs. Library changes are
recommendations for separate reproduction and review, never automatic edits.
Analysis uses `auto=False`, which is backend read-only mode, not an OS sandbox.

## Triage program evaluation

The response must be a JSON object with a Python source string `program` and a
nonempty `explanation`. Each attempt is saved, then executed in a fresh temporary
working directory with three ticket fixtures. A separate Python process loads
rangers from the checkout and registers the deterministic `fixture` backend.
The backend matches ticket text and returns `urgent`, `low`, and `normal` for the
respective fixtures using local Python subprocesses.

After the worker exits successfully, the runner opens `decisions.json` and the
worker's call record as bounded JSON files. A pass requires the exact decisions
in input order, one successful `Ranger.ask` per ticket in that order with the
ticket text, fixture backend and temporary cwd, and a last `Ranger.gate` call
that succeeded in the same cwd with a command mentioning `decisions.json`. A
candidate can exit explicitly with status 0 once it has completed this work.
Missing or invalid artifacts, exceptions, nonzero exits, and a 15-second
execution timeout are failed checks. Feedback can be used on another bounded
attempt.

The parent validates the resulting decisions directly. The gate observation
covers the command text, cwd and success status. These checks cover the fixture
inputs and the successful gate path.

The worker receives a constructed command search path and a temporary home and
temp directory in a minimal environment. The temporary directory and subprocess
provide workspace separation. The candidate still has the invoking user's
filesystem and network permissions, shares the worker's interpreter and can
tamper with the instrumentation and evidence. Timeout cleanup is best effort.
Execute only trusted generated code in a suitably isolated environment.
