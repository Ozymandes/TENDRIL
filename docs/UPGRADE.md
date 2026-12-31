# Updating and going back

What was checked, and how, is stated with each step. Neither direction touches
running Herdr sessions.

## Update a computer

```sh
tendril --upgrade
```

fast-forwards the recorded source checkout, then installs from it: the programs,
the console, the unit files, the phone launchers it serves. It refuses a checkout
with local changes. Your configuration, notification topic, schedule, consumption
history and paired phones stay as they are.

Checked for v0.3.5 in a container: from v0.2.6, v0.3.3 and v0.3.4 in place, twice
in a row, with the topic, the phone's key and names given by hand unchanged.
v0.1 has no `--upgrade`; the setup command from the README does the same there.

**A checkout with commits of its own** that has diverged from the public line is
refused, and nothing in it is touched. To run the public release beside it:

```sh
curl -fsSL https://raw.githubusercontent.com/Ozymandes/TENDRIL/main/setup.sh | TENDRIL_SRC=~/.local/share/tendril/release sh
```

`./install` from the old checkout goes back.

On a machine without systemd, `tendril keep --stop` afterwards: the running keeper has the
old code, and the machine's start script starts the new one. Where nothing starts it
again, start it by hand: `tendril keep`.

## Update a phone

Update the computer first. The app then finds the build its host offers:
Settings, Updates. From Termux, `tendril --upgrade` does the same and also renews
the launcher in `~/bin/tendril`. Pairings, the hosts and their keys survive.

Adding a machine with `tendril pair <ssh-name>` needs the v0.3.3 launcher. A phone
that says "This phone isn't set up yet" at that step has the older one: run
`tendril install` in Termux.

## Old and new together

| | host v0.2.x | host v0.3.3 |
|---|---|---|
| **app v0.2.x** | – | works as before |
| **app v0.3.3** | works; what the host lacks is not offered | everything |

App and host 0.3.5 work with 0.3.3 and 0.3.4 on the other side. With an older host
a very busy machine's answer still loses detail, never sessions; with an older
launcher in Termux too, and the app says so. An older app shows at most 32
sessions of a workspace.

## Go back on a computer

```sh
cd <the checkout>          # `tendril --version` names it
git checkout v0.2.6
./install --upgrade
```

- The schedule file is read by v0.2.6 as it is (checked with a one-time, a
  repeating and a provider-reset task). v0.2.6 runs a repeating task **once** and
  does not repeat it. The rule stays in the file, and v0.3.3 repeats it again.
- Consumption recorded in 15-minute steps is ignored by v0.2.6 and kept.
- `tendril keep`, `tendril pair <ssh-name>` and editing a task are v0.3.3 only.

## Go back on a phone

Android does not install an older build over a newer one. Uninstall TENDRIL Link,
install the older APK, pair again. Nothing is lost on the hosts: sessions, tasks
and history live there. The phone forgets its list of machines and its settings.
The SSH key in Termux stays, so a machine that already knows the phone accepts it
at once. Ways through a jump host stay in `~/.ssh/tendril.d` in Termux; delete the
file of a machine to forget its way.

## Take a phone's access away

On the computer, delete the phone's line from `~/.ssh/authorized_keys`. It ends in
`tendril-phone:<model>:<date>`. The app then says that this machine refuses it.
