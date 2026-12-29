# Headless Linux host profile

TENDRIL's host side also supports a server with no desktop session. This page
records the supported minimum runtime and what happens when optional host
components are absent. It is not a deployment guide or a production certification.

## Supported minimum profile

- **OS:** Ubuntu / Pop!\_OS 22.04-class Linux (`sh`, OpenSSH server).
- **Python:** 3.10, standard library only (the codebase keeps a Python 3.9
  syntax floor for other supported hosts). No Python packages are installed by
  the installer; when `tomllib` is unavailable (Python < 3.11), a small
  stdlib fallback reads the Herdr `[keys]` table used by the console help.
- **Herdr:** 0.9.3+ (or a documented compatible stand-in for isolated
  fixtures). Herdr is the agent runtime; the console and scheduler talk to it
  over its CLI/API.
- **SSH:** OpenSSH server is required for phone access (`setup.sh` checks it).
- **Not required:** a desktop session, a desktop notifier / libnotify,
  Hyprland, Omarchy, Tailscale, Mosh, or a live systemd user manager.

## Behavior with optional components missing

- **Desktop notifier / Hyprland / Omarchy absent:** the host has no dependency
  on them. Phone notifications use the optional ntfy HTTPS bridge
  (`bin/herdr-notify`); with no `~/.config/remote-agents/notify.env`, push is
  reported as `NOT CONFIGURED` and the watcher logs transitions without
  crashing.
- **Mosh absent:** the phone launcher (`phone/tendril`) selects the SSH path;
  `tendril ssh <alias>` also forces plain SSH. Pairing's `REACH` row shows
  `SSH` / `Tailscale + SSH` rather than advertising Mosh.
- **Tailscale absent:** host identity falls back to configured
  `TENDRIL_HOST` / legacy `TAILSCALE_HOST` / short hostname; `tendril_host`
  reports Tailscale as down and the installer's host summary says it was not
  detected. No command fails because of it.
- **User systemd manager absent (`systemctl` present but no live user bus):**
  - `tendril service status` reports `no service manager` (exit 3) and
    `./install` skips the watcher with a hand-run hint.
  - Scheduler/guardian refresh still writes/keeps the unit files
    content-checked, but performs no `daemon-reload` and never starts or
    enables a timer. It reports that no live user systemd manager answered and
    gives the manual commands: `remote-agents schedule tick` and
    `remote-agents health tick`.
  - `./install --upgrade` preserves disabled/inactive timer state and never
    enables or starts a timer. The upgrade summary shows `NO SERVICE MANAGER`.
  - The console `I` info panel shows `Watcher NO MANAGER`; `./install
    --doctor` shows `NO SERVICE MANAGER (run herdr-notify by hand)`.
- **No systemd at all (a container, a minimal server):** `tendril keep` is one
  foreground process that does what the two timers and the watcher unit do:
  scheduler, guardian (which also finishes pairings) and notifications. It does
  not start itself again, and it does not survive the container: the machine's own
  start script has to run it, and run it again when it ends (the line is below).
  The host tells the phone that it can schedule only while something really runs
  the tick. When nothing does, it says whether the scheduler stopped or never ran,
  and when it last did.

- **User systemd manager degraded:** treated as a live manager (it still owns
  user units). Scheduler/guardian refresh prints that the manager is degraded
  and continues; `--upgrade` still preserves the existing timer
  enabled/active state.
- **Optional tools present later:** re-running `./install` (or the refresh
  verb) detects the live manager and reconciles unit files/state; a disabled
  timer stays disabled on the upgrade path.

## `tendril keep`: what it promises

| | |
|---|---|
| Start | in a container's start script, as the user Herdr runs for and after Herdr: `su dev -c 'while :; do "$HOME/.local/bin/tendril" keep; sleep 5; done' &`. The loop is the supervisor; any other that restarts a process will do. Without one: `tendril keep` in a Herdr pane, for as long as that pane lives. With cron only: `* * * * * $HOME/.local/bin/tendril keep --once` |
| Look, end | `tendril keep --status` (exit 0 while the scheduler is really driven). `tendril keep --stop` asks the keeper to end after its round; a supervisor then starts it again, with the current code |
| One at a time | a lock the kernel holds for the process: a second one says "already running" and ends. A crash or a kill frees it; no stale file can block the next start |
| Heartbeat | every round (30 s) is a real scheduler tick. A keeper that is gone is reported as stopped after one minute; a timer or cron line that no longer ticks, after ten. `tendril health --json` shows it, and the phone offers to arm tasks only while it runs |
| Its watcher | the notification process it starts: started again at the next round if it ends |
| Itself | **not** started again by anything of TENDRIL's, neither after a crash or a kill nor after the container restarts. That is what the loop in the start script is for |
| Beside Herdr | it starts, stops and restarts nothing of Herdr's, and opens no session |
| After a gap | a one-time task that came due runs at the next tick, once. An occurrence of a repeating task that is more than an hour late is recorded as skipped, with the reason |

## A machine other people work on

```sh
./install --shared
```

installs TENDRIL for your user and keeps to its own files: `~/.local/bin`,
`~/.config/remote-agents`, `~/.local/state/tendril`, `~/.local/share/tendril`,
its unit files, and one marked block in `~/.bashrc` that puts `~/.local/bin` on
the path (a non-interactive ssh command finds TENDRIL only through it). It adds no
Pi extension and leaves Herdr's configuration alone, now and at every later
upgrade. `./uninstall` removes all of it.

Where logins are managed for you (sshd reads a key file only root may write), the
phone cannot enroll itself: TENDRIL Link shows its public key to hand to whoever
manages them.

## Supported operations

The console and read-only operations work over plain SSH with no desktop or
Tailscale: `tendril` (selector), `tendril snapshot`, `tendril attach`, `tendril
resolve|focus|link`, `tendril health --json`, `tendril capacity`, and scheduler
ticks run by hand or from a user systemd manager when available.

Useful read-only checks:

```sh
./install --doctor
./install --dry-run
tendril health --json
tendril service status
```

The installer is user-local: it never runs `sudo` or installs system packages,
and it prints exact commands for anything missing.

## Validation boundary

The headless profile is validated only in isolated local fixtures, never by
installing against a production host. Fixture evidence is not real-host
certification, deployment, or a claim about any other machine.
