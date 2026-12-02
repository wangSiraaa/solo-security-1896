"""Self-contained test runner (stdlib only; pytest is not available offline).

Run:  python3 -m tests.run_tests
Each ``test_*`` function is executed and a summary printed.  Exit code 1 on
any failure.
"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

# Allow both ``python3 -m tests.run_tests`` and ``python3 tests/run_tests.py``.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    from tests import test_suite, test_tape_return

    modules = (test_suite, test_tape_return)
    tests = [
        (f"{mod.__name__}.{name}", fn)
        for mod in modules
        for name, fn in sorted(vars(mod).items())
        if name.startswith("test_") and callable(fn)
    ]
    failures = []
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception:  # noqa: BLE001
            failures.append(name)
            print(f"FAIL {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - len(failures)}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
