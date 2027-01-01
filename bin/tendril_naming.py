#!/usr/bin/env python3
"""tendril_naming — the `remote-agents naming ...` verb family (v0.3.2).

Installs, inspects, enables, disables, migrates and rolls back TENDRIL's
vendored automatic session-naming extension (`pi/tendril-auto-name`, a
disciplined adaptation of MIT pi-auto-session-name@0.1.1 — see
pi/tendril-auto-name/ATTRIBUTION.md). Every verb here is host-managed and
runs ONLY when a human invokes it; nothing in this module is ever called
from the snapshot path, the scheduler, or any timer. It never touches
~/.pi/agent/settings.json, never writes transcripts, never handles
credentials (provider auth always resolves through Pi itself), and makes
no network calls — the enable-time model check is a STATIC registry read
(Pi's models.json overrides, then a bounded byte-scan of the pi binary's
embedded catalog; the binary is read, never run).

Verbs (all idempotent unless noted):
  install   copy the vendored extension into
            ~/.pi/agent/extensions/tendril-auto-name/ (subdirectory form:
            Pi auto-discovers <dir>/index.ts, docs/extensions.md §
            Extension Locations), write a VERSION stamp with per-file
            sha256 self-check, and REFUSE when a known third-party
            naming package is present (exact remediation printed;
            --replace-third-party required to proceed anyway — nothing
            is deleted, the flag only unblocks the copy).
  status    installed version + hash state, enabled state, collisions.
  enable    write the extension's documented global config
            (~/.pi/agent/extensions/auto-session-name.json) with the
            chosen provider/model (default zai/glm-5.3-flash — verified
            against Pi's registry at enable time; an unresolvable
            candidate fails honestly listing what IS available) and
            automatic:true. First enable keeps a one-time backup of any
            prior config for rollback.
  disable   rewrite that config with automatic:false (install stays).
  migrate   stamp served `summary`-source cache entries invalid
            (targeted: dv=0 — NOT a DERIVER_VERSION bump); entries
            re-derive once via the existing _cache_valid mechanics.
            manual/native/herdr/scheduler/llm entries are untouched.
  rollback  remove the installed extension files + restore the config
            backup (or remove a config enable created). Refuses when no
            TENDRIL stamp is present (never deletes an unknown dir).

Tests NEVER run install/enable against the real home: every path is
parametrized by `home` (and `source`), and the suite exercises the verbs
against temp dirs only. Stdlib only.
"""

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time

HOME = os.path.expanduser("~")

VENDORED_VERSION = "0.1.1-tendril.2"
UPSTREAM_NAME = "pi-auto-session-name"
UPSTREAM_VERSION = "0.1.1"
UPSTREAM_TARBALL_SHA256 = ("f7cccb573f28377938fa8f8a24ce1397f604b1e26b9b"
                           "f7c8bb01c7b1c33a15ab")

INSTALL_SUBDIR = "tendril-auto-name"
CONFIG_NAME = "auto-session-name.json"
BACKUP_SUFFIX = ".tendril-backup"
STAMP_NAME = "VERSION"

# exactly ONE discovery form lands in ~/.pi/agent/extensions/: the
# documented <dir>/index.ts layout (+ license/attribution). No manifest,
# no test files, no example config.
INSTALL_FILES = ("index.ts", "config.ts", "title.ts", "recovery.ts", "LICENSE",
                 "ATTRIBUTION.md")

# The inexpensive default candidate, verified against Pi's model registry
# at enable time (static check). If it does not resolve, enable fails
# honestly listing what IS available.
DEFAULT_PROVIDER = "zai"
DEFAULT_MODEL = "glm-5.3-flash"

# Bounds `enable` writes alongside provider/model (upstream defaults,
# except maxTitleChars 40: a name, not a sentence).
ENABLE_BOUNDS = {
    "reasoning": "low",
    "maxTokens": 96,
    "timeoutMs": 30000,
    "maxRetries": 0,
    "cooldownMs": 300000,
    "maxTitleChars": 40,
}

# Known THIRD-PARTY automatic naming packages (two naming extensions
# fighting over setSessionName would rename sessions behind each other's
# backs). Canonical list: pi/tendril-auto-name/third-party-naming-packages.
# json, shared verbatim with the vendored TS detector; this embedded copy
# is the fallback when the vendored tree is unreadable.
KNOWN_NAMING_PACKAGES = (
    "pi-auto-session-name",
    "@therynamo/pi-auto-session-name",
    "@tinysquid/pi-auto-session-name",
    "pi-session-auto-rename",
    "edxeth/pi-auto-session-titles",
    "@pixu1980/pi-sessions",
    "pi-sessions-turbo",
)


# --------------------------------------------------------------------------
# paths (all parametrized by home — tests use temp homes, never the real one)


def pi_agent_dir(home=None):
    return os.path.join(home or HOME, ".pi", "agent")


def settings_path(home=None):
    return os.path.join(pi_agent_dir(home), "settings.json")


def extensions_dir(home=None):
    return os.path.join(pi_agent_dir(home), "extensions")


def install_dir(home=None):
    return os.path.join(extensions_dir(home), INSTALL_SUBDIR)


def config_path(home=None):
    return os.path.join(extensions_dir(home), CONFIG_NAME)


def backup_path(home=None):
    return config_path(home) + BACKUP_SUFFIX


def stamp_path(home=None):
    return os.path.join(install_dir(home), STAMP_NAME)


def default_source_dir():
    """The vendored tree in the repo checkout this module was loaded from
    (<module dir>/../pi/tendril-auto-name). None when absent — an
    installed (~/.local/bin) tree has no pi/ beside it; the verb then
    requires --source (printed honestly)."""
    here = os.path.dirname(os.path.abspath(__file__))
    cand = os.path.join(here, os.pardir, "pi", INSTALL_SUBDIR)
    return cand if os.path.isdir(cand) else None


# --------------------------------------------------------------------------
# pure: third-party naming-package collision detection (mirrors
# pi/tendril-auto-name/detect.ts over the same list)


def normalize_package_entry(entry):
    """"npm:name@1.2.3" -> "name"; "npm:@scope/name@1.2" -> "@scope/name";
    "git:github.com/owner/repo@v1" -> "owner/repo"; bare entries pass
    through; lowercase."""
    s = str(entry or "").strip()
    if s.startswith("npm:"):
        s = s[4:]
    elif s.startswith("git:"):
        s = s[4:]
        s = re.sub(r"^[a-z]+://", "", s, flags=re.I)
        segments = [p for p in s.split("/") if p]
        if len(segments) >= 2:
            s = "%s/%s" % (segments[-2], segments[-1])
    at = s.rfind("@")
    if at > 0:
        s = s[:at]
    return s.lower()


def _entry_matches(normalized, known):
    k = known.lower()
    if normalized == k:
        return True
    if "/" in normalized:
        if normalized.rsplit("/", 1)[-1] == k:
            return True
    elif "/" in k and k.rsplit("/", 1)[-1] == normalized:
        return True
    return False


def load_known_namers(source_dir=None):
    """The canonical list from the vendored JSON, else the embedded copy.
    Never raises."""
    path = os.path.join(source_dir or default_source_dir() or "",
                        "third-party-naming-packages.json")
    try:
        with open(path, "rb") as f:
            data = json.loads(f.read(65536))
        if isinstance(data, list):
            known = [x for x in data if isinstance(x, str) and x]
            if known:
                return known
    except Exception:
        pass
    return list(KNOWN_NAMING_PACKAGES)


def detect_naming_collisions(packages, extension_entries, known=None):
    """Collisions of a parsed settings.json `packages` list + an
    extensions-dir listing with known third-party naming packages.
    Pure; returns [{kind, entry, match, remediation}]. An existing
    TENDRIL install never matches (its name is not in the list)."""
    known = known if known is not None else load_known_namers()
    out = []
    remed = ("remove or disable the third-party naming package (or uninstall "
             "it from ~/.pi/agent/extensions/) before installing "
             "tendril-auto-name; two naming extensions would fight over "
             "session names. If you really mean to keep both, re-run with "
             "--replace-third-party")
    for raw in packages or []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        norm = normalize_package_entry(raw)
        for k in known:
            if _entry_matches(norm, k):
                out.append({"kind": "settings-package", "entry": raw,
                            "match": k, "remediation": remed})
                break
    for raw in extension_entries or []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        base = raw.strip().lower()
        for suffix in (".ts", ".js", ".mjs"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        for k in known:
            ktail = k.lower().rsplit("/", 1)[-1]
            if base in (k.lower(), ktail):
                out.append({"kind": "extension-dir", "entry": raw,
                            "match": k, "remediation": remed})
                break
    return out


def read_settings(path):
    """{packages:[...], extensions:[...]} from a settings.json; {} parts
    for a missing/corrupt file. Never raises."""
    out = {}
    try:
        with open(path, "rb") as f:
            d = json.loads(f.read(1024 * 1024))
        if isinstance(d, dict):
            for key in ("packages", "extensions"):
                v = d.get(key)
                out[key] = [x for x in v if isinstance(x, str)] \
                    if isinstance(v, list) else []
    except Exception:
        pass
    return out


def list_extensions(path):
    """Sorted basenames of an extensions dir; [] when absent."""
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def current_collisions(home=None, known=None):
    """detect_naming_collisions over the host's real settings.json +
    extensions dir (both read-only)."""
    sp = settings_path(home)
    ext = extensions_dir(home)
    s = read_settings(sp)
    return detect_naming_collisions(s.get("packages") or [],
                                    list_extensions(ext), known=known)


# --------------------------------------------------------------------------
# pure: STATIC model-registry check (no network, the pi binary is read,
# never run)


_MODELS_SCAN_CHUNK = 8 * 1024 * 1024
_MODELS_SCAN_OVERLAP = 65536
_MODELS_MAX_AVAIL = 40


def _catalog_entry_re(provider, model):
    """The compiled catalog shape Pi embeds per model, e.g.
    "chat:glm-5.3-flash": { id: "glm-5.3-flash", name: ..., provider:
    "zai", ...}."""
    return re.compile(
        (r'"chat:%s": \{ id: "%s"[^}]*provider: "%s"'
         % (re.escape(model), re.escape(model), re.escape(provider))
         ).encode())


def _catalog_id_re(provider):
    return re.compile(
        (r'\{ id: "([^"]+)", name: [^}]*?provider: "%s"'
         % re.escape(provider)).encode())


def _scan_binary(path, entry_re, id_re, avail, max_scan_bytes):
    """True on the first catalog hit; fills `avail` with model ids while
    scanning. Bounded by max_scan_bytes."""
    seen = set()
    tail = b""
    total = 0
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(_MODELS_SCAN_CHUNK)
                if not chunk:
                    break
                buf = tail + chunk
                if entry_re.search(buf):
                    return True
                if len(avail) < _MODELS_MAX_AVAIL:
                    for m in id_re.finditer(buf):
                        mid = m.group(1).decode("utf-8", "replace")
                        if mid not in seen:
                            seen.add(mid)
                            avail.append(mid)
                            if len(avail) >= _MODELS_MAX_AVAIL:
                                break
                tail = buf[-_MODELS_SCAN_OVERLAP:]
                total += len(chunk)
                if total >= max_scan_bytes:
                    break
    except OSError:
        return False
    return False


def registry_check(provider, model, models_json=None, binary_paths=(),
                   max_scan_bytes=512 * 1024 * 1024):
    """(ok, detail, available) — is provider/model resolvable by Pi?
    Layer 1: a models.json override defining the model on the provider.
    Layer 2: the built-in catalog embedded in the pi executable (static
    byte-scan, bounded). `available` lists the provider's other models
    when the check fails — the honest refusal's body."""
    available = []
    if isinstance(models_json, dict) and isinstance(
            models_json.get("providers"), dict):
        p = models_json["providers"].get(provider)
        if isinstance(p, dict):
            models = p.get("models")
            if isinstance(models, list):
                for m in models:
                    if isinstance(m, dict) and m.get("id") == model:
                        return True, "models.json defines %s/%s" % (
                            provider, model), available
                available = [m.get("id") for m in models
                             if isinstance(m, dict)
                             and isinstance(m.get("id"), str)][:40]
    entry_re = _catalog_entry_re(provider, model)
    id_re = _catalog_id_re(provider)
    for path in binary_paths:
        if not path or not os.path.isfile(path):
            continue
        if _scan_binary(path, entry_re, id_re, available,
                        max_scan_bytes):
            return True, "built-in catalog in %s" % path, available
    return False, "%s/%s not found in Pi's model registry" % (
        provider, model), available


def resolve_pi_binaries():
    """Candidate pi executables for the static check (read-only)."""
    out = []
    which = shutil.which("pi")
    if which:
        out.append(which)
    return out


# --------------------------------------------------------------------------
# stamp / hash helpers


def sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(65536), b""):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return None


def _write_atomic(path, body, mode=0o644):
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".naming-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_stamp(home=None):
    try:
        with open(stamp_path(home), "rb") as f:
            d = json.loads(f.read(65536))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def verify_install(home=None):
    """(stamp, drift) — drift = installed files whose hash no longer
    matches the stamp ([] when intact; [names] when tampered/partial)."""
    stamp = read_stamp(home)
    if not stamp:
        return None, []
    files = stamp.get("files") if isinstance(stamp.get("files"), dict) \
        else {}
    drift = []
    for name, want in sorted(files.items()):
        got = sha256_file(os.path.join(install_dir(home), name))
        if got != want:
            drift.append(name)
    return stamp, drift


# --------------------------------------------------------------------------
# verbs (path-injected; tests always pass home=<temp>)


def _source_files(source, stderr=sys.stderr):
    """[(name, abspath)] of the vendored files to install, or None with
    a printed reason."""
    missing = [n for n in INSTALL_FILES
               if not os.path.isfile(os.path.join(source, n))]
    if missing:
        print("vendored naming tree at %s is missing %s; pass --source "
              "<pi/tendril-auto-name> from a TENDRIL checkout"
              % (source, ", ".join(missing)), file=stderr)
        return None
    return [(n, os.path.join(source, n)) for n in INSTALL_FILES]


def cmd_install(args, home=None, source=None, stdout=sys.stdout,
                stderr=sys.stderr):
    """Idempotent copy of the vendored extension + version stamp +
    sha256 self-check. settings.json is never touched."""
    home = home or HOME
    source = source or default_source_dir()
    if not source or not os.path.isdir(source):
        print("cannot locate the vendored naming tree (looked beside "
              "%s); pass --source <dir>" % os.path.dirname(
                  os.path.abspath(__file__)), file=stderr)
        return 1
    files = _source_files(source, stderr=stderr)
    if not files:
        return 1

    collisions = current_collisions(home)
    if collisions and not args.get("replace"):
        print("refusing to install tendril-auto-name: third-party naming "
              "package(s) present:", file=stdout)
        for c in collisions:
            print("  [%s] %s (matches %s)" % (c["kind"], c["entry"],
                                              c["match"]), file=stdout)
            print("    fix: %s" % c["remediation"], file=stdout)
        return 3

    idir = install_dir(home)
    stamp, drift = verify_install(home)
    hashes = {name: sha256_file(path) for name, path in files}
    if stamp and stamp.get("version") == VENDORED_VERSION and not drift \
            and all(stamp.get("files", {}).get(n) == h
                    for n, h in hashes.items()):
        print("tendril-auto-name %s already installed (%s); nothing to do"
              % (VENDORED_VERSION, idir), file=stdout)
        return 0

    for name, path in files:
        with open(path, "rb") as f:
            body = f.read()
        _write_atomic(os.path.join(idir, name), body, 0o644)
    # self-check: what landed must hash to what we copied
    bad = [n for n, h in hashes.items()
           if sha256_file(os.path.join(idir, n)) != h]
    if bad:
        print("install self-check FAILED for %s; removing the partial "
              "install" % ", ".join(bad), file=stderr)
        for n in list(hashes) + [STAMP_NAME]:
            try:
                os.unlink(os.path.join(idir, n))
            except OSError:
                pass
        return 1
    doc = {"version": VENDORED_VERSION,
           "upstream": "%s@%s" % (UPSTREAM_NAME, UPSTREAM_VERSION),
           "upstream_tarball_sha256": UPSTREAM_TARBALL_SHA256,
           "files": hashes,
           "installed_at": int(time.time())}
    _write_atomic(os.path.join(idir, STAMP_NAME),
                  json.dumps(doc, indent=1, sort_keys=True).encode()
                  + b"\n", 0o644)
    verb = "upgraded" if stamp else "installed"
    print("tendril-auto-name %s %s -> %s (%d files, hashes verified)"
          % (VENDORED_VERSION, verb, idir, len(files)), file=stdout)
    print("loads at each session's next start/resume (Pi auto-discovers "
          "extensions/<dir>/index.ts); settings.json was not touched",
          file=stdout)
    if collisions:
        print("installed over detected third-party naming package(s) "
              "(--replace-third-party): %s"
              % ", ".join(c["entry"] for c in collisions), file=stdout)
    return 0


def cmd_status(args, home=None, stdout=sys.stdout):
    home = home or HOME
    stamp, drift = verify_install(home)
    if not stamp:
        print("tendril-auto-name: not installed (%s absent)"
              % install_dir(home), file=stdout)
    else:
        state = "intact" if not drift else "MODIFIED: %s" % ", ".join(drift)
        print("installed: %s (upstream %s) — %s"
              % (stamp.get("version"), stamp.get("upstream"), state),
              file=stdout)
        print("at: %s" % install_dir(home), file=stdout)
    cfg = _read_config(home)
    if cfg is None:
        print("enabled: no (no config at %s; the extension stays "
              "default-off)" % config_path(home), file=stdout)
    else:
        print("enabled: %s (provider %s / model %s)"
              % ("yes" if cfg.get("automatic") else "no — automatic:false",
                 cfg.get("provider"), cfg.get("model")), file=stdout)
    hold = read_hold(home)
    if hold:
        print("waiting: %s/%s reports a limit until %s (%s); every unnamed "
              "session asks again after it, and has a name taken from its "
              "first instruction until then"
              % (hold.get("provider"), hold.get("model"),
                 time.strftime("%Y-%m-%d %H:%M", time.localtime(
                     hold["until"] / 1000.0)),
                 " ".join(str(hold.get("reason") or "").split())[:120]),
              file=stdout)
    collisions = current_collisions(home)
    if collisions:
        for c in collisions:
            print("collision: [%s] %s (matches %s)"
                  % (c["kind"], c["entry"], c["match"]), file=stdout)
    else:
        print("collisions: none detected", file=stdout)
    return 0


def read_hold(home=None, now=None):
    """The provider limit all sessions of this host wait for, or None."""
    try:
        with open(os.path.join(home or HOME, ".local", "state", "tendril",
                               "naming-hold.json"), "rb") as f:
            d = json.loads(f.read(65536))
        now = time.time() if now is None else now
        if isinstance(d, dict) and isinstance(d.get("until"), (int, float)) \
                and d["until"] / 1000.0 > now:
            return d
    except Exception:
        pass
    return None


def _read_config(home=None):
    try:
        with open(config_path(home), "rb") as f:
            d = json.loads(f.read(65536))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def cmd_enable(args, home=None, stdout=sys.stdout, stderr=sys.stderr,
               binaries=None):
    """Write the global config with automatic:true after a STATIC
    registry check of provider/model (default zai/glm-5.3-flash). No
    network; the check reads models.json + the pi binary's embedded
    catalog."""
    home = home or HOME
    provider = args.get("provider") or DEFAULT_PROVIDER
    model = args.get("model") or DEFAULT_MODEL
    stamp, drift = verify_install(home)
    if not stamp:
        print("tendril-auto-name is not installed; run `remote-agents "
              "naming install` first", file=stderr)
        return 1
    if drift:
        print("installed files are modified (%s); re-run "
              "`remote-agents naming install` to restore them"
              % ", ".join(drift), file=stderr)
        return 1
    models_json = _read_models_json(home)
    ok, detail, available = registry_check(
        provider, model, models_json=models_json,
        binary_paths=binaries if binaries is not None
        else resolve_pi_binaries())
    if not ok:
        print("refusing to enable: %s" % detail, file=stderr)
        if available:
            print("available %s models in the registry: %s"
                  % (provider, ", ".join(available)), file=stderr)
        print("check is static (Pi's models.json + the built-in catalog); "
              "no network was used", file=stderr)
        return 1
    cpath = config_path(home)
    prior = _read_config(home)
    bpath = backup_path(home)
    if prior is not None and not os.path.exists(bpath):
        with open(cpath, "rb") as f:
            _write_atomic(bpath, f.read(), 0o600)
        print("backed up the prior config to %s" % bpath, file=stdout)
    doc = {"provider": provider, "model": model, "automatic": True}
    doc.update(ENABLE_BOUNDS)
    _write_atomic(cpath, json.dumps(doc, indent=1, sort_keys=True).encode()
                  + b"\n", 0o600)
    if prior is None:
        # record that enable CREATED the config, so rollback removes
        # exactly what it created instead of guessing
        stamp["config_created"] = True
        stamp["config_created_at"] = int(time.time())
        _write_atomic(stamp_path(home),
                      json.dumps(stamp, indent=1, sort_keys=True).encode()
                      + b"\n", 0o644)
    print("enabled: %s/%s (automatic naming inside the Pi process, using "
          "Pi's own provider credentials)" % (provider, model), file=stdout)
    print("registry: %s" % detail, file=stdout)
    print("privacy: on each settle, a bounded excerpt (up to %d messages, "
          "%d chars total) of the conversation is sent to %s/%s"
          % (6, 12000, provider, model), file=stdout)
    print("applies to sessions started/resumed from now on; existing "
          "sessions keep their names", file=stdout)
    return 0


def _read_models_json(home=None):
    path = os.path.join(pi_agent_dir(home), "models.json")
    try:
        with open(path, "rb") as f:
            d = json.loads(f.read(4 * 1024 * 1024))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def cmd_disable(args, home=None, stdout=sys.stdout):
    home = home or HOME
    cfg = _read_config(home)
    if cfg is None:
        print("not enabled (no config at %s)" % config_path(home),
              file=stdout)
        return 0
    if not cfg.get("automatic"):
        print("already disabled (automatic:false)", file=stdout)
        return 0
    cfg["automatic"] = False
    _write_atomic(config_path(home),
                  json.dumps(cfg, indent=1, sort_keys=True).encode()
                  + b"\n", 0o600)
    print("disabled: automatic naming is now off (install stays; "
          "/auto-name still works as a manual command)", file=stdout)
    return 0


def cmd_migrate(args, home=None, stdout=sys.stdout, stderr=sys.stderr):
    """Stamp served `summary`-source cache entries invalid (dv=0)."""
    home = home or HOME
    try:
        import tendril_titles as tt
    except Exception:
        print("tendril_titles.py missing next to %s" %
              os.path.basename(__file__), file=stderr)
        return 1
    cache_path = args.get("cache_path") or tt.CACHE_FILE
    before = tt.load_cache(cache_path)
    titles = {k: dict(v) if isinstance(v, dict) else v
              for k, v in before.items()}
    total = served = stamped = 0
    for key, entry in titles.items():
        if not isinstance(entry, dict) or entry.get("source") != "summary":
            continue
        total += 1
        if _summary_was_served(entry):
            served += 1
            if not args.get("dry"):
                entry["dv"] = 0        # invalid under every deriver version
                stamped += 1
    if stamped and not args.get("dry"):
        tt.merge_cache({k: v for k, v in titles.items()
                        if v != before.get(k)}, before, cache_path)
    if args.get("dry"):
        print("summary cache entries: %d total, %d served (dry run: "
              "would stamp %d invalid with dv=0; nothing written). "
              "manual/native/herdr/scheduler/llm entries untouched."
              % (total, served, served), file=stdout)
    else:
        print("summary cache entries: %d total, %d were served, stamped "
              "%d invalid (dv=0; they re-derive once on next resolve). "
              "manual/native/herdr/scheduler/llm entries untouched."
              % (total, served, stamped), file=stdout)
    return 0


def _summary_was_served(entry):
    """Whether a summary entry would have been served BEFORE the v0.3.2
    reader fix retired the source (pre-fix _cache_valid semantics):
    dv-gated + start-pinned, title present."""
    if not isinstance(entry.get("title"), str) or not entry["title"]:
        return False
    if entry.get("dv") != 2:            # current DERIVER_VERSION at retire
        return False
    return True


def cmd_rollback(args, home=None, stdout=sys.stdout, stderr=sys.stderr):
    home = home or HOME
    stamp = read_stamp(home)
    idir = install_dir(home)
    if not stamp:
        if os.path.isdir(idir):
            print("refusing to remove %s: no TENDRIL version stamp in it "
                  "(not ours to delete)" % idir, file=stderr)
            return 1
        print("nothing to roll back (tendril-auto-name not installed)",
              file=stdout)
        return 0
    # remove exactly the stamped files, then the dir if we emptied it
    removed = 0
    for name in (stamp.get("files") or {}):
        try:
            os.unlink(os.path.join(idir, name))
            removed += 1
        except OSError:
            pass
    try:
        os.unlink(stamp_path(home))
        removed += 1
    except OSError:
        pass
    try:
        os.rmdir(idir)
    except OSError:
        pass
    cfg = _read_config(home)
    bpath = backup_path(home)
    if os.path.exists(bpath):
        with open(bpath, "rb") as f:
            _write_atomic(config_path(home), f.read(), 0o600)
        os.unlink(bpath)
        print("config restored from backup", file=stdout)
    elif cfg is not None and stamp.get("config_created"):
        try:
            os.unlink(config_path(home))
            print("config created by enable removed", file=stdout)
        except OSError:
            pass                              # already gone: fine
    print("rolled back: %d files removed; naming falls back to the "
          "existing chain (the host reader is source-driven)" % removed,
          file=stdout)
    return 0


# --------------------------------------------------------------------------
# arg parsing (pure) + main


USAGE = """usage: remote-agents naming install [--source <dir>] [--replace-third-party]
       remote-agents naming status
       remote-agents naming enable [--provider <id>] [--model <id>]
       remote-agents naming disable
       remote-agents naming migrate [--dry-run]
       remote-agents naming rollback"""


def parse_naming_args(argv):
    """({verb,...}, None) or (None, error) — pure, unit-tested. Flag
    values (--source/--provider/--model) are consumed in the walk, so
    they never masquerade as positional verbs."""
    argv = list(argv or [])
    out = {"verb": None, "source": None, "replace": False,
           "provider": None, "model": None, "dry": False}
    VALUE_FLAGS = {"--source", "--provider", "--model"}
    VERBS = ("install", "status", "enable", "disable", "migrate",
             "rollback")
    known = VALUE_FLAGS | {"--replace-third-party", "--dry-run"}
    pos = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            if a not in known:
                return None, "unknown flag %s\n%s" % (a, USAGE)
            if a in VALUE_FLAGS:
                if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
                    return None, "%s needs a value\n%s" % (a, USAGE)
                i += 1
                if a == "--source":
                    out["source"] = argv[i]
                elif a == "--provider":
                    out["provider"] = argv[i]
                else:
                    out["model"] = argv[i]
            elif a == "--replace-third-party":
                out["replace"] = True
            else:
                out["dry"] = True
        else:
            pos.append(a)
        i += 1
    if not pos or len(pos) != 1 or pos[0] not in VERBS:
        return None, USAGE
    out["verb"] = pos[0]
    verb = out["verb"]
    wrong = {
        "install": ("--provider", "--model", "--dry-run"),
        "enable": ("--source", "--replace-third-party", "--dry-run"),
        "status": ("--source", "--replace-third-party", "--provider",
                   "--model", "--dry-run"),
        "disable": ("--source", "--replace-third-party", "--provider",
                    "--model", "--dry-run"),
        "migrate": ("--source", "--replace-third-party", "--provider",
                    "--model"),
        "rollback": ("--source", "--replace-third-party", "--provider",
                     "--model", "--dry-run"),
    }[verb]
    for f in wrong:
        if f in argv:
            return None, "%s is not valid with %s\n%s" % (f, verb, USAGE)
    return out, None


def main(argv, home=None, stdout=sys.stdout, stderr=sys.stderr,
         binaries=None):
    args, error = parse_naming_args(argv)
    if error:
        print(error, file=stderr)
        return 2
    home = home or HOME
    if args["verb"] == "install":
        return cmd_install(args, home=home, source=args.get("source"),
                           stdout=stdout, stderr=stderr)
    if args["verb"] == "status":
        return cmd_status(args, home=home, stdout=stdout)
    if args["verb"] == "enable":
        return cmd_enable(args, home=home, stdout=stdout, stderr=stderr,
                          binaries=binaries)
    if args["verb"] == "disable":
        return cmd_disable(args, home=home, stdout=stdout)
    if args["verb"] == "migrate":
        args["dry"] = args.get("dry", False)
        return cmd_migrate(args, home=home, stdout=stdout, stderr=stderr)
    if args["verb"] == "rollback":
        return cmd_rollback(args, home=home, stdout=stdout, stderr=stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
