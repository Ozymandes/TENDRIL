"""Shared hermetic helpers for the v0.3.2 naming tests (streams D/E).

- find_node(): resolve a runnable node binary WITHOUT depending on PATH
  (the safety wrapper pins PATH to its own dir with no node). Candidates:
  $TENDRIL_NODE_BIN, which(), the common system paths, then the mise
  installs under the REAL home (read-only lookups; hermetic.REAL_HOME is
  the operator's home resolved before any redirection). None = the node
  tests skip, exactly like tests/test_titles.py's node parity test.
- run_extension_scenarios(): drive pi/tendril-auto-name's hermetic node
  harness (fake pi-ai compat boundary — NO network) with a scenarios
  JSON file, return the per-scenario JSON results.
- transcript fixture builders for the host-side reader asserts (synthetic
  shape only — NEVER real transcript content).
"""
import glob
import json
import os
import shutil
import subprocess

try:                                    # run_suite imports hermetic first
    import hermetic
    _REAL_HOME = hermetic.REAL_HOME
except Exception:                       # direct `python -m unittest` run
    _REAL_HOME = os.path.expanduser("~")

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUTO_NAME_DIR = os.path.join(REPO, "pi", "tendril-auto-name")
RUN_EVAL = os.path.join(AUTO_NAME_DIR, "test", "run-eval.mjs")
HOOKS = os.path.join(AUTO_NAME_DIR, "test", "hooks.mjs")
DETECT_TEST = os.path.join(AUTO_NAME_DIR, "test", "detect-test.mjs")

_NODE_CANDIDATES = (
    "/usr/local/bin/node",
    "/usr/bin/node",
)


def find_node():
    cand = os.environ.get("TENDRIL_NODE_BIN")
    if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
        return cand
    which = shutil.which("node")
    if which:
        return which
    for c in _NODE_CANDIDATES:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    for pattern in (
            os.path.join(_REAL_HOME, ".local/share/mise/installs/"
                         "node/*/bin/node"),
            os.path.expanduser("~/.local/share/mise/installs/"
                               "node/*/bin/node")):
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]             # newest installed version
    return None


def run_extension_scenarios(scenarios, timeout=120):
    """[(result dicts...)] or None when node is unavailable. The harness
    prints one JSON result per line; the last line is the summary."""
    node = find_node()
    if not node:
        return None
    import tempfile
    tmp = tempfile.mkdtemp(prefix="tendril-naming-scen-")
    scen_path = os.path.join(tmp, "scenarios.json")
    try:
        with open(scen_path, "w", encoding="utf-8") as f:
            json.dump(scenarios, f)
        r = subprocess.run(
            [node, "--import", HOOKS, RUN_EVAL, scen_path],
            capture_output=True, text=True, timeout=timeout, cwd=AUTO_NAME_DIR)
        if r.returncode != 0:
            raise AssertionError(
                "extension harness failed (rc %d):\n%s\n%s"
                % (r.returncode, r.stdout, r.stderr))
        results = []
        for line in r.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            results.append(json.loads(line))
        if not results or "summary" not in results[-1]:
            raise AssertionError("harness printed no summary: %r" % r.stdout)
        return results[:-1]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ----------------------------------------------------------------------
# synthetic Pi transcript fixtures (shape only)

def _iso(ts):
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def pi_session(ts_epoch, instr, name=None, markers=None, extra_names=None,
               parent=None, session_id="01a1naming0000000000000000000de"):
    """One minimal Pi transcript: header, optional session_info entries
    [(name, ts_offset)...] in order, optional tendril-title custom markers
    [(source, name, ts_offset)...], then one user message."""
    hdr_id = session_id
    lines = [json.dumps({
        "type": "session", "version": 3, "id": hdr_id,
        "timestamp": _iso(ts_epoch),
        "cwd": "/home/x", **({"parentSession": parent} if parent else {}),
    })]
    names = [("si0", name, 1)] if name else []
    for i, (nm, off) in enumerate(extra_names or []):
        names.append(("si%d" % (i + 10), nm, off))
    for sid, nm, off in names:
        lines.append(json.dumps({
            "type": "session_info", "id": sid, "parentId": None,
            "timestamp": _iso(ts_epoch + off), "name": nm,
        }))
    for source, nm, off in markers or []:
        lines.append(json.dumps({
            "type": "custom", "id": "c%s" % source, "parentId": None,
            "timestamp": _iso(ts_epoch + off), "customType": "tendril-title",
            "data": {"source": source, "name": nm},
        }))
    lines.append(json.dumps({
        "type": "message", "id": "m1", "parentId": None,
        "timestamp": _iso(ts_epoch + 2),
        "message": {"role": "user", "content": [
            {"type": "text", "text": instr}]},
    }))
    return "\n".join(lines) + "\n"
