"""Child process lifecycle and bounded shell diagnostics."""

from __future__ import annotations

import os
import selectors
import signal
import time
import subprocess
from pathlib import Path

from .results import RangerError, RangerHarnessError, RangerTimeout
from .terminal import _clip


def _run_exception(exc: Exception, backend: str, install_hint: str,
                   cwd: str | Path | None, timeout: object) -> tuple[str, RangerError]:
    """Translate a harness spawn failure into its UI note and public error."""
    if isinstance(exc, FileNotFoundError):
        if cwd and not Path(cwd).is_dir():
            return "agent cwd does not exist", RangerError(
                f"agent cwd does not exist: {cwd}"
            )
        return f"{backend} CLI not found", RangerHarnessError(
            f"{backend} CLI not found on PATH — {install_hint}"
        )
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"timed out after {timeout}s", RangerTimeout(
            f"{backend} run timed out after {timeout}s"
        )
    return _clip(str(exc), 90), RangerHarnessError(
        f"{backend} run could not be spawned: {exc}"
    )


def _descendants(pid: int) -> list[int]:
    """Every process below our child `pid` (Linux /proc; empty elsewhere).

    opencode moves its run, its private server and each tool shell into
    sessions of their own, so a process-group kill cannot reach them.
    """
    children: dict[int, list[int]] = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            ppid = int(stat.read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        children.setdefault(ppid, []).append(int(stat.parent.name))
    if pid not in children.get(os.getpid(), []):
        return []  # not our child: never touch someone else's processes
    found, todo = [], [pid]
    while todo:
        kids = children.get(todo.pop(), [])
        found += kids
        todo += kids
    return found


def _kill_tree(proc: "subprocess.Popen") -> None:
    """Kill a start_new_session child, its process group and every descendant.

    Best-effort by design: a dead or already-reaped process must not
    turn cleanup into a new failure. Reap afterwards so the child never
    lingers as a zombie.
    """
    # snapshot first: once the child dies its descendants lose their parent link
    victims = _descendants(proc.pid)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    for pid in victims:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.communicate(timeout=5)
    except Exception:  # noqa: BLE001 — cleanup must never mask the exit
        pass


def _stream_cli(proc, timeout, on_line):
    """Drain both pipes under one deadline, retaining the original JSONL for parsing."""
    deadline = None if timeout is None else time.monotonic() + timeout

    def remaining():
        if deadline is None:
            return None
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        return left

    out, err = bytearray(), bytearray()
    offset = 0
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ, out)
        selector.register(proc.stderr, selectors.EVENT_READ, err)
        while selector.get_map():
            for key, _ in selector.select(remaining()):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                key.data.extend(chunk)
                if key.data is out and b"\n" in chunk:
                    end = out.rfind(b"\n") + 1
                    for line in out[offset:end].splitlines():
                        if len(line) <= 65536:
                            on_line(line.decode("utf-8", "replace"))
                    offset = end
    proc.wait(timeout=remaining())
    proc.stdout.close()
    proc.stderr.close()
    return tuple(data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
                 for data in (out, err))


def _run_contained(*popenargs, timeout=None, capture_output=False, on_line=None, **kwargs):
    """Run a command and clean up its process group when it cannot finish.

    ``subprocess.run`` only terminates its direct child after a timeout.  Ranger
    commands deliberately lead their own process group, so retain the ``Popen``
    handle here and use it to terminate the entire group before reporting the
    timeout to the caller.
    """
    if capture_output:
        if "stdout" in kwargs or "stderr" in kwargs:
            raise ValueError("stdout and stderr arguments may not be used with capture_output")
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    proc = subprocess.Popen(*popenargs, **kwargs)
    try:
        if on_line and os.name == "posix" and capture_output:
            stdout, stderr = _stream_cli(proc, timeout, on_line)
        else:
            stdout, stderr = proc.communicate(timeout=timeout)
    except BaseException:
        _kill_tree(proc)
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def run_gate(command, cwd, env, timeout):
    """Merge streams at source and read only their final 4,000 UTF-8 characters."""
    from tempfile import TemporaryFile
    from .results import _GateResult

    with TemporaryFile() as log:
        try:
            proc = subprocess.Popen(
                command, shell=True, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
        except FileNotFoundError:
            raise RangerError(f"gate() could not spawn a shell for: {command}") from None
        except OSError as exc:
            raise RangerError(f"gate() could not run {command!r}: {exc}") from None

        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired as exc:
            _kill_tree(proc)
            code = None
            stdout, stderr = exc.output, exc.stderr
        except KeyboardInterrupt:
            _kill_tree(proc)
            raise

        log.seek(max(0, log.tell() - 16000))
        output = log.read(16000).decode("utf-8", errors="replace")
        for extra in (stdout, stderr):
            if extra:
                output += extra.decode("utf-8", errors="replace") if isinstance(extra, bytes) else extra
        if code is None:
            output += ("\n" if output else "") + f"timed out after {timeout}s"
        return _GateResult(code, output)
