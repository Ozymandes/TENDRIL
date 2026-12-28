## Android (Termux) setup

## 0. The short way

In Termux from F-Droid:

```sh
curl -fsSL https://raw.githubusercontent.com/Ozymandes/TENDRIL/main/phone/setup.sh | sh
```

installs OpenSSH, Mosh, the `tendril` launcher and TENDRIL Link, and makes this
phone's own SSH key. Then, on the computer:

```sh
tendril pair
```

and in TENDRIL Link scan the code, or paste it. The phone checks the computer's
identity key, adds its own, and opens on that computer's Home. The code works once,
for ten minutes, and carries a one-time secret: show it like a password.

**Another computer:** the host selector at the top, *Add a machine*, and
`tendril pair` there. **A server behind a jump host:** `tendril pair <ssh-name>`, on
a computer that already logs in to it. The way there is kept in Termux in
`~/.ssh/tendril.d/`, behind one `Include` line at the top of `~/.ssh/config`;
nothing else in that file changes.

When something does not work: Settings, Diagnostics in the app names the part.
`tendril install` in Termux checks and repairs the phone's side.

Everything below does the same by hand, for a phone without TENDRIL Link or for
those who want to see each part.

## 1. Install the base

```sh
pkg update
pkg install openssh mosh
```

## 2. Dedicated SSH key (never reuse keys from other apps)

```sh
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N "" -C "termux"
```

## 3. SSH config — `~/.ssh/config`

```
Host <alias>                     # pick any short name, e.g. "home"
    HostName <tailscale-hostname-or-ip>
    User <your-host-username>       # Linux or macOS
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
    ServerAliveInterval 30
    ServerAliveCountMax 3
```

## 4. Install the public key on the host

```sh
ssh-copy-id <alias>      # asks for your password exactly once
ssh <alias>              # must now log in without a password
```

After this works, disable password auth on the host (`PermitRootLogin no`,
`PubkeyAuthentication yes`, `PasswordAuthentication no` in
`/etc/ssh/sshd_config.d/*.conf`, then `sudo sshd -t` and restart sshd).

## 5. Install both canonical launchers

The repo provides two real launchers: `phone/tendril` is the official command;
`phone/agent` is the legacy compatibility wrapper. Copy both from the Linux
host checkout over SSH. Set `HOST` to the SSH config alias from step 3 and
`REPO` to the checkout path on that host. The temporary `tendril -> agent`
symlink is removed before installing the canonical files.

```sh
set -e
HOST=home
REPO=/path/to/tendril
mkdir -p "$HOME/bin" "$HOME/tendril-launchers"
scp "$HOST:$REPO/phone/tendril" "$HOME/tendril-launchers/tendril"
scp "$HOST:$REPO/phone/agent" "$HOME/tendril-launchers/agent"
rm -f "$HOME/bin/tendril" "$HOME/bin/agent"
mv "$HOME/tendril-launchers/tendril" "$HOME/bin/tendril"
mv "$HOME/tendril-launchers/agent" "$HOME/bin/agent"
chmod 700 "$HOME/bin/tendril" "$HOME/bin/agent"
rmdir "$HOME/tendril-launchers"
echo 'export PATH=$HOME/bin:$PATH' >> ~/.bashrc
source ~/.bashrc
```

Verify both resolve to the installed repo launchers:

```sh
command -v tendril
command -v agent
ls -l ~/bin/tendril ~/bin/agent
```

Set your alias once (or pass it every time: `tendril <alias>`;
an existing `AGENT_ALIAS` keeps working):

```sh
echo 'export TENDRIL_ALIAS=<alias>' >> ~/.bashrc
```

## 6. Notifications

Install the [ntfy app](https://ntfy.sh), Subscribe → enter the topic from the
host's `~/.config/remote-agents/notify.env`. Send a test from the host with
`herdr-notify --test`.

## Detach: Ctrl+Home through the host bridge

When a workspace is attached from `remote-agents` in a TTY, the host enables a
small PTY bridge by default. It rewrites only `ESC [ 1 ; 5 H` (the modified-Home
sequence) to Herdr's Alt+D detach key (`ESC d`):

```
Ctrl+Home  →  ESC [ 1 ; 5 H  →  host bridge  →  Alt+D (ESC d)  →  detach
```

This default applies over Mosh and SSH and does not depend on `TERMUX_VERSION`
being forwarded from Termux. Plain Home (`ESC [ H`) and other input pass through
unchanged; non-TTY attachments use direct passthrough. The bridge does not
change Herdr's config or require a phone-launcher update. Set
`TENDRIL_DETACH_BRIDGE=0` in the host environment to disable it. If Herdr's
Alt+D binding has been customized, the translated key may no longer detach;
use Ctrl+B then D or restore the Alt+D detach binding.

To check what your Termux keyboard sends, run `cat -v` in a plain Termux shell
(not inside Herdr), then tap CTRL followed by HOME. The bridge recognizes
`^[[1;5H`; `Ctrl+C` exits.

## The keyboard

Three things decide whether a key reaches the pane:

- **Samsung's own keyboard** keeps composing words, and Termux passes on only what
  is committed, so letters wait in the keyboard. Termux has a switch for it, which
  `tendril install` and `tendril --upgrade` set on a Samsung phone:
  `enforce-char-based-input = true` in `~/.termux/termux.properties`. A line of
  your own about it is left as it is.
- **Tapping the terminal does not open the keyboard inside a session.** Herdr
  listens for the mouse, so a tap is a click (termux-app#5184). The toolbar's
  `KEYBOARD` key opens it. No toolbar: `Volume Up` + `Q`.
- **Escape** goes on 30 ms after it was pressed (host v0.3.3). Earlier hosts held it
  back while an agent was drawing.

## Shift+Tab: the reasoning-effort toggle

Inside a Herdr agent pane, `Shift+Tab` cycles pi's thinking/reasoning-effort
level (pi binds `shift+tab` to `app.thinking.cycle`). On a phone there is no
hardware Shift key, so the extra-keys toolbar TENDRIL installs carries a
sticky `SHIFT` button: tap `SHIFT`, then `TAB`. Termux sends the backtab
sequence `ESC [ Z` (`^[[Z` under `cat -v`), and that sequence passes through
Mosh, the TENDRIL attach bridge and `herdr session attach` byte-for-byte to
the pane — the same bytes a laptop keyboard produces.

If you wrote your own `extra-keys` layout in `~/.termux/termux.properties`,
TENDRIL never touches it — add `'SHIFT'` to a row yourself, e.g.

```
extra-keys = [['ESC','CTRL','ALT','SHIFT','TAB','HOME','END'], ['LEFT','DOWN','UP','RIGHT','PGUP','PGDN','KEYBOARD']]
```

then run `termux-reload-settings`. An install that still carries the exact
pre-SHIFT default row TENDRIL wrote earlier is migrated automatically on the
next `tendril install` / `tendril --upgrade` from the host (or re-running the
public setup script); a layout you have edited since is left alone.

then run `termux-reload-settings`. TENDRIL's own published defaults (the
pre-SHIFT row and the v0.2.2 SHIFT row) migrate automatically — whole
line, exact match only — on the next `tendril install` /
`tendril --upgrade` from the host (or re-running the public setup
script); a layout you have edited since is left alone.

Verify the whole path from a plain Termux shell: `cat -v`, tap `SHIFT` then
`TAB` — the terminal must print `^[[Z` (a plain `TAB` only moves the cursor to
the next tab stop). Inside a session, pi's status line shows the effort level
the toggle lands on.

## What version is what

Four components, four independent version stories — none of them is
"the" TENDRIL version:

- **The host CLI** (`tendril --version` on the host): the release, e.g.
  `0.2.3 (5556cd793b59)`. It updates itself: `tendril --upgrade` or
  `./install --upgrade` on the host.
- **The phone launcher** (`tendril --version` in Termux): the launcher
  file's content revision, e.g. `tendril-phone 9b512446a033`. It only
  changes when the launcher script changes — a host release that does
  not touch it leaves the id alone (that is correctness, not staleness).
  The line under it names the app build recorded at the last upgrade.
- **TENDRIL Link (the app)**: its own About sheet — version line plus
  the three update rails (app / phone components / connected host).
- **The connected host, as the app sees it**: the About sheet's
  `Connected host` rail reads the phone manifest's `version` line; a
  host older than 0.2.2 simply answers without it and the rail says
  `unknown` rather than guessing.

## Daily use

```
tendril      → workspace menu → ↑/↓ or number + Enter → work
               → Ctrl+Home (bridge) or Alt+D → menu → Q → back at ~ $
tendril ssh  → force SSH if Mosh UDP is blocked
```

`Q` (or `q`) on the menu quits TENDRIL and returns to the Termux prompt —
also when the session was opened from TENDRIL Link (v0.2.4: that session
hands over to your login shell instead of ending in "[Process
completed]"). Inside a Herdr/agent session `q` is an ordinary letter:
leave the session with Ctrl+Home or Alt+D first. Detaching never stops a
session or an agent.

## Updating TENDRIL (and when it does not)

TENDRIL Link shows **Update ready** on Home when the paired host
advertises a newer Link build; one tap runs the trusted update (phone
components + the app, Android asks you to confirm the install). The host
is never updated by the phone.

A host only advertises a new Link build after **the host itself** is
upgraded: on the host, run `tendril --upgrade` (since v0.2.4 that also
stages the official TENDRIL Link release for its phones). A phone paired
to a host that was never upgraded keeps seeing "up to date".

If Update fails on a phone, run this once in Termux and keep the output:

```sh
tendril --version; cat ~/.config/tendril/alias; \
ssh -o BatchMode=yes "$(cat ~/.config/tendril/alias)" 'remote-agents --version; remote-agents --phone-manifest | head -4'; \
pm path app.tendril.link; cmd package list packages --show-versioncode app.tendril.link; \
grep -E 'allow-external-apps' ~/.termux/termux.properties
```

It shows, in order: the phone launcher, the host alias Link uses, the
host's own version and the Link build it offers, and whether Android
answers the package probes this phone's updater depends on.

The selector footer is `N New`, `I Info`, `? Help`, `R Refresh`, `Q Quit`.
Press a footer key once; no Enter is needed. Enter remains for workspace
selection and text fields. Info returns on any key; Help pages fit the screen,
with any key advancing to the next page or returning from the last. `N` opens a
shell immediately in the selected/focused workspace's directory, with Herdr's
native directory-based name. It asks no questions and does not launch an agent;
start your agent from the shell normally. If no workspace directory is usable,
it uses the console's current directory. Detaching keeps workspaces and agents
running.

Alt+Up belongs to Pi for editing steering messages, not Herdr workspace switching.
Use Ctrl+B then a digit, ALT+digit, or Ctrl+B w for workspace switching. Existing
installs with `previous_workspace = "alt+up"` should remove that Herdr binding
and run `herdr server reload-config`; the installer no longer adds it.

## Updating the host selector

From the TENDRIL checkout root on the Linux host, update only the selector
executable:

```sh
install -m 755 bin/remote-agents "$HOME/.local/bin/remote-agents.new" &&
mv -f "$HOME/.local/bin/remote-agents.new" "$HOME/.local/bin/remote-agents"
```

This preserves host configuration and the ntfy topic/subscription settings.
Do not run the interactive installer merely to update the binary; no phone
launcher update is needed for this change. Replacing an installed file does not
replace a `remote-agents` process already running under Mosh. Detach from the
workspace normally (Alt+D, Ctrl+B then D as fallback), then quit the selector:
older selectors need `Q` then Enter; the updated selector quits with `Q` alone.
Run `tendril` again to start the updated selector; reconnecting Mosh alone is
not enough.

The supported one-command update is `tendril --upgrade` on the host (add
`--verbose` to see the installer/git output): it fast-forwards the recorded
checkout, refreshes the installed files, and — when `phone/tendril` or
`phone/termux-url-opener` changed upstream — prints `android client update
available` with the exact commands. They are the same on any phone; run them
inside Termux:

```sh
scp 'HOST_ALIAS:/path/to/tendril/phone/tendril' ~/bin/tendril
scp 'HOST_ALIAS:/path/to/tendril/phone/termux-url-opener' ~/bin/termux-url-opener
chmod 700 ~/bin/tendril ~/bin/termux-url-opener
```

`HOST_ALIAS` is the SSH config alias from step 3 and the path is the host's
tendril checkout (the upgrade prints both with your real values). A plain
selector-only change never requires a phone refresh — the upgrade says
`android     client current` instead.

## Deep links: tap a notification, land in the session

Termux registers no URL schemes, so a bare notification tap cannot open
Termux. What Termux does reliably: when a URL is **shared** to the Termux
app it runs `~/bin/termux-url-opener <url>`. The repo ships that script —
`phone/termux-url-opener` — and it recognizes TENDRIL links like
`https://…/.tendril/w15` (also `?id=…`/`?p=…` pairs; the id may be an
exact pane id like `w15:p3`), validates the id and runs
`tendril enter <id>` for you: exact focus on the emitting agent's pane,
the interactive session, and the selector after detach. `w15` is only an
example: use a live id from the selector (or `tendril link` on the host);
an unknown id exits with a clean "not found".

Install it on the phone (`HOST` = ssh alias, `REPO` = host checkout path,
as in step 5 above):

```sh
set -e
HOST=home
REPO=/path/to/tendril
mkdir -p "$HOME/bin"
scp "$HOST:$REPO/phone/termux-url-opener" "$HOME/bin/termux-url-opener"
chmod 700 "$HOME/bin/termux-url-opener"
```

Two ways in:

1. **Share flow (works today, zero setup beyond the install):** share any
   `https://…/.tendril/<id>` URL from any app → Termux → the session opens.
2. **One-tap flow (needs MacroDroid or Tasker):** the ntfy app broadcasts
   `io.heckel.ntfy.MESSAGE_RECEIVED` per message (enable "broadcast
   messages" in ntfy settings); MacroDroid turns that into a SEND intent
   to Termux (no extra permission) or a RUN_COMMAND call of
   `~/bin/tendril enter <id>` (needs `allow-external-apps=true` and the
   `RUN_COMMAND` permission grant). Exact intent fields are in
   **docs/DEEPLINK.md**.

On iOS the equivalent is an ntfy tap → Shortcut → `remote-agents focus`
over SSH → Blink; the full recipe and the canonical `tendril://` link
format also live in docs/DEEPLINK.md.

On a Mac, `./install --client` gives you the same `tendril` command
(Mosh preferred, SSH fallback) — see docs/MACOS.md.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `key-auth check failed` | Tailscale app not connected, or key not installed yet — try `ssh <alias>` interactively |
| mosh connects then dies instantly | host firewall may block UDP 60000-61000 on `tailscale0`; use `tendril ssh` meanwhile |
| menu says "cannot reach Herdr server" | the host Herdr server is down — start it locally (`herdr`) |
| `Alt+←`/`→` does nothing on the phone | Termux sends arrows with an ESC prefix, which Herdr ignores by design — for tabs use `Ctrl+B` then `N`/`P`; for workspaces tap `ALT` then a digit (no prefix), or `Ctrl+B w` + digit |
| `Alt+D` does not detach | Tap ALT then D; a custom Alt+D Herdr binding can replace detach. Use Ctrl+B then D or restore the Alt+D detach binding. The installer adds bindings only when conflict-free. |
| `Ctrl+Home` does not detach | Confirm you attached through `remote-agents` in a TTY and check the sequence with `cat -v` (`^[[1;5H`). The host bridge is on by default; it needs no forwarded `TERMUX_VERSION`. Host-side `TENDRIL_DETACH_BRIDGE=0` disables it. If Alt+D is custom-bound, the translated key may not detach; use Ctrl+B then D or restore Alt+D. |
| garbled glyphs | `pkg install font-firas-mono` or any Nerd Font, and ensure UTF-8 locale |
| tapped the notification and nothing happened | Termux cannot be opened by URL tap; use the share flow or the MacroDroid recipe — see docs/DEEPLINK.md |
