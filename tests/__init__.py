"""Fail-closed guard for importing the `tests` package.

Raw `python3 -m unittest tests.test_x` (from the repo root) and pytest's
package import mode both execute this package __init__ before any test
module. An initiated runner must have been explicitly armed by
tests/run_suite.py; otherwise refusing here prevents test module bodies
from running outside the hermetic wrapper.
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
        "(importing tests package)\n"
        "Reason: guard module unavailable: %s\n" % exc)
    sys.stderr.flush()
    raise SystemExit(86)

_hermetic.require_suite_armed(
    "raw unittest/pytest package import of `tests`")
