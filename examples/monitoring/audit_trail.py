"""Run audit trail: run_log — one honest JSONL record per completed run.

    python audit_trail.py /path/to/project

Problem: after a multi-day loop session `agent.costs` is cumulative and
`agent.last` is one deep — there is no durable evidence of WHAT ran.
`run_log=<path>` (per call, or a `with_config` policy like here) grows
an append-only JSONL file instead, one record per COMPLETED run
(sync and async twins — so every loop round records itself) and per
completed gate() evaluation. The record carries a prompt DIGEST only
(char count + SHA-256 prefix), never the text — the log must not leak
prompt contents. OFF by default: no run_log, no files, no change.

Since issue #75 the file is also a tamper-evident HASH CHAIN: every
row's `prev` field is the SHA-256 digest of its predecessor's on-disk
line, so a deleted or edited MIDDLE row breaks a link
`ranger.verify_chain` pinpoints. The chain is CALLER tooling — ranger
never reads the log back — so this example verifies its own just-written
log at exit, the way your audit cron would.
"""

import json
import sys
from pathlib import Path

import ranger

# the caller owns the log: ranger appends, never reads it back
LOG = Path("audit") / "session.jsonl"

# the demo's shape: a bounded gated loop plus one agent call
LOOP_MAX_ITER = 3
AGENT_TIMEOUT_S = 180


def chain_report(log) -> str:
    """Verify the log's hash chain and render one honest line.

    `ranger.verify_chain` never raises on tamper — it reports the
    truth-table shape `{"ok", "rows", "broken_at"}`: a missing or empty
    file is `ok` (absence of evidence is not tampering — a DELETED
    log is beyond any in-file chain's sight), an EDITED or DELETED
    middle row fails at its exact index, and only the LAST row can be
    tampered with undetectably (the chain proves each row against its
    successor; that documented boundary lives in its docstring)."""
    verdict = ranger.verify_chain(log)
    if verdict["ok"]:
        return f"chain ok: {verdict['rows']} rows link, tamper-evident"
    return (f"chain BROKEN at row {verdict['broken_at']} of "
            f"{verdict['rows']} — do not trust this log past that row")


def print_trail(log: Path) -> int:
    """Print one honest line per record kind; return the failure count.

    Agent and gate rows carry ts, label, backend+model, prompt_chars +
    prompt_sha digest, status and costs_delta. The loop's own outcome
    row is shaped differently ON PURPOSE: the declared bar + verdict
    side by side, deliberately no costs (the loop spans runs that
    already recorded their own)."""
    lines = log.read_text().splitlines()
    for line in lines:
        record = json.loads(line)
        stamp, label, status = (record["ts"], record["label"],
                                record["status"])
        if label == "loop":
            verdict_line = (f"ok={record['ok']} in "
                            f"{record['iterations']} round(s)")
            bar = record["predicate"]
            print(f"{stamp}  {label:<9} {status}  {verdict_line}  bar: {bar}")
            continue
        cost = record["costs_delta"]["chars_in"]
        chars = record["prompt_chars"]
        sha = record["prompt_sha"]
        print(f"{stamp}  {label:<9} {status}"
              f"  prompt {chars} chars sha:{sha}  chars_in {cost}")
    fails = sum(1 for r in map(json.loads, lines) if r["status"] != "ok")
    print(f"{len(lines)} runs, {fails} refused/errored — honest either way")
    return fails


def main() -> None:
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    # ranger never creates the parent directory — a missing one is an
    # honest RangerError at the first append, so create it up front
    LOG.parent.mkdir(exist_ok=True)
    # one policy for the whole session; a per-call spelling is
    # agent.do(goal, run_log=...) — same option, single run
    agent = ranger.Ranger(cwd=target, timeout=AGENT_TIMEOUT_S) \
        .with_config(run_log=str(LOG))

    # a bounded, gated loop: every ask/do round AND every gate
    # evaluation will append one record
    result = agent.until("make README.md name every top-level module",
                         gate_cmd="grep -q 'ranger' README.md",
                         max_iter=LOOP_MAX_ITER)
    print("achieved:", result["achieved"], "· iterations:",
          result["iterations"])

    # YOUR tools read the trail (ranger never does)
    print_trail(LOG)

    # exit-time tamper evidence over the log we JUST wrote: the chain
    # verifier a nightly audit would run, here in one line
    print(chain_report(LOG))


if __name__ == "__main__":
    main()
