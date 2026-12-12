"""Compare two invoice checks against independently labeled outputs, offline."""

from pathlib import Path
from tempfile import TemporaryDirectory

from examples.verified_invoice import verify


# Freeze the labels before tuning the check. The fixture invoice totals 825 cents.
CASES = [
    ("missing", None, False),
    ("bad JSON", "{", False),
    ("wrong total", '{"total_cents": 475}', False),
    ("wrong type", '{"total_cents": "825"}', False),
    ("unexpected key", '{"total_cents": 825, "debug": true}', False),
    ("correct", '{"total_cents": 825}', True),
    ("formatted", '{\n  "total_cents": 825\n}', True),
]


def evaluate(accept):
    false_passes, false_failures = [], []
    for name, contents, should_pass in CASES:
        with TemporaryDirectory() as root:
            path = Path(root) / "summary.json"
            if contents is not None:
                path.write_text(contents, encoding="utf-8")
            passed = accept(path)
            if passed and not should_pass:
                false_passes.append(name)
            if not passed and should_pass:
                false_failures.append(name)
    return false_passes, false_failures


def main():
    checks = {
        "exists": Path.is_file,
        "verified": lambda path: not verify(path, expected=825),
    }
    for name, check in checks.items():
        false_passes, false_failures = evaluate(check)
        print(f"{name}: {len(false_passes)} false passes, "
              f"{len(false_failures)} false failures")
        for case in false_passes:
            print(f"  accepted invalid case: {case}")
        for case in false_failures:
            print(f"  rejected valid case: {case}")


if __name__ == "__main__":
    main()
