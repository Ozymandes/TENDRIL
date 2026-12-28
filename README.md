<h1 align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/hero-mobile.webp">
    <img src="docs/assets/readme/nocturne/hero.webp" alt="TENDRIL. Leave the desk. Keep the controls. Your agents. Your machines. Wherever you are." width="100%">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/Ozymandes/TENDRIL/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/Ozymandes/TENDRIL?style=flat-square&label=release&labelColor=0B0F11&color=CBFD75"></a>
  <a href="https://github.com/Ozymandes/TENDRIL/actions/workflows/ci.yml"><img alt="Tests" src="https://img.shields.io/github/actions/workflow/status/Ozymandes/TENDRIL/ci.yml?branch=main&style=flat-square&label=tests&labelColor=0B0F11"></a>
  <a href="https://herdr.dev"><img alt="Runtime: Herdr 0.9.3+" src="https://img.shields.io/badge/runtime-Herdr%200.9.3%2B-6FD3DE?style=flat-square&labelColor=0B0F11"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-CBFD75?style=flat-square&labelColor=0B0F11"></a>
</p>

<p align="center">
  <a href="#the-instrument">The instrument</a> ·
  <a href="#your-computers-together">Your computers</a> ·
  <a href="#install">Install</a> ·
  <a href="#security">Security</a> ·
  <a href="#reference">Reference</a> ·
  <a href="docs/V0.3.3.md">v0.3.3</a>
</p>

Your agents don't stop working when you walk away. Why should you have to stay?

TENDRIL brings your machines, agents and ongoing work into one beautifully designed instrument on your phone. See what's running, find what needs you, schedule what happens next, and step straight into the real session when it's time to act.

The work stays on your computers. The freedom goes with you.

Built around Herdr, SSH, Termux and the tools developers already trust, TENDRIL isn't another place for your agents to live. It's a better way to stay connected to the work they're doing.

No reconstructed conversations. No competing mobile workspace. Just the real session, right where you left it.

> **Status.** These pages show **v0.3.3**, code name Nocturne: a release candidate, not published yet. The commands under [Install](#install) install the current release, **v0.2.6**, which has the earlier interface. [What v0.3.3 brings, and what it was tested on](docs/V0.3.3.md).

## The instrument

### Everything happening. One clear view.

Open TENDRIL and see the state of your work immediately.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/see-mobile.webp">
    <img src="docs/assets/readme/nocturne/see.webp" alt="Home, Live, Topology and a session's Dossier in TENDRIL Link" width="100%">
  </picture>
</p>

**Home** turns your machine and its agents into a living circuit. Working sessions illuminate, quiet ones settle, and anything needing your attention stands apart. Select an agent to inspect it—or step straight into its real terminal session.

**Live** is the complete picture. Browse sessions across workspaces, filter by state, follow parent agents and subagents, and find the exact pane you need.

**Dossier** brings the important details together: model, machine, workspace, context, reported tokens, subagents and recent activity. What isn't reported stays unreported. TENDRIL never fills gaps with invented numbers.

The interface is designed to help you understand your work, not distract you from it.

<details>
<summary><b>Home, from calm to crowded</b></summary>

Working, asked for, with twenty sessions, and with a host that stopped answering.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/gallery-home-mobile.webp">
    <img src="docs/assets/readme/nocturne/gallery-home.webp" alt="Home while two sessions work, when one needs an answer, with twenty sessions, and when the host is silent" width="100%">
  </picture>
</p>
</details>

<details>
<summary><b>Dozens of sessions, and their subagents</b></summary>

A subagent hangs on the session that started it, with its own state, model and tokens.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/gallery-sessions-mobile.webp">
    <img src="docs/assets/readme/nocturne/gallery-sessions.webp" alt="Live with twenty sessions, a session with six subagents, its topology, and one subagent" width="100%">
  </picture>
</p>
</details>

<details>
<summary><b>Settings, diagnostics, updates</b></summary>

What each part says about itself.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/gallery-around-mobile.webp">
    <img src="docs/assets/readme/nocturne/gallery-around.webp" alt="Settings, Diagnostics, the update page and the key to the marks" width="100%">
  </picture>
</p>
</details>

## Work doesn't wait

### Set it in motion. Get on with your day.

Schedule a prompt for later, repeat a task, or resume work when the appropriate conditions are met.

The schedule lives on the computer doing the work—not on your phone. Your phone can disconnect, lose signal or switch off without becoming the thing responsible for execution.

When you return, execution history shows what actually happened: what ran, what completed, what failed and what was skipped.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/decide-mobile.webp">
    <img src="docs/assets/readme/nocturne/decide.webp" alt="Schedule, the task editor, Capacity and Consumption in TENDRIL Link" width="100%">
  </picture>
</p>

| | v0.2.x host | v0.3.3 host |
|---|:---:|:---:|
| At a time, when a provider's window resets, when a provider has capacity again | ✓ | ✓ |
| Repeating tasks, editing, history with refusals and skips | – | ✓ |
| Run by a systemd user timer | ✓ | ✓ |
| Run by `tendril keep`, where there is no systemd | – | ✓ |

Something on the host has to run the scheduler. Where nothing does, a v0.3.3 host says so and offers no scheduling.

<details>
<summary><b>What ran, and what did not</b></summary>

The host writes down every run, every refusal and every occurrence it had to skip, with the reason. Hours are your phone's.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/gallery-history-mobile.webp">
    <img src="docs/assets/readme/nocturne/gallery-history.webp" alt="A running task, the execution history, skipped occurrences and the runs of a repeating task" width="100%">
  </picture>
</p>
</details>

## Know your limits

### See what's left. Understand where it went.

Capacity and Consumption answer different questions.

Capacity shows the allowance each supported provider actually reports, including the relevant quota windows, reset times and freshness.

Consumption shows recorded token activity over time, with the provider, model, host, project and session attribution available from the underlying logs.

Explore the numbers through TENDRIL's interactive optical instruments. Follow the data from a high-level overview down to an individual model or session.

If the source doesn't measure something, TENDRIL tells you.

<details>
<summary><b>Where the tokens went</b></summary>

Recorded, never estimated. Days before the first record stay empty.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/gallery-tokens-mobile.webp">
    <img src="docs/assets/readme/nocturne/gallery-tokens.webp" alt="Consumption over a day, a week and a month, and a provider at its limit" width="100%">
  </picture>
</p>
</details>

## Your computers, together

### One phone. More than one machine.

Your laptop in Cairo. A headless Linux workbench in Stockholm. Another authorized computer somewhere else.

Each machine retains its own agents, workspaces, sessions, schedule and identity.

Choose a machine from the host selector and TENDRIL shows you its real state.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/pair-mobile.webp">
    <img src="docs/assets/readme/nocturne/pair.webp" alt="Adding a machine: find, verify, connect, ready" width="100%">
  </picture>
</p>

Adding another host begins with a pairing code. TENDRIL verifies the machine's SSH identity before it trusts the connection. For servers reached through an authorized SSH jump, it verifies both the gateway and destination.

Once paired, switching hosts should be ordinary. All the underlying networking complexity stays where it belongs.

No TENDRIL cloud account is required.

<details>
<summary><b>Two machines, one of them silent</b></summary>

Only one computer is ever the subject. When it falls silent, the last picture stays and says how old it is.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/gallery-hosts-mobile.webp">
    <img src="docs/assets/readme/nocturne/gallery-hosts.webp" alt="The list of hosts, the second host, a host that stopped answering, and its return" width="100%">
  </picture>
</p>
</details>

<details>
<summary><b>When pairing is refused</b></summary>

Four reasons, four different sentences.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/gallery-refused-mobile.webp">
    <img src="docs/assets/readme/nocturne/gallery-refused.webp" alt="A machine with another key, a jump host asking for the phone's key, an expired code and a changed identity" width="100%">
  </picture>
</p>
</details>

## The real session

### When something needs you, go straight to it.

A notification tells you an agent needs input. Tap it and, where supported, TENDRIL opens the exact persistent session in Termux.

Not a summary pretending to be a terminal.

Not a recreated conversation.

The actual Herdr workspace, tab and pane, still running on the original machine.

Your computer doesn't have to travel with you for your work to remain within reach.

## How it works

### Familiar tools. Thoughtfully composed.

TENDRIL doesn't attempt to replace the tools that already solve difficult problems well.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/architecture-mobile.webp">
    <img src="docs/assets/readme/nocturne/architecture.webp" alt="TENDRIL Link asks Termux, Termux uses SSH, directly or through a jump host, to reach TENDRIL on each computer, which reads Herdr. Notifications travel over ntfy." width="100%">
  </picture>
</p>

[Herdr](https://herdr.dev) owns the agent sessions.<br>
SSH authenticates the connection.<br>
[Tailscale](https://tailscale.com) can make remote machines reachable.<br>
[Termux](https://termux.dev) provides the phone's terminal environment.<br>
[Mosh](https://mosh.org) can improve interactive continuity where supported.<br>
[ntfy](https://ntfy.sh) carries notifications.

TENDRIL connects these capabilities into one coherent control instrument.

The host remains the authority on durable work. The phone presents the state and offers a constrained set of verified actions.

There is no separate TENDRIL cloud service holding a duplicate of your sessions.

## Why it exists

### A little less machinery between you and your work.

Remote access was never the difficult part. SSH already gives us a shell. Mosh helps keep it alive. Tailscale makes computers easier to reach.

The harder question appears once several autonomous agents are working across several machines.

Who's working? Who needs an answer? What's finished? What's scheduled next? Which model is running—and how much capacity remains?

I wanted those answers without having to sit at my desk.

So I built TENDRIL.

Not to replace the terminal, but to make it easier to know when the terminal needs me.

**Leave the desk. Keep the controls.**

---

## Install

**You need** a Linux computer with [Herdr](https://herdr.dev) 0.9.3 or newer, Python 3.9+ and an OpenSSH server, and an Android 8+ phone with [Termux from F-Droid](https://f-droid.org/packages/com.termux/). Tailscale and Mosh are optional.

**1. On the computer**

```sh
curl -fsSL https://raw.githubusercontent.com/Ozymandes/TENDRIL/main/setup.sh | sh
```

**2. On the phone, in Termux**

```sh
curl -fsSL https://raw.githubusercontent.com/Ozymandes/TENDRIL/main/phone/setup.sh | sh
```

**3. On the computer again**

```sh
tendril --pair
```

Open TENDRIL Link and scan. Android asks once for notifications and once to let TENDRIL Link run commands through Termux.

This installs v0.2.6. Both scripts end in the ordinary `tendril install`, which you can run again at any time to check or repair a machine. On a server with systemd, also run `sudo loginctl enable-linger $USER`, so that the scheduler keeps running after you log out.

Guides: [step by step](docs/TENDRIL-SETUP-GUIDE.md) · [Android](docs/ANDROID.md) · [macOS](docs/MACOS.md) · [iPhone and iPad with Blink](docs/IOS_BLINK.md)

### What works where

| | Linux with systemd | Linux without systemd, containers | macOS |
|---|:---:|:---:|:---:|
| Sessions, Topology, Dossier, exact entry | ✓ | ✓ | terminal only |
| Capacity | ✓ | ✓ | – |
| Scheduling, guardian, notifications | ✓ | v0.3.3, with `tendril keep` | notifications |

Agents: Pi, Claude Code and Codex, with the detail each of them records. Quota windows appear only for providers that report them, and only after you switch that source on. There is no TENDRIL Link for iOS; the terminal console works from any SSH client.

### Adding a machine

One phone, up to eight computers. This needs v0.3.3 on the phone and on the host.

```sh
tendril pair                 # on the machine itself, at its keyboard or over SSH
tendril pair <ssh-name>      # on a computer that can already ssh to it, a jump host in between included
```

Scan the code or paste it. It works once, for ten minutes. The phone compares the machine's SSH key with the one in the code, and only then adds its own.

For a server behind a jump host you are authorized to use, the second form reads the way there from your own SSH configuration and passes on both verified keys. The phone checks the jump host first, then the machine behind it. If the jump host has not met your phone yet, TENDRIL shows the phone's **public** key to hand to whoever runs it.

### Updating, and going back

`tendril --upgrade` fast-forwards a clean checkout and leaves your configuration and notification topic as they are. TENDRIL Link learns from its host that a newer build is there and installs it over the old one, with its pairings kept. Android refuses to put an older build over a newer one.

## Security

TENDRIL lives inside the trust you already have: your SSH keys, your user account, your network. It needs no root, and it has no account, no analytics and no inbound port of its own.

- **The phone can ask, not command.** The app sends a fixed set of verbs as argument lists. Every argument is checked on the phone and again on the host. No field becomes a shell command.
- **The app holds no SSH key.** Termux does, and it makes the connection.
- **Every machine is its key.** The key in the pairing code is compared with the one that answers. From v0.3.3, a key that changes later makes the phone withhold that host's data and say why.
- **Treat a pairing code like a password.** It never contains a private key, but it lets a phone in while it is valid.
- **Updates are pinned.** The app checks package, version and signing certificate before it hands a build to Android, and Android asks you.
- **The phone cannot stop Herdr**, and the guardian never restarts it by itself. Both are for a person at the machine.

The full model, including what is out of scope: [SECURITY.md](SECURITY.md). How releases are signed: [RELEASE.md](docs/RELEASE.md).

## Reference

```sh
tendril                      # the console: pick a session and enter it
tendril enter w15:p3         # one exact pane
tendril schedule list        # tasks, newest first
tendril capacity status      # provider windows and resets
tendril health --json        # Herdr, TENDRIL and its services
tendril --upgrade            # update this machine; in Termux, the phone
```

In the console `?` lists the keys. In a session, **Alt+D** detaches and leaves it running. `tendril --help` has the rest.

**When something is not right.** `tendril health` on the computer and *Settings, Diagnostics* in the app name the part that fails and what helps. Running the setup command again repairs an installation. Unreachable, offline and stopped are three different things here: the network failed, Herdr is down, or you stopped it.

**Under the surface.** The host is standard-library Python and a little shell, with no database. It answers the phone with one document. [Architecture](docs/ARCHITECTURE.md) · [the contract between phone and host](docs/LINK-CONTRACT-0.2.md) · [deep links](docs/DEEPLINK.md) · [changelog](CHANGELOG.md)

**Evidence.** [What v0.3.3 was tested on](docs/V0.3.3.md), check by check, with what was not run. Every screen on this page is an unretouched capture of the v0.3.3 candidate on the Android emulator with synthetic sessions: [provenance](docs/assets/readme/nocturne/PROVENANCE.md).

## Contributing

Issues and pull requests are welcome. The test suite needs nothing but Python:

```sh
python3 -u tests/run_suite.py
```

Before changing what a phone may ask a host to do, read [the contract](docs/LINK-CONTRACT-0.2.md).

## Acknowledgments and license

TENDRIL stands on [Herdr](https://herdr.dev), [OpenSSH](https://www.openssh.com), [Mosh](https://mosh.org), [Termux](https://termux.dev), [ntfy](https://ntfy.sh) and [Tailscale](https://tailscale.com). The app is set in Geist and IBM Plex Mono (SIL Open Font License). Product names belong to their owners; none of them endorses TENDRIL.

[MIT](LICENSE)
