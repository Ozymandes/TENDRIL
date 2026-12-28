#!/usr/bin/env python3
"""Raw-entrypoint refusal shim for `python3 -m pytest` at the repo root.

pytest is NOT an authorized TENDRIL test entrypoint: tests/run_suite.py is
the one canonical runner (it never arms pytest). This shim makes the
refusal deterministic even when pytest is absent from the environment, and
also shadows a real pytest module when invoked via `python3 -m pytest`.
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_TESTS = os.path.join(_HERE, "tests")
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

try:
    import hermetic as _hermetic
except Exception as exc:                       # pragma: no cover - fail closed
    sys.stderr.write(
        "TENDRIL TEST GUARD: REFUSED raw test invocation "
        "(python3 -m pytest from repository root)\n"
        "Reason: guard module unavailable: %s\n" % exc)
    sys.stderr.flush()
    raise SystemExit(86)

_hermetic._refuse_raw_invocation(
    "python3 -m pytest from repository root",
    "pytest is never authorized by tests/run_suite.py")
