#!/usr/bin/env python3
"""Raw-entrypoint refusal shim for `python3 -m unittest` at the repo root.

Tests may run ONLY through tests/run_suite.py, which explicitly arms this
process with a PID-bound marker. Any raw `python3 -m unittest ...` from the
repository root imports THIS file instead of the stdlib module and fails
closed with a deterministic diagnostic (exit 86). When (and only when) the
current process was armed by run_suite.py, the real stdlib unittest is
loaded, so the canonical path never depends on the shim for test imports.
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
        "(python3 -m unittest from repository root)\n"
        "Reason: guard module unavailable: %s\n" % exc)
    sys.stderr.flush()
    raise SystemExit(86)

if __name__ == "__main__":
    _hermetic.require_suite_armed("python3 -m unittest from repository root")
    _real = _hermetic.import_real_stdlib_unittest()
    _real.main(module=None)
else:
    _hermetic.require_suite_armed("raw unittest import from repository root")
    _hermetic.load_real_stdlib_unittest(sys.modules[__name__])
