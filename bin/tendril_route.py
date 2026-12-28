#!/usr/bin/env python3
"""tendril_route — how this computer reaches another machine over ssh, for
`tendril pair <ssh-name>` (v0.3.3).

A server behind a jump host has no address a phone can dial: seen from the
phone, `127.0.0.1:2222` is the phone. A computer that already logs in there
knows the whole way, and knows both identity keys because its owner accepted
them. This module reads that way out of the local ssh configuration:

    address   host:port of the machine, as its jump host sees it
    key       the machine's ed25519 fingerprint, from known_hosts
    jump      user@host:port of the jump host, or None for a direct machine
    jump_key  the jump host's ed25519 fingerprint, from known_hosts

It reads `ssh -G` (which resolves configuration and connects to nothing) and
known_hosts. No private key is opened, named or passed on; a machine whose
key this computer has not already verified is refused, never trusted here.
"""
import os
import re
import shutil
import subprocess

import tendril_enroll

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$")
ADDRESS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}:[0-9]{1,5}$")
JUMP_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}:[0-9]{1,5}$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


class RouteError(Exception):
    """One plain sentence for the person at the terminal."""


def _run(argv):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=15,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout if p.returncode == 0 else ""


def _config(name, run):
    """`ssh -G name` as {lowercase keyword: first value}."""
    out = {}
    for line in run(["ssh", "-G", "--", name]).splitlines():
        key, _, value = line.partition(" ")
        out.setdefault(key.lower(), value.strip())
    if not out.get("hostname"):
        raise RouteError("ssh does not know '%s' on this computer." % name)
    return out


def _port_ok(text):
    return text.isdigit() and 0 < int(text) < 65536


def _known_key(cfg, label, run):
    """The ed25519 fingerprint known_hosts already holds for [cfg]'s host."""
    alias = cfg.get("hostkeyalias", "")
    if alias and alias.lower() != "none":
        name = alias
    elif cfg.get("port", "22") == "22":
        name = cfg["hostname"]
    else:
        name = "[%s]:%s" % (cfg["hostname"], cfg["port"])
    files = (cfg.get("userknownhostsfile", "~/.ssh/known_hosts") + " "
             + cfg.get("globalknownhostsfile", "")).split()
    found = set()
    for path in files:
        path = os.path.expanduser(path)
        if not os.path.isfile(path):
            continue
        for line in run(["ssh-keygen", "-F", name, "-f", path]).splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1] == "ssh-ed25519":   # not @revoked / @cert-authority
                fp = tendril_enroll.fingerprint_of_pubkey_line(" ".join(parts[1:3]))
                if fp:
                    found.add(fp)
    if len(found) == 1:
        return found.pop()
    if found:
        raise RouteError("This computer holds more than one key for %s. Clean up "
                         "known_hosts first." % label)
    raise RouteError(
        "This computer has not verified %s's ed25519 key yet. Connect once with\n"
        "  ssh -o HostKeyAlgorithms=ssh-ed25519 %s\n"
        "check the key it shows, then run this again." % (label, label))


def resolve(name, run=None):
    """The route to [name], or RouteError with a sentence that says what to do."""
    run = run or _run
    if not NAME_RE.match(name or ""):
        raise RouteError("'%s' is not an ssh name (letters, digits, dots and dashes)." % name)
    if run is _run and not (shutil.which("ssh") and shutil.which("ssh-keygen")):
        raise RouteError("ssh is not installed on this computer.")
    cfg = _config(name, run)
    user, port = cfg.get("user", ""), cfg.get("port", "22")
    if not USER_RE.match(user) or not _port_ok(port):
        raise RouteError("The ssh user or port for '%s' cannot be used." % name)
    if cfg.get("proxycommand", "none").lower() != "none":
        raise RouteError("'%s' is reached through a ProxyCommand. A phone needs the "
                         "same way as a ProxyJump." % name)
    route = {"name": name, "user": user, "address": "%s:%s" % (cfg["hostname"], port),
             "jump": None, "jump_key": None}
    if not ADDRESS_RE.match(route["address"]):
        raise RouteError("The address of '%s' cannot be used (names and IPv4 only)." % name)
    jump = cfg.get("proxyjump", "none")
    if jump.lower() != "none":
        if "," in jump:
            raise RouteError("'%s' is more than one jump away. One is supported." % name)
        word = jump[len("ssh://"):] if jump.startswith("ssh://") else jump
        juser, at, rest = word.rpartition("@")
        jname, colon, jport = rest.partition(":")
        if not NAME_RE.match(jname):
            raise RouteError("The jump host of '%s' cannot be used." % name)
        jcfg = _config(jname, run)
        if jcfg.get("proxyjump", "none").lower() != "none" \
                or jcfg.get("proxycommand", "none").lower() != "none":
            raise RouteError("'%s' is more than one jump away. One is supported." % name)
        spec = "%s@%s:%s" % (juser if at else jcfg.get("user", ""), jcfg["hostname"],
                             jport if colon else jcfg.get("port", "22"))
        if not JUMP_RE.match(spec) or not _port_ok(spec.rpartition(":")[2]):
            raise RouteError("The jump host of '%s' cannot be used." % name)
        if colon:
            jcfg["port"] = jport
        route["jump"], route["jump_key"] = spec, _known_key(jcfg, jname, run)
    route["key"] = _known_key(cfg, name, run)
    return route
