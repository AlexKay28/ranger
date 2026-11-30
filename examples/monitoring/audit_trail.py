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
"""

import json
import sys
from pathlib import Path

import ranger

# the caller owns the log: ranger appends, never reads it back
LOG = Path("audit") / "session.jsonl"


def main() -> None:
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    # ranger never creates the parent directory — a missing one is an
    # honest RangerError at the first append, so create it up front
    LOG.parent.mkdir(exist_ok=True)
    # one policy for the whole session; a per-call spelling is
    # agent.do(goal, run_log=...) — same option, single run
    agent = ranger.Ranger(cwd=target, timeout=180) \
        .with_config(run_log=str(LOG))

    # a bounded, gated loop: every ask/do round AND every gate
    # evaluation will append one record
    result = agent.until("make README.md name every top-level module",
                         gate_cmd="grep -q 'ranger' README.md",
                         max_iter=3)
    print("achieved:", result["achieved"], "· iterations:",
          result["iterations"])

    # YOUR tools read the trail (ranger never does) — one JSON object
    # per line: ts, label, backend+model, prompt_chars + prompt_sha
    # digest, status ("ok"/"error" + the exception class), costs_delta
    # per run, and last_gate when a gate verdict was in flight
    lines = LOG.read_text().splitlines()
    for line in lines:
        record = json.loads(line)
        cost = record["costs_delta"]["chars_in"]
        print(f"{record['ts']}  {record['label']:<9} {record['status']}"
              f"  prompt {record['prompt_chars']} chars"
              f" sha:{record['prompt_sha']}  chars_in {cost}")
    fails = sum(1 for r in map(json.loads, lines) if r["status"] != "ok")
    print(f"{len(lines)} runs, {fails} refused/errored — honest either way")


if __name__ == "__main__":
    main()
