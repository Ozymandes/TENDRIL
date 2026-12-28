"""pytest refusal hook (tests/conftest.py).

pytest is not an authorized TENDRIL test entrypoint and tests/run_suite.py
never arms it. Loading this conftest in a raw pytest session therefore
fails closed (exit 86) before collection/test execution.
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    import hermetic as _hermetic
except Exception as exc:                       # pragma: no cover - fail closed
    sys.stderr.write(
        "TENDRIL TEST GUARD: REFUSED raw test invocation "
        "(pytest tests/conftest.py)\n"
        "Reason: guard module unavailable: %s\n" % exc)
    sys.stderr.flush()
    raise SystemExit(86)

_hermetic.require_suite_armed("pytest (tests/conftest.py)")
