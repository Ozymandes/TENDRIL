#!/usr/bin/env python3
"""Raw-entrypoint refusal shim shadowing stdlib `unittest` inside tests/.

sys.path[0] is `tests/` both for `python3 tests/test_*.py` (direct test
module execution) and for `cd tests && python3 -m unittest ...`. Importing
unittest there loads THIS shim instead of stdlib; unarmed processes refuse
before any test module body runs (exit 86). If a process WAS explicitly
armed by tests/run_suite.py, the shim proxies the real stdlib unittest
package so import resolution stays unchanged. (The canonical runner itself
loads real stdlib unittest directly before any test module imports it.)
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
        "(tests/unittest.py)\n"
        "Reason: guard module unavailable: %s\n" % exc)
    sys.stderr.flush()
    raise SystemExit(86)

if __name__ == "__main__":
    _hermetic.require_suite_armed(
        "python3 -m unittest from the tests directory")
    _real = _hermetic.import_real_stdlib_unittest()
    _real.main(module=None)
else:
    _argv0 = os.path.basename(sys.argv[0] or "")
    if _argv0.startswith("test_"):
        _context = "direct test-module execution (python3 %s)" % _argv0
    else:
        _context = "raw unittest import with tests/ first on sys.path"
    _hermetic.require_suite_armed(_context)
    _hermetic.load_real_stdlib_unittest(sys.modules[__name__])
