"""Pre-spawn cgroup capacity sensing (issue #63).

The ONE seam both transports share for refusing to launch a harness
child into an already-full box: the caller's ``capacity_check``
policy (memory/pids threshold percentages) reads the process's OWN
cgroup v2 usage/limit and raises the honest pre-spawn refusal
(``RangerCapacityError``, from ``_util``) instead of spawning doomed
children to learn the ceiling. Sensing failure is NEVER a verdict:
v1 hosts, hidden files and "no limit" are documented no-ops.
"""
from __future__ import annotations

from pathlib import Path

from ._util import _LOG, RangerCapacityError

# Testable seams, deliberately module attributes (tests point them at
# a tmp_path tree; the default paths are the honest Linux layout):
_PROC_SELF_CGROUP = "/proc/self/cgroup"   # which cgroup the PROCESS is in
_PROC_MOUNTS = "/proc/mounts"             # where the v2 mount is resolved
_CGROUP2_MOUNT = "/sys/fs/cgroup"         # the standard cgroup v2 mount

# One policy knob per measurable cgroup resource, mapped to its v2
# (current, max) file pair. Each key is defensible in one clause:
#   memory_pct — percentage of memory.max (the fleet's shared memcg):
#                a runner past this cannot even boot its runtime, so
#                launching is burning budget into a measured wall
#   pids_pct   — percentage of pids.max (the whole cgroup's process-
#                count ceiling): a fleet that fills it dies as EAGAIN
#                thread/fork failures — the very signature #60 paces,
#                measurable BEFORE the first doomed spawn
_CAPACITY_FILE_SPECS = {
    "memory_pct": ("memory.current", "memory.max"),
    "pids_pct": ("pids.current", "pids.max"),
}


def _read_cgroup_file(path) -> "str | None":
    """One cgroup file's stripped text, or None when unreadable.

    The ONE file-read seam all sensing goes through — unreadable
    (missing file, hidden cgroup fs, permissions) is an honest
    NO-OP, never a verdict: sensing that fails never fails the run.
    """
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def _mounted_cgroup2(mounts_text) -> "str | None":
    """The first cgroup2 mount point in /proc/mounts text, or None."""
    for line in mounts_text.splitlines():
        fields = line.split()
        if len(fields) > 2 and fields[2] == "cgroup2":
            return fields[1]
    return None


def _cgroup2_mount() -> "str":
    """The cgroup v2 mount point: /proc/mounts' ``cgroup2`` entry, else
    the standard ``_CGROUP2_MOUNT`` default.

    The honest lookup the layout demands: hybrid hosts (Ubuntu-era
    systemd binds memory/pids to v1 hierarchies) mount v2 at
    ``/sys/fs/cgroup/unified``, so the relative path from
    /proc/self/cgroup resolves THERE, not under the default mount.
    A missing/unreadable /proc/mounts falls back to the standard
    path — sensing that cannot resolve never fails the run.
    """
    text = _read_cgroup_file(_PROC_MOUNTS)
    found = _mounted_cgroup2(text) if text else None
    return found or _CGROUP2_MOUNT


def _self_cgroup_v2_path(proc_path=_PROC_SELF_CGROUP) -> "str | None":
    """The cgroup v2 relative path of THIS process, or None.

    Parses /proc/self/cgroup the honest way: a v2 host carries one
    ``0::<relative path>`` line. A v1 host instead lists named
    hierarchies (``2:memory:/...``) with no ``0::`` entry, and a
    host/container hiding the file yields an unreadable path — both
    return None (documented no-op), never a fabricated verdict.
    """
    text = _read_cgroup_file(proc_path)
    if text is None:
        return None
    for line in text.splitlines():
        head, _, rel = line.partition("::")
        if head == "0":
            return rel or "/"
    return None


def _cgroup_usage_numbers(base, key) -> "tuple[int, int] | None":
    """(current, max) parsed for one resource, or None = a documented
    no-op — max missing or ``"max"`` (NO limit: nothing to refuse
    against), current missing, or unparseable numbers. Sensing that
    cannot read never fabricates a verdict and never fails the run.
    """
    cur_name, max_name = _CAPACITY_FILE_SPECS[key]
    raw_max = _read_cgroup_file(base / max_name)
    if raw_max in (None, "max"):
        return None
    raw_cur = _read_cgroup_file(base / cur_name)
    if raw_cur is None:
        return None
    try:
        return int(raw_cur), int(raw_max)
    except ValueError:
        return None


def _capacity_refusal(key, cur, mx, threshold) -> RangerCapacityError:
    """The measured-numbers refusal exception — current, max, the
    MEASURED percentage, the caller's threshold, and the sizing
    suggestion, so the caller learns the ceiling from the message
    instead of from dead children.
    """
    pct = cur * 100.0 / mx
    name = key.removesuffix("_pct")
    unit = "bytes" if key == "memory_pct" else "processes"
    if key == "memory_pct":
        hint = ("size the fleet instead: safe concurrency ≈ memcg "
                "limit ÷ per-runner RSS (see "
                "examples/code-work/fleet_sizing.py)")
    else:
        hint = ("size the fleet instead: safe concurrency ≈ pids "
                "limit ÷ per-runner process count")
    at = f"current {cur} {unit}"
    ceiling = f"max {mx} {unit}"
    measured = f"{at}, {ceiling}, threshold {threshold}%"
    verdict = f"{name} at {pct:.1f}% of its limit ({measured})"
    return RangerCapacityError(
        f"cgroup capacity check refused the run: {verdict} — "
        f"spawning a child here would be doomed; {hint}"
    )


def _capacity_gate(policy: "dict | None") -> None:
    """Refuse the run when the OWN cgroup is past the caller's threshold.

    Pre-spawn cgroup v2 sensing (issue #63), run at the shared prep
    seam (`_engine.EngineMixin._prepare_run`) so BOTH transports get
    it before any spawn (law 5): read the process's own cgroup
    usage/limit for each resource the policy names, and raise
    ``RangerCapacityError`` with the MEASURED numbers when usage
    exceeds the threshold percentage of max.

    Honest negatives — no policy (None, the default: byte-identical
    today), a v1 layout, a missing/unreadable /proc/self/cgroup or
    resource file, an unparseable number, and ``max`` with no limit
    configured — are documented NO-OPs, never a fabricated verdict and
    never a failed run. "No limit" is deliberately PROCEED-not-refuse:
    there is nothing to refuse against, and treating a missing
    ceiling as either verdict would be invented.

    The refusal is an honest pre-spawn failure (law 3): it is NOT
    ``RangerHarnessError`` (that classifies POST-RUN crashes) and is
    never retried — the transport retry loops catch only
    RangerTimeout/RangerHarnessError, so a wall the check can measure
    is never re-spawned into.
    """
    if not policy:
        return
    rel = _self_cgroup_v2_path(_PROC_SELF_CGROUP)
    if rel is None:
        _LOG.debug("capacity_check: no cgroup v2 entry — documented no-op")
        return
    base = Path(_cgroup2_mount()) / rel.lstrip("/")
    for key in sorted(policy):
        numbers = _cgroup_usage_numbers(base, key)
        if numbers is None:
            _LOG.debug("capacity_check: %s has no readable limit — "
                       "documented no-op", key)
            continue
        cur, mx = numbers
        if cur * 100.0 > mx * policy[key]:
            raise _capacity_refusal(key, cur, mx, policy[key])
