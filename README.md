<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/hero-mobile.webp">
    <img src="docs/assets/readme/nocturne/hero.webp" alt="TENDRIL. Leave the desk. Keep the controls. Your agents. Your machines. Wherever you are. TENDRIL Link on a phone: a computer in the middle, its sessions wired to it." width="100%">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/Ozymandes/TENDRIL/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/Ozymandes/TENDRIL?style=flat-square&label=release&labelColor=0B0F11&color=CBFD75"></a>
  <a href="https://github.com/Ozymandes/TENDRIL/actions/workflows/ci.yml"><img alt="Tests" src="https://img.shields.io/github/actions/workflow/status/Ozymandes/TENDRIL/ci.yml?branch=main&style=flat-square&label=tests&labelColor=0B0F11"></a>
  <a href="https://herdr.dev"><img alt="Runtime: Herdr 0.9.3+" src="https://img.shields.io/badge/runtime-Herdr%200.9.3%2B-6FD3DE?style=flat-square&labelColor=0B0F11"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-CBFD75?style=flat-square&labelColor=0B0F11"></a>
</p>

<p align="center">
  <a href="#get-started">Get started</a> ·
  <a href="#what-you-see">What you see</a> ·
  <a href="#more-than-one-machine">More than one machine</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#security">Security</a> ·
  <a href="docs/V0.3.3.md">v0.3.3</a>
</p>

---

Agents keep working after you walk away. Sessions persist, subagents branch off, providers reset. Something finishes. Something gets stuck and waits for you.

TENDRIL watches that for you. It runs beside [Herdr](https://herdr.dev) on the computers you own, and shows on your phone which session is working, which one needs you, what comes next and how much provider quota is left. When something needs a person, one touch opens **the real terminal session**, the exact pane, through Termux and SSH.

It is not a chat client, a remote desktop or a cloud service. Nothing is copied to the phone and played back. Same host, same Herdr, same session, same state.

> **Two versions, plainly.** This page shows **v0.3.3**, code name Nocturne: a release candidate that is not published yet. The commands under [Get started](#get-started) install **v0.2.6**, the current release, which has the earlier interface. Whatever needs v0.3.3 is marked. [What v0.3.3 brings, and what it was tested on](docs/V0.3.3.md).

## What you see

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/see-mobile.webp">
    <img src="docs/assets/readme/nocturne/see.webp" alt="Home, Live, Topology and a session's Dossier in TENDRIL Link" width="100%">
  </picture>
</p>

**Home: the Living Circuit.** Your computer stands in the middle with its sessions wired to it, each with a mark, a word for its state and a time. The one you pick lights up and is named below. Under it: the way into the terminal, the next scheduled run, and a gauge of the quota left for the model you are working with.

**Live: every session on the machine.** Grouped by workspace, filtered by state, from one session to dozens. Topology shows the same sessions as a tree, with the subagents under their parents.

**Dossier: one session, read without entering it.** Its model, host, workspace and exact pane first, then its context window, its subagents, tokens as the host recorded them and the last events. What a host does not report is called unreported. It is never drawn as zero.

**Notifications: a question takes you to the question.** When a session needs an answer, tapping its notification opens that exact pane in Termux. Everything else opens its own page in the app. A locked screen shows that something happened, never whose session or what it asked.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/decide-mobile.webp">
    <img src="docs/assets/readme/nocturne/decide.webp" alt="Schedule, the task editor, Capacity and Consumption in TENDRIL Link" width="100%">
  </picture>
</p>

**Schedule: what should happen next.** Send a prompt to a new or an existing session at a time, on a repeat, when a provider's window resets, or when a session is free. The task lives on the host. Your phone can be off. Afterwards the history says what truly ran, what was skipped and why.

**Capacity and Consumption: how much is left, and where it went.** Provider windows and reset times, then tokens over 24 hours, 7 days or 30 days, by provider, model, host and session. A chart says which record it reads and from when on that record exists.

### The whole instrument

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
<summary><b>What ran, and what did not</b></summary>

The host writes down every run, every refusal and every occurrence it had to skip, with the reason. Hours are your phone's.

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/gallery-history-mobile.webp">
    <img src="docs/assets/readme/nocturne/gallery-history.webp" alt="A running task, the execution history, skipped occurrences and the runs of a repeating task" width="100%">
  </picture>
</p>
</details>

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

## More than one machine

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/pair-mobile.webp">
    <img src="docs/assets/readme/nocturne/pair.webp" alt="Adding a machine: find, verify, connect, ready" width="100%">
  </picture>
</p>

One phone, up to eight computers. Each keeps its own sessions, schedule, notifications and identity key. Two servers that both call themselves `ubuntu` stay two servers.

With **v0.3.3**, adding one takes a command and a code:

```sh
tendril pair                 # on the machine itself, at its keyboard or over SSH
tendril pair <ssh-name>      # on a computer that can already ssh to it, a jump host in between included
```

Scan the code or paste it. The phone names the machine, shows a mark drawn from its identity key, checks that key against whoever answers, and only then adds its own. A code works once, for ten minutes.

For a server behind a jump host you are authorised to use, the second form reads the way there from your own SSH configuration and passes on both verified keys. The phone checks the jump host first, then the machine behind it. If the jump host has not met your phone yet, TENDRIL shows the phone's **public** key to hand to whoever runs it.

## Get started

**You need** a Linux computer with [Herdr](https://herdr.dev) 0.9.3 or newer, Python 3.9+ and an OpenSSH server, and an Android 8+ phone with [Termux from F-Droid](https://f-droid.org/packages/com.termux/). Tailscale is the easy way to make the two reachable. Mosh keeps a session alive on bad mobile connections. Both are optional.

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

This installs v0.2.6. Both scripts end in the ordinary `tendril install`, which you can run again at any time to check or repair a machine. On a server, also run `sudo loginctl enable-linger $USER`, so that the scheduler keeps running after you log out.

More detail: [Android](docs/ANDROID.md) · [step-by-step guide](docs/TENDRIL-SETUP-GUIDE.md) · [macOS](docs/MACOS.md) · [iPhone and iPad with Blink](docs/IOS_BLINK.md)

## How it works

<p align="center">
  <picture>
    <source media="(max-width: 700px)" srcset="docs/assets/readme/nocturne/architecture-mobile.webp">
    <img src="docs/assets/readme/nocturne/architecture.webp" alt="TENDRIL Link asks Termux, Termux uses SSH, directly or through a jump host, to reach TENDRIL on each computer, which reads Herdr. Notifications travel over ntfy." width="100%">
  </picture>
</p>

- **TENDRIL Link**, the Android app, holds no SSH key and opens no SSH connection. It hands a fixed set of commands to Termux.
- **Termux** holds the phone's own SSH key and connects: directly, over Tailscale, or, with v0.3.3, through a jump host. Mosh carries interactive sessions where it can, SSH everywhere else.
- **TENDRIL on the host** is standard-library Python and a little shell. It reads Herdr, keeps the schedule and answers with one document. There is no database and no inbound port of its own.
- **Herdr** is the runtime. It owns the workspaces, the panes and the agents in them.
- **Notifications** travel over [ntfy](https://ntfy.sh), or a server of your own, on a private topic each host makes for itself.

The host is the authority on everything durable. Details: [architecture](docs/ARCHITECTURE.md) · [the contract between phone and host](docs/LINK-CONTRACT-0.2.md).

### What works where

| | Linux with systemd | Linux without systemd, containers | macOS |
|---|:---:|:---:|:---:|
| Sessions, Topology, Dossier, exact entry | ✓ | ✓ | terminal only |
| Capacity | ✓ | ✓ | – |
| Scheduling, guardian, notifications | ✓ | v0.3.3, with `tendril keep` | notifications |

A headless server needs no desktop, but something there has to run the scheduler. With systemd that is a user timer. Without it, v0.3.3 brings `tendril keep`, one foreground process that your machine's own start script has to start, and start again if it ends.

Agents: Pi, Claude Code and Codex, with the detail each of them records. Quota windows appear only for providers that report them, and only after you switch that source on. There is no TENDRIL Link for iOS yet; the terminal console works from any SSH client.

## It says what it knows

A control plane that guesses is worse than none.

- **Unreachable, offline and stopped are three things.** The network failed, Herdr is down, or you stopped it. Each has its own words and its own way out.
- **Old data looks old.** A reading keeps its age. A host that has not answered is not online.
- **A task is not run twice behind your back.** If the host disappears while a task is running, it is marked interrupted. With v0.3.3, every occurrence a repeating task missed is written down, with the reason.
- **Reviving is your decision.** The guardian tells you that Herdr went down. It never restarts it by itself.

## Security

TENDRIL lives inside the trust you already have: your SSH keys, your user account, your network. No root, no account, no analytics, no TENDRIL cloud.

- **The phone can ask, not command.** The app sends a fixed set of verbs as argument lists. Every argument is checked on the phone and again on the host. No field becomes a shell command.
- **Every machine is its key.** The key in the pairing code is compared with the one that answers. With v0.3.3, a key that changes later makes the phone withhold that host's data and say why.
- **Treat a pairing code like a password.** It never contains a private key, but it lets a phone in while it is valid.
- **Updates are pinned.** The app checks package, version and signing certificate before it hands a build to Android, and Android asks you.
- **The phone cannot stop Herdr.** Stopping is for a person at the machine.

The full model, including what is out of scope: [SECURITY.md](SECURITY.md).

## Every day

```sh
tendril                      # the console: pick a session and enter it
tendril enter w15:p3         # one exact pane
tendril schedule list        # tasks, newest first
tendril capacity status      # provider windows and resets
tendril health --json        # Herdr, TENDRIL and its services
tendril --upgrade            # update this machine; in Termux, the phone
```

In the console `?` lists the keys. In a session, **Alt+D** detaches and leaves it running. `tendril --help` has the rest.

**Updating.** `tendril --upgrade` fast-forwards a clean checkout and leaves your configuration and notification topic as they are. TENDRIL Link learns from its host that a newer build is there, and installs it over the old one with its pairings kept.

## Why this exists

Remote access was never the problem. SSH gives you a shell, Mosh keeps it alive on a train, Tailscale makes the machine reachable, and Herdr gets the most important decision right: the agents live on your machine.

The problem starts one layer above. With several agents across several computers, "can I reach the machine?" is the least interesting question. Which one is working? Which one is waiting for me? What finished? What did it cost? Will the thing I planned for four in the morning really run?

I wanted to leave the desk and still know. So TENDRIL does that one thing, and gets out of the way when you want the terminal itself.

Don't replace good tools. Compose them beautifully.

**The edge is yours.**

## Contributing

The host is plain standard-library Python and POSIX `sh`, and so is its test suite:

```sh
python3 -m unittest discover -s tests
```

Issues and pull requests are welcome. Before changing what a phone may ask a host to do, read [the contract](docs/LINK-CONTRACT-0.2.md). More reading: [changelog](CHANGELOG.md) · [deep links](docs/DEEPLINK.md).

## Acknowledgements and licence

TENDRIL stands on [Herdr](https://herdr.dev), [OpenSSH](https://www.openssh.com), [Mosh](https://mosh.org), [Termux](https://termux.dev), [ntfy](https://ntfy.sh) and [Tailscale](https://tailscale.com). The app is set in Geist and IBM Plex Mono (SIL Open Font License). Product names belong to their owners; none of them endorses TENDRIL.

[MIT](LICENSE). Every screen on this page is an unretouched capture of the v0.3.3 candidate, build 858, on the Android emulator with synthetic sessions: [provenance](docs/assets/readme/nocturne/PROVENANCE.md).
