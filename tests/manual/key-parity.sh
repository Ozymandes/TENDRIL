#!/usr/bin/env bash
# The same keys, typed into TENDRIL's attach on two machines through a real SSH jump, with the REAL Herdr:
# one whose Herdr TENDRIL configured, one whose Herdr nobody configured (./install --shared). By hand; needs Docker.
#   tests/manual/key-parity.sh <herdr binary> [<other remote-agents to compare, e.g. of an older commit>]
set -uo pipefail
R="$(cd "$(dirname "$0")/../.." && pwd)"; HERDR="$(readlink -f "${1:?herdr binary}")"; OLD="${2:-}"; N=tendril-key-parity
T="$(mktemp -d "$HOME/.cache/key-parity-XXXXXX")"; [ -n "${KEEP:-}" ] || trap 'docker rm -f $N >/dev/null 2>&1; rm -rf "$T"' EXIT
docker rm -f $N >/dev/null 2>&1
docker run -d --name $N --label org.tendril.eagle=fixture --network none --entrypoint sleep tendril-cleanhost:latest infinity >/dev/null
docker cp -q "$HERDR" $N:/usr/local/bin/herdr; docker cp -q "$R/bin" $N:/new; cp -r "$R/bin" "$T/old"; [ -z "$OLD" ] || cp "$OLD" "$T/old/remote-agents"; docker cp -q "$T/old" $N:/old
cat > "$T/log.py" <<'P'
# the pane: writes down every byte it is given, and draws all the while
import os, select, sys, time, tty
tty.setraw(0); f = open(os.path.expanduser("~/pane.log"), "a", buffering=1); n = 0
while True:
    if select.select([0], [], [], 0.05)[0]:
        d = os.read(0, 4096)
        if not d: break
        f.write(d.hex() + "\n")
    n += 1; os.write(1, b"\r" + b"|/-+"[n % 4:n % 4 + 1])
P
cat > "$T/drive.py" <<'P'
import fcntl, os, pty, select, struct, sys, termios, time
user, tree = sys.argv[1:]
home = "/home/" + user; log = home + "/pane.log"
KEYS = [("a", b"a"), ("Enter", b"\r"), ("Escape", b"\x1b"), ("Tab", b"\t"), ("Shift+Tab", b"\x1b[Z"), ("Home", b"\x1b[H"), ("End", b"\x1b[F"), ("Ctrl+End", b"\x1b[1;5F"),
        ("Ctrl+Left", b"\x1b[1;5D"), ("Ctrl+Right", b"\x1b[1;5C"), ("Ctrl+Up", b"\x1b[1;5A"), ("Ctrl+C", b"\x03"), ("Ctrl+D", b"\x04"), ("Ctrl+Z", b"\x1a"), ("Up", b"\x1b[A"), ("/model", b"/model")]
def attach():
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
        os.environ.update(TERM="xterm-256color")
        os.execvp("ssh", ["ssh", "-tt", "-o", "LogLevel=ERROR", "-J", "jump@127.0.0.1", user + "@127.0.0.1", "TENDRIL_CLIENT=termux python3 -c \"import importlib.util as u, importlib.machinery as m, sys; sys.path.insert(0, '%s'); s = u.spec_from_loader('ra', m.SourceFileLoader('ra', '%s/remote-agents')); r = u.module_from_spec(s); s.loader.exec_module(r); r.HERDR = '/usr/local/bin/herdr'; r._attach_session(); print('DETACHED')\"" % (tree, tree)])
    return pid, fd
def pump(fd, s, until=None):
    out = b""; end = time.time() + s
    while time.time() < end:
        if select.select([fd], [], [], 0.05)[0]:
            try: d = os.read(fd, 65536)
            except OSError: break
            if not d: break
            out += d
            if until and until in out: break
    return out
def size(): return os.path.getsize(log) if os.path.exists(log) else 0
def got(at):
    with open(log) as f: f.seek(at); return bytes.fromhex("".join(f.read().split()))
pid, fd = attach(); seen = pump(fd, 6); r = {}
open("/screen-" + user, "ab").write(seen + b"\n=====\n")
for name, b in KEYS:
    at = size(); os.write(fd, b); pump(fd, 0.7); r[name] = got(at).hex() or "nothing"
os.close(fd); os.waitpid(pid, 0); time.sleep(1)
for name, b in (("Alt+D", b"\x1bd"), ("Ctrl+Home", b"\x1b[1;5H")):
    pid, fd = attach(); pump(fd, 5); at = size(); os.write(fd, b); out = pump(fd, 4, b"DETACHED"); g = got(at).hex()
    r[name] = "detaches" if b"DETACHED" in out else "does NOT detach"
    if g: r[name] += ", the pane got " + g
    os.close(fd); os.waitpid(pid, 0); time.sleep(1)
for k, v in r.items(): print("%s\t%s" % (k, v))
P
docker cp -q "$T/log.py" $N:/log.py; docker cp -q "$T/drive.py" $N:/drive.py
docker exec -i $N bash -s <<'S'
chmod 755 /usr/local/bin/herdr; chmod -R a+rX /new /old /log.py /drive.py; mkdir -p /run/sshd ~/.ssh; ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519
printf 'Host *\n StrictHostKeyChecking accept-new\n' > ~/.ssh/config
printf '#!/bin/sh\nexec python3 /log.py\n' > /usr/local/bin/pane; chmod 755 /usr/local/bin/pane
for u in jump omarchy shared; do useradd -m -s /bin/bash $u; usermod -p '*' $u; mkdir -p /home/$u/.ssh; cp ~/.ssh/id_ed25519.pub /home/$u/.ssh/authorized_keys; chown -R $u: /home/$u; done
/usr/sbin/sshd
mkdir -p /home/omarchy/.config/herdr; printf '[keys]\nprefix = "ctrl+space"\ndetach = ["prefix+d", "alt+d", "ctrl+]"]\n' > /home/omarchy/.config/herdr/config.toml; chown -R omarchy: /home/omarchy/.config
for u in omarchy shared; do su - $u -c 'SHELL=/usr/local/bin/pane setsid nohup herdr server > server.log 2>&1 < /dev/null &'; done; sleep 3
for u in omarchy shared; do su - $u -c 'SHELL=/usr/local/bin/pane herdr workspace create --cwd ~ --label keys --focus' >/dev/null 2>&1 || su - $u -c 'tail -3 server.log'; done; sleep 2
S
# An account's FIRST attach meets Herdr's own greeting, which takes keys for itself. Shown, never counted as a pass.
for u in omarchy shared; do docker exec $N python3 /drive.py $u /new > "$T/$u-first"; docker cp -q $N:/screen-$u "$T/screen-$u"; done
for tree in ${OLD:+/old} /new; do for u in omarchy shared; do docker exec $N python3 /drive.py $u $tree > "$T/$u-$(basename $tree)"; done; done
echo "FIRST attach of an account (not part of the verdict):"; paste "$T/omarchy-first" <(cut -f2 "$T/shared-first") | awk -F'\t' '{printf "%-12s | %-34s | %-34s\n", $1, $2, $3}'
echo; echo "Every attach after it:"
printf '%-12s' KEY; for tree in ${OLD:+old} new; do printf ' | %-34s | %-34s' "configured, $tree" "nobody configured, $tree"; done; echo
cut -f1 "$T/omarchy-new" | while read -r k; do printf '%-12s' "$k"; for tree in ${OLD:+old} new; do for u in omarchy shared; do printf ' | %-34s' "$(awk -F'\t' -v k="$k" '$1==k{print $2}' "$T/$u-$tree")"; done; done; echo; done
grep -qx "a	61" "$T/shared-new" && grep -qx "Ctrl+Home	detaches" "$T/shared-new" && cmp -s "$T/omarchy-new" "$T/shared-new" && echo "PASS, from the second attach on: every key does the same on both" || { echo "FAIL: they differ, or nothing arrived"; exit 1; }
