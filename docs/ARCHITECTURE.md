# ranger — architecture

High-level overview of the codebase. For the design *philosophy* see
[PARADIGM.md](PARADIGM.md); for per-method details see [API.md](API.md);
for the full as-is audit with diagrams (component, call-sequence, loop
flowchart, snapshot lifecycle) see
[system-analysis.md](system-analysis.md).

**What ranger is:** an agent-as-a-library. One class (`Ranger`) drives
headless coding-agent harnesses (opencode, codex, claude, pi, openhands — and
any harness you register) from plain Python. You write code, not chat.

## The layers

```
┌────────────────────────────────────────────────────────────┐
│  your python code  (loops, if/else, pipelines)             │  ← control plane
├────────────────────────────────────────────────────────────┤
│  ranger.Ranger            ranger/ (core + mixins)          │
│  ┌──────────────┐ ┌───────────┐ ┌───────────────────────┐   │
│  │ commands      │ │ memory   │ │ interactions          │   │
│  │ ask/do/write/ │ │ recall+ │ │ review/challenge/      │   │
│  │ search/check/ │ │ record, │ │ second_opinion/       │   │
│  │ gate/until    │ │ purity  │ │ refine_with, debate   │   │
│  └──────┬───────┘ └────┬──────┘ └──────────┬────────────┘   │
│         └───────┬──────┴───────────────────┘                │
│           _run(): frozen prompts, recall budgets, grants,   │
│           verdict grammars, stats, live UI — ONE seam        │
│                 ┌───────────────────────┐                   │
│                 │ backend adapters      │ register_backend │  ← data plane
│                 │ _OpenCodeBackend       │ _CodexBackend    │
│                 └───────────┬───────────┘                   │
├─────────────────────────────┼──────────────────────────────┤
│  `opencode run` / `codex exec` subprocess, one per call     │
└────────────────────────────────────────────────────────────┘
```

## File map

Ranger is composed from six single-purpose mixins plus a slim core —
`scripts/split_module.py` is the reproducible record of that split.

| File | Role |
|---|---|
| `ranger/__init__.py` | Slim package core: the `Ranger` class (composed FROM the six mixins below), constructor + model precedence, the package-level mock seams (`ranger.subprocess`, `ranger.os`, `ranger._Spinner`, `ranger._warn_default_model`), and the public re-exports (`debate`, `register_backend`, the exceptions) |
| `ranger/_util.py` | Shared constants, exceptions and small helpers: the spinner, path-match predicates, process-tree kill, message clipping, the env-contract constants (session-identity strip, leanEnv allowlist), the frozen infra-failure marker tuples + the `is_infra_failure()` predicate (issues #60/#72) |
| `ranger/_contracts.py` | Frozen prompt/parse contracts (law 2): prompt templates, verdict grammars, mechanical parsers |
| `ranger/_backends.py` | Backend adapters — opencode, codex, pi, openhands, claude — one `build_cmd`/`parse_output` contract per CLI, plus `register_backend()` |
| `ranger/_debate.py` | The module-level composition: the two-agent `debate()` |
| `ranger/_safety.py` | `SafetyMixin`: allow/deny path predicates and pre/post guards around mutating commands (law 4) |
| `ranger/_snapshots.py` | `SnapshotMixin`: git snapshot/rollback/commit rails — hidden-ref snapshots via a temporary index, ref pruning, no destructive verbs |
| `ranger/_loops.py` | `LoopsMixin`: gate evidence and verdicts, `until`/`attempt`/`resolve`/`fix` (plus their `until_async`/`resolve_async` twins over the same bounded skeleton) — bounded, mechanical, never a sympathy pass |
| `ranger/_multi.py` | `MultiMixin`: `verify_claims`, `review`, `challenge`, `second_opinion`, `refine_with` — frozen reply contracts, adversarial by construction |
| `ranger/_commands.py` | `CommandsMixin`: the dialogue/fact commands, async twins, `par_map` — thin frozen prompts over the transport engine |
| `ranger/_engine.py` | `EngineMixin`: the transport engine — run-option resolution, prompt composition, the child-env contract (`_child_env`: issue-#60 session-identity strip, issue-#61 lean curated mode), per-child prlimit caps (issue-#62 `child_limits`), sync+async spawn/kill/complete pipelines with infra-failure classification (capacity/transport crash signatures, issue #72's `is_infra_failure` seam) + the shared escalating retry backoff, the costs ledger |
| `ranger/_capacity.py` | Pre-spawn cgroup v2 capacity sensing (issue #63 `capacity_check`): parse `/proc/self/cgroup`, resolve the v2 mount from `/proc/mounts` (hybrid hosts mount v2 at `.../unified`), read `memory.current`/`memory.max` and `pids.current`/`pids.max` at the own node via one file-read seam, and raise the honest pre-spawn `RangerCapacityError` with the MEASURED numbers — v1 hosts, hidden files and "no limit" are documented no-ops |
| `ranger/_board.py` | Opt-in shared board (issue #68): a plain, visible `Board` whose rows post at the run-completion seam (one `{name, ts, label, text}` per COMPLETED ask/do/edit/write — errored/interrupted runs and pure labels never post) and read back into composed prompts of ATTACHED agents only, latest-first within `board_budget` chars, framed with the debate's NOT-verified header; `_PURE_LABELS` never read it, and no board means byte-identical compositions |
| `ranger/_runlog.py` | Opt-in `run_log` audit trail (issue #18): one honest JSONL record per completed run (sync and async twins) and gate evaluation — UTC timestamp, label, backend+model, a prompt DIGEST only (chars + SHA-256 prefix, never the text), `last_gate` when present, error class on failures, per-run `costs_delta`; append-only with fsync, never read back except by the issue-#74 replay guard (its own evidence records). ALSO the record seam (`run_record`/`log_run_ok`/`log_run_error`) plus the #74 digest helpers (`target_digest`, effectful records' envelope/before/after fields) — record machinery lives with its writer. Issue #75: every record chains onto its predecessor via the `prev` field (SHA-256 of the previous row's on-disk line, frozen genesis sentinel first), and `verify_chain` (exported as `ranger.verify_chain`) is the CALLER's tamper-evidence check — reporting the first broken link, never raising, and never called inside the library (law 4). Issue #76: every FINISHED bounded loop (until/resolve/fix, both transports) appends ONE loop-outcome record (`loop_outcome_record`) carrying the caller's declared predicate text + `digest_prefix` digest beside the final verdict — the definition-of-done trail a goalpost-drift audit needs |
| `ranger/_effect.py` | Issue #74's idempotent-effectful replay machinery (the `_board.py` module pattern): the effect identity the write/edit spec seams register (frozen-prompt + target envelope, honest `None` baseline), the arming gate (policy `idempotent_effectful` + run_log + a non-dry effect payload), the already-applied signal (`_EffectAlreadyApplied`) and its `[ranger already-applied]` report, the per-call bool validator, and the mechanical replay verdict — work landed → honest no-op, target changed mid-retry → loud double-apply refusal, no evidence → today's behavior. The STORE is the run_log: no sidecar file, without a run_log the guard is honestly inert; `do()` has no single target and is documented-unprotected |
| `ranger/_steps.py` | Issue #92's caller-side step protocol (the `_board.py` module pattern): an immutable frozen-`dataclass` `Step` (name, instruction, zero-arg mechanical `gate`, `max_iter` budget) + `Harness(*steps)` — the validated ordered definition with a JSON-safe `plan()` (ordered steps + `max_goal_calls` = the honest price ceiling) and the run contract: gate FIRST (a green pre-gate passes at ZERO agent calls), red-gate rc/output riding the next goal prompt as UNTRUSTED evidence, one memory-free/`session=None`/`retries=0` goal call per attempt with a gate re-check after each, `max_iter=0` a gate-only check, the first exhausted step marking every downstream step `skipped`, exceptions propagating — the existing `until()` API untouched underneath |
| `tests/test_ranger.py` | Contract tests: argv shapes, prompt contracts, error paths, backend flag maps |
| `tests/test_logic.py` | Correctness layer: truth tables — verdict grammar, model precedence, recall budget arithmetic, interaction flow outcomes |
| `tests/test_docs.py` | Doc-drift gates — CI fails if code grows without docs or examples |
| `tests/test_ontology_doc.py` | ONTOLOGY.md registry gates — every "where it lives" symbol resolves and every pin exists (issue #88) |
| `docs/API.md` | Full reference: every setting, method, error, backend, and the timeout/cancellation contract |
| `docs/PARADIGM.md` | The backbone: agent-is-a-function, seven design laws |
| `docs/commands.md` | Command catalog by maturity tier (shipped / next / needs-bigger-machinery) |
| `docs/growth-log.md` | The growth-loop audit trail |
| `examples/` | Seven runnable folders — `getting-started`, `code-work`, `monitoring`, `agent-reasoning`, `multiagent`, `backends`, `dummy` — quickstart → loops → controls → multi-agent, each main-guarded |

## The three architectural decisions everything follows

1. **Python owns the loop.** Plan → act → check maps to expression →
   statement → condition; no DSL, no hidden runtime. Every verdict is
   grammar (`YES/NO`, `VERDICT: APPROVE`, `RULING: SUSTAINED`),
   mechanically parsed, raise-on-ambiguity — never trusted prose.
2. **One seam.** Every command converges on `_run()` → a backend
   adapter → one subprocess. That is why codex was added as a ~90-line
   translator with zero control-flow change, and why
   `ranger.register_backend()` makes any harness one small class:
   implement `build_cmd()` (options → CLI argv) and `parse_output()`
   (stream → answer + optional telemetry).
3. **State is explicit and pure where it matters.** `agent.context` is
    a visible message list; dialogue commands recall bounded recent
     history, while fact commands (`check`, `critique`, `diagnose`, `lint`,
    `read`, `search`, `summarize`, `test`, `review`) and judges run history-
    and session-free — a verdict must
   not be a function of chat. One agent's words reach another only as
   explicitly-labeled *claims to verify*.

## Repository map

Full layout of the repository at `0.12.0` (annotated; the `ranger/*.py`
module roles live in the file map above, the interactive diagrams in
[system-analysis.md](system-analysis.md)):

```
ranger/
├── .github/workflows/          CI (pytest + pcina gates) and tag-driven PyPI publish
├── docs/
│   ├── PARADIGM.md             the backbone: agent-is-a-function, the seven design laws
│   ├── ARCHITECTURE.md         this file — layer tour, file map, quality posture
│   ├── system-analysis.md      as-is audit: component/sequence/flow diagrams, data
│   │                           schemas, module matrix, debt resolution record
│   ├── API.md                  complete per-setting/per-method reference (gated)
│   ├── commands.md             command catalog by maturity tier (gated)
│   ├── ENHANCEMENT-LOOP.md     the self-driving growth loop's ground rules
│   ├── growth-log.md           append-only audit trail of every cycle
│   ├── live-verification.md    how features are verified against real harnesses
│   ├── PUBLISHING.md           the release checklist (maintainers)
│   └── cheatsheet.png          generated by scripts/cheatsheet.py (never hand-drawn)
├── examples/                   seven runnable folders — quickstart → loops →
│   ├── getting-started/        model discovery, first call
│   ├── code-work/              agentic loop, release notes, test repair, reviews
│   ├── monitoring/             cost control, project health, controls
│   ├── agent-reasoning/        micro-task, research+plan, claim verification
│   ├── multiagent/             two-agent interaction patterns
│   ├── backends/               harness adapters, parallel search
│   └── README.md               the organized index (every file is main-guarded)
├── ranger/                     the package — 14 _-modules plus the
│                               __init__.py facade (15 files):
│   ├── __init__.py             slim core: class assembly, ctor, mock seams, exports
│   ├── _contracts.py           frozen prompts + verdict grammars (law 2)
│   ├── _backends.py            5 CLI adapters + register_backend() (labeled seam)
│   ├── _engine.py              transport engine: validate → compose → spawn → complete
│   │                            (issue #60: session-var strip, capacity backoff;
│   │                             issue #61: lean_env curated child env;
│   │                             issue #62: child_limits per-child prlimit caps)
│   ├── _capacity.py            issue #63: pre-spawn cgroup v2 sensing → RangerCapacityError
│   ├── _board.py               issue #68: opt-in shared board — cross-agent read-back
│   ├── _runlog.py              issue #18 run_log audit trail (issue #75: prev
│   │                            hash chain + caller-side verify_chain)
│   ├── _effect.py              issue #74: idempotent_effectful replay guard — mechanical retry verdicts
│   ├── _steps.py               issue #92: immutable Step + Harness — bounded verification steps
│   ├── _commands.py            23 command wrappers, async twins, par_map, with_config
│   ├── _loops.py               until/attempt/resolve/fix (+ _async twins) on one bounded skeleton
│   ├── _multi.py               review/challenge/second_opinion/refine_with/verify_claims
│   ├── _debate.py              module-level two-agent debate()
│   ├── _safety.py              allow/deny/dry_run rails + delta post-check
│   ├── _snapshots.py           git snapshot/rollback/commit rails (no destructive verbs)
│   ├── _util.py                constants, exceptions, porcelain -z parser, kill-tree
│   └── py.typed                PEP 561 marker
├── scripts/                    cheatsheet generator, module-split record,
│                               import report, refactor-issue catalog (historical)
├── tests/                      43 test modules, 1218 offline tests under
│                               the one-minute suite budget
├── pyproject.toml / MANIFEST.in / LICENSE / rangers/SKILL.md / README.md
├── pcina.toml                  review-gated quality budgets (measured maxima)
└── AGENTS_NOTE.txt             "reviewed by rangers" provenance note
```

## Quality posture

- 1218 tests <!-- tests:1218 -->, well under the enforced 60-second suite
  budget, including introspection-based docs gates (an undocumented method
  reddens CI; a `<!-- tests:N -->` marker keeps the counted claim honest).
- CI exercises real shell commands and scripted agents without provider credentials.
  Live backend behavior requires separate verification.

## Programmable preview

The distribution also includes [`rangers`](PROGRAMMABLE.md), a separate
command-based API. Its `agent.py`, `adapters.py` and `process.py` implement
worker execution. `harness.py` handles incremental execution and replay,
`experiment.py` defines agents, goals, budgets and telemetry, and
`evaluation.py` compares workflows and validates the selected pair on held-out tasks. This
preview has its own configuration and registry. The original `ranger` API
retains callable gates, async methods, safety rails and run logging.
Those settings do not carry over to the preview.

One-liner for a stranger: *ranger turns the headless opencode/codex
CLIs into a Python library — the agent is a function call, and the
loop is yours.*
