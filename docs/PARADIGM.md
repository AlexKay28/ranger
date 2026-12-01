# The ranger paradigm: agent-as-a-function

Every design decision in ranger follows from one sentence:

> **The agent is a function call. Python owns the loop; the harness is just
> the data plane.**

This page is the backbone of the repository. It is the review criterion for
new features: if a proposal moves control flow into the model or hides
state in a transcript, it is rejected — by design, not by debate.

## The touchpoint

The agentic loop that the agent community describes in prose —
**plan → act → check → repeat** — is *literally* ordinary Python here:

| Agentic vocabulary | Python construct | ranger |
|---|---|---|
| plan | expression | `step = agent.ask("what's the next step?")` |
| act  | statement   | `agent.do(step)` |
| check | condition  | `ok = agent.gate("python -m pytest -q")` |
| loop | `while` / bounded `for` | `until()` — iterations stay visible |

A developer who knows Python but not agents reads the four lines above and
already understands the whole model. An agent power user recognizes their
own loop. That overlap is the point: **agentic control flow = ordinary
Python control flow**. No DSL, no graph JSON, no hidden runtime.

## The seven laws

1. **One call = one process = one contract.**
   Every command is a single isolated invocation of a headless harness CLI
   with a frozen prompt template. Changing a template is a breaking change;
   the test suite pins them.

2. **Returns are typed and mechanically verified — never trusted prose.**
   `write()` returns a path that has been checked to be a regular file.
   `gate()` returns the shell exit code boiled down to a bool.
   `check()` accepts only an unambiguous YES/NO verdict — contradictory
   verdicts and confessions of inability raise instead of guessing.
   Where a machine can decide, no model opinion is recorded.

3. **Python owns all control flow.**
   No model-owned retries, no hidden iteration counts. `until()` reports
   `iterations` honestly; an agent claiming "almost done" cannot buy a
   fifth round — only the gate can.

4. **State is explicit and lives Python-side.**
   `agent.context` is a visible list of messages. The harness keeps no
   ambient identity: sessions are opt-in continuation, not hidden state.
   Corollary — **context memory colors your dialogues, never your facts**:
   recall applies only to dialogue commands (`ask`, `do`, `write`,
      `context_*`); `check`, `critique`, `diagnose`, `lint`, `read`, `search`, `summarize`, `test` and `trace` always run
   history-independent, because a verdict must not be a function of chat.
   The same corollary governs multi-agent interactions: reviewers,
   challengers and judges run memory- and session-free, and one agent's
   words reach another only as explicitly-labeled *claims to verify*.

5. **Failure is an exception, not a message.**
   `RangerError` is raised for the surrounding program to handle — missing
   CLI, timeout, unparseable verdict, unwritten file. Errors never travel
   as prose inside answers. (Later capabilities instantiate this without
   softening it: `RangerCapacityError` refuses a doomed spawn with the
   measured numbers, and `ranger.is_infra_failure()` keeps the infra-vs-substantive
   branch machine-checkable — classification is Python-side, never the
   model's opinion.)

6. **Composability over orchestration.**
   Plain methods compose into any pipeline the caller can write. ranger
   ships no runtime, no scheduler, no framework — it is a rail your code
   runs on. Multi-agent interactions (review, challenge, debate,
   second_opinion, refine_with) are **compositions, never a runtime**:
   ready-made choreography over the same typed calls, with grammar
   verdicts, honest budgets and history-free judges. The shared
   `ranger.Board` is the same shape: a plain, visible object the caller
   creates and attaches agents to — peer reports read back as
   explicitly-labeled claims, never ambient truth. The day a pattern
   needs code instead of a library method, it is the caller's while-loop
   — nothing is hidden inside.

7. **The harness is a replaceable data plane.**
   Everything harness-specific (CLI flags, output schemas, sandbox
   semantics) lives in one adapter class per backend. Adding a backend is
   translation, never surgery — control flow, contracts and loops are
   untouched. See `register_backend()` and the Backends section of
   [API.md](API.md).

## Is this functional programming?

In spirit, yes; in the textbook sense, no — and the mix is deliberate.

- **Functional discipline where it matters:** frozen prompt templates
  (changing one is a breaking change, pinned by tests), pure-Python
  path predicates for the safety rails, pure option validation
  (`_validate_ov` — refuses before any world is touched), verdicts
  parsed from grammars instead of trusted prose, and purity of facts:
  `check`/`critique`/`diagnose`/`read`/`search`/`summarize`/`test`/
  `trace` are deterministic functions of their arguments, not of chat.
- **Imperative OO where it is honest:** `Ranger` is one class composed
  from mixins, and its state (`agent.context`, the `costs` ledger,
  `snapshot_log`) is mutable — but explicit, visible, and Python-side
  (law 4). A library that drives subprocesses and audits git trees
  cannot be a pure function; what it *can* do is keep every side
  effect explicit and every boundary typed, which is the part of the
  functional paradigm worth keeping.

A developer coming from FP should read ranger as: **functions for the
contract, an object for the session**. The method surface behaves like
a pure function of `(prompt, options)` returning a typed value or
raising; the instance is just the visible home of the history and the
ledger.

## What this rules out (and why)

- **The chat paradigm.** State in a transcript, implied control flow,
  transcripts nested in transcripts. Agent users start here and hit a wall
  the moment logic gets real; ranger records raw prompts precisely so
  transcripts cannot nest.
- **The graph/DAG paradigm.** Excellent for large pipelines, but it moves
  control flow out of Python into a second language most users cannot read
  at a glance — wrong trade for a library.
- **ReAct-in-one-call.** The loop exists but is invisible to the
  surrounding program. Violates law 3.

A live demonstration of law 4's corollary: during codex bring-up, a
`check("file exists")` answered NO about a file that provably existed —
because a `## Previous interaction` recall block made the model reason
about the conversation instead of the filesystem. The fix was not a
stronger prompt; it was enforcing purity of query and verification calls.
Paradigm violations are fixed with structure, not politeness.
