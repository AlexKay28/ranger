"""A later edit can invalidate a previously green step."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Harness, Ranger, ScriptedBackend, Step


def main():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        config = root / "config.txt"
        config.write_text("version=1\n", encoding="utf-8")

        def add_feature(prompt):
            # A plausible bug: replace the config instead of appending to it.
            config.write_text("feature=on\n", encoding="utf-8")
            return "Feature enabled"

        version = "grep -qx 'version=1' config.txt"
        pipeline = Harness(
            Step("version", "Require version one", version, 0),
            Step("feature", "Enable the feature", "grep -qx 'feature=on' config.txt", 1),
            final_checks=[version],
        )
        result = pipeline.run(Ranger(cwd=root, backend=ScriptedBackend([add_feature])))
        print(f"Accepted={result.achieved}, failed step={result.failed_step}")
        if result.achieved or result.failed_step != "final_check:1":
            raise RuntimeError("Expected the final check to catch the regression")


if __name__ == "__main__":
    main()
