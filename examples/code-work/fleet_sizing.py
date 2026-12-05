"""Size a cgroup-limited fleet BEFORE launching it (issue #63 companion).

    python fleet_sizing.py [MEMCG_LIMIT_MB] [RUNNER_RSS_MB]

The sizing rule: safe concurrency ≈ memcg limit ÷ per-runner RSS.
On the issue-#60 field fleet this was the difference between ~4 and
19+ runners — 19 launched into a memcg that could hold ~4, and every
child had to die for the caller to learn the ceiling.

Both arguments may be omitted: without MEMCG_LIMIT_MB the script reads
the memcg limit of its OWN cgroup v2 (`memory.max` via /proc/self/cgroup
+ the /sys/fs/cgroup mount; an honest refusal — not a guess — when the
cgroup has no limit, is v1, or is hidden). RUNNER_RSS_MB cannot be
measured generically and must be passed: run ONE runner (with your real
lean config — see the fleet recipe in docs/API.md), watch its peak
(`memory.peak` on the cgroup, or VmHWM in /proc/<pid>/status), and
quote that number. ranger's `capacity_check` policy then refuses a
launch into a box this script says is already full.
"""

import sys
from pathlib import Path


def _read_cgroup_file(path) -> "str | None":
    """One cgroup file's stripped text, or None when unreadable."""
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def _self_memcg_limit_bytes() -> "int | None":
    """The own cgroup v2 memory.max in bytes, or None when unknowable.

    Honest lookup, no fallback guesses: /proc/self/cgroup must carry
    the one `0::<path>` v2 entry, the v2 MOUNT is resolved from
    /proc/mounts (hybrid hosts mount v2 at .../unified), and
    memory.max must hold a number ("max" means NO limit — there is
    nothing to size against).
    """
    text = _read_cgroup_file("/proc/self/cgroup")
    if text is None:
        return None

    root = "/sys/fs/cgroup"             # the standard v2 mount ...
    mounts = _read_cgroup_file("/proc/mounts")
    if mounts is not None:
        for line in mounts.splitlines():
            fields = line.split()
            if len(fields) > 2 and fields[2] == "cgroup2":
                root = fields[1]         # ... unless a hybrid host moved it
    for line in text.splitlines():
        head, _, rel = line.partition("::")
        if head == "0":
            raw = _read_cgroup_file(Path(root) / (rel or "/").lstrip("/")
                                    / "memory.max")
            if raw is None or raw == "max":
                return None
            try:
                return int(raw)
            except ValueError:
                return None
    return None


import sys
from pathlib import Path

import ranger

# argv shapes: the program alone (auto-detect) or the explicit pair
AUTO_ARGC = 1
EXPLICIT_ARGC = 3         # program + MEMCG_LIMIT_MB + RUNNER_RSS_MB
MIB = 1024.0 * 1024.0      # bytes per MiB, the unit both args speak


def main() -> None:
    if len(sys.argv) != AUTO_ARGC and len(sys.argv) != EXPLICIT_ARGC:
        raise SystemExit(
            "usage: fleet_sizing.py [MEMCG_LIMIT_MB RUNNER_RSS_MB]")

    if len(sys.argv) == EXPLICIT_ARGC:
        try:
            limit_mb = float(sys.argv[1])
            rss_mb = float(sys.argv[2])
        except ValueError:
            raise SystemExit(
                "MEMCG_LIMIT_MB and RUNNER_RSS_MB must be numbers (MiB)")
    else:
        limit_bytes = _self_memcg_limit_bytes()
        if limit_bytes is None:
            raise SystemExit(
                "cannot read this process's cgroup v2 memory limit "
                "(v1 host, hidden cgroup, or no limit configured) — "
                "pass it explicitly: fleet_sizing.py MEMCG_LIMIT_MB "
                "RUNNER_RSS_MB")
        limit_mb = limit_bytes / MIB
        raise SystemExit(
            f"memcg limit is {limit_mb:.0f} MiB; now measure one real "
            f"runner's peak RSS and rerun: fleet_sizing.py "
            f"{limit_mb:.0f} RUNNER_RSS_MB")

    if rss_mb <= 0:
        raise SystemExit("RUNNER_RSS_MB must be positive")
    safe = int(limit_mb // rss_mb)
    print(f"memcg limit {limit_mb:.0f} MiB ÷ {rss_mb:.0f} MiB per runner "
          f"→ safe concurrency ≈ {safe} runner(s)")
    if safe < 1:
        print("the box cannot hold even one runner "
              "— increase the limit or shrink the runner")


if __name__ == "__main__":
    main()
