"""Run a candidate with the fixture backend and record completed call evidence."""
import json
import runpy
import sys
from pathlib import Path

# The runner starts this worker with Python's isolated mode enabled.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rangers


def run_candidate(candidate, evidence_path, fixtures):
    class FixtureBackend(rangers._Backend):
        name = "fixture"

        def build_cmd(self, options, prompt, skill_files):
            matches = [priority for text, priority in fixtures if text in prompt]
            if len(matches) != 1:
                raise ValueError("prompt must contain exactly one ticket text")
            return [sys.executable, "-c", "print(" + repr(matches[0]) + ")"], prompt

        def parse_output(self, stdout, want_stats):
            return stdout, None

    asks = []
    last_gate = None
    original_ask = rangers.Ranger.ask
    original_gate = rangers.Ranger.gate

    def ask(self, prompt, **kwargs):
        call = {"prompt": prompt, "backend": kwargs.get("backend", self.backend),
                "cwd": self.cwd, "ok": False}
        asks.append(call)
        reply = original_ask(self, prompt, **kwargs)
        call["ok"] = True
        return reply

    def gate(self, command, *args, **kwargs):
        nonlocal last_gate
        call = {"command": command, "cwd": self.cwd, "ok": False}
        last_gate = call
        result = original_gate(self, command, *args, **kwargs)
        call["ok"] = result.ok
        if not result.ok:
            print(f"gate failed (exit {result.code}): {result.output}", file=sys.stderr)
        return result

    rangers.register_backend("fixture", FixtureBackend)
    rangers.Ranger.ask = ask
    rangers.Ranger.gate = gate
    sys.argv = [str(candidate)]
    try:
        runpy.run_path(str(candidate), run_name="__main__")
    except SystemExit as exc:
        if exc.code is not None and not (isinstance(exc.code, int) and exc.code == 0):
            raise

    evidence_path.write_text(json.dumps({"asks": asks, "last_gate": last_gate}), encoding="utf-8")


if __name__ == "__main__":
    run_candidate(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3]))
