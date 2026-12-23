# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.0] - 2026-12-23

Operators can now set `max_emulators` in `[android]` to limit how many emulators run on a
machine. The limit is off by default.

The lease schema is now 13 for the new void reason `max_emulators`. banksman still reads
schemas 8 to 12, so an upgrade keeps existing leases. The output schema stays 6. Upgrade
all installations on the machine together. Earlier versions refuse schema 13 lease files and
configurations with the new key. After the upgrade, save the guide for agents again.

### Added

- With `max_emulators = 3`, for example, banksman reserves space for at most three emulators
  running or about to start. Emulators started outside banksman count toward the limit.
  Requests can still use running emulators. To make room for a start, banksman stops only
  emulators it started that have no lease and that the request can do without. It stops
  those that have been free longest first. If it cannot make enough room, the request waits
  as it would for a busy resource and reports the limit.

### Changed

- The guide asks agents to request several devices in one call and to specify a kind only
  when the task requires it. This lets the operator use ranks to prefer physical devices
  over emulators.

## [0.3.0] - 2026-12-09

Hidden account names. Some devices print a mask such as `XXXXXXXXX` instead of the name of each
account. banksman no longer takes the mask for an account, and `banksman admin discover` asks
the operator for the addresses. The lease schema stays 12, and the output schema stays 6. An
earlier banksman refuses an inventory that has the new table `[hidden_accounts]`, so upgrade
every banksman on the machine before `admin discover` writes it, and remove the table before a
downgrade.

### Added

- `banksman admin discover` asks for the addresses of the accounts whose names a device hides.
  Some devices print a mask such as `XXXXXXXXX` instead of each name in `dumpsys account`. adb
  cannot confirm an address that the device hides, so banksman checks only the number of
  addresses, and that each one is an address. The inventory keeps the addresses under
  `[hidden_accounts]`, with a digest of the history of the accounts on the device. banksman
  uses the addresses only while that history stays the same: after an account on the device is
  added, removed, or changed, the operator types them again. The document of a `discover` hook
  can give `hidden_accounts` and `accounts_state` for an instance, and `admin discover --json`
  shows `hidden_accounts` for each instance and in the inventory. The output schema stays 6.

### Fixed

- The Android presets no longer take a mask, such as `XXXXXXXXX`, for the name of an account.
  Before, two devices that print the same mask had an account in common, and
  `BANKSMAN_ACCOUNTS` gave a test the mask instead of an address. A mask that an earlier
  discover wrote to `[accounts]` in the inventory does nothing now; you can remove it.

## [0.2.0] - 2026-11-02

Names for devices. A person names a device by its product, such as "the S24+", and an agent
can now find it: `banksman status` shows the model and the tags of each resource, and the
operator gives a device the name that people use for it with `banksman admin tag`. The lease
schema stays 12, and the output schema stays 6. After the upgrade, save the guide for agents
again: `banksman admin doctor` names the saved copies that differ.

### Added

- `banksman admin tag <tag>=<pattern> ...` and `banksman admin untag <tag>[=<pattern>] ...`
  change the tags of the operator in the inventory, with the same checks as when banksman
  reads the file. Give a device the name that people use for it, for example
  `banksman admin tag s24plus=R5CR1234ABC`, and an agent gets it with `--where tag=s24plus`.
  `tag` warns about a pattern that matches no resource that agents may use.
- `banksman status` shows the model with its manufacturer, such as `samsung SM-S926B`, and
  the tags of each resource, in the new columns MODEL and TAGS. `status --json` has the facts
  `manufacturer` and `model`, and a new field `tags` for each resource. The output schema stays
  6, because these are new fields. A script that reads the table by the position of a column
  must take the two new columns into account.
- The summary of `banksman admin discover` names the allowed devices of the `android-device`
  preset that have no tag, with the command that tags one.
- The guide for agents tells an agent how to find a device that the user names, for example
  "the S24+": by its tag or its model in `banksman status`. Save the guide again after the
  upgrade; `banksman admin doctor` names the saved copies that differ.

### Changed

- The status is now beta, in the README and in the classifiers of the package: the core
  features are complete. Until 1.0.0, a minor version can still change the commands and the
  file formats.

## [0.1.0] - 2026-10-29

The first release, on PyPI: `pipx install banksman`. banksman leases shared Android devices,
emulators, and build slots to parallel coding agents on one machine. It has leases that end
with their holder, requests by properties, several devices and accounts in one call,
`banksman run`, an optional guard on adb and Gradle, emulators that banksman starts and ends,
paid remote devices of Android Device Streaming, `status`, `watch`, and `log`, a guide for
agents, and `banksman admin doctor`. The lease schema is 12, and the output schema is 6. The
entries below list the changes of the development before this release.

### Added

- Project scaffold: the `banksman` Python package (standard library only, Python 3.11+),
  a `banksman` command with `version` and an empty `status`, both with JSON output that
  carries a `schema` number, a pytest suite, and CI on macOS and Linux.
- The lease core: one lease file per resource in `/tmp/banksman-<uid>`, changed only
  under a file lock that is held for milliseconds; the states `booting`, `ready`,
  `draining`, and `quarantined`; and the void triggers (restart, boot deadline, hard cap,
  ended owner, idle), counted in awake time. The reaper runs at the start of every command
  that reads or changes leases.
- `banksman reap`, and a `banksman status` that lists the leases.
- Resource kinds as configuration, in `~/.config/banksman/config.toml`: counted kinds,
  kinds that list their instances by name (for example port numbers), the timeouts
  for all kinds and for each kind, and an `on_void` hook that the reaper runs to end a
  void instance. A hook that fails puts the lease in quarantine. A hook program is an
  absolute path, and a hook never outlives the command that runs it. banksman refuses a
  configuration file that a user other than the user and root owns, or that group or
  others can write to. If the take-back of a quarantined lease from an earlier boot fails
  again, the lease stays quarantined.
- Fencing in both directions. Scripts run `banksman enter`, `check`, and `leave` with the
  lease id as a token: `enter` registers a script and the process group that it created for
  its work, `check` touches the lease and exits with status 3 when it is lost, and `leave`
  refuses while the script's work still runs. A void lease drains until its scripts have
  ended, confirmed by pid and start time, and it is quarantined when they still run at its
  drain timeout (`drain_timeout`, 5 minutes by default). A release while scripts still run
  drains the lease too. By default banksman sends no signal; `stop = true` for a kind lets
  the reaper send SIGTERM, then SIGKILL, but only to processes that the lease's owner process
  started, never to the agent, a program above it, or the reaper itself. A take-back that 3
  reapers started and none finished quarantines the lease. Lease files carry the registered
  scripts, so their schema is now 2.
- Quarantined leases are also kept in `~/.local/state/banksman/quarantine`, so that a
  quarantine outlives cleaners of temporary files and restarts, and
  `banksman admin release --force` removes a lease in any state.
- Holder identity for any agent. A lease records its owner (the worktree, found from the
  `.git` entry without running `git`), the issue id (from the branch name or the worktree
  directory name, through `issue_pattern`), the agent (the nearest ancestor process whose
  program is in `agents`, `claude` and `codex` by default), the agent's process as the owner
  process, a session id when the agent gives one, a purpose, and an expected hold time.
  The `[holder]` table of the configuration sets `agents` and `issue_pattern`. `status`
  shows the holder as, for example, `codex · #123 · verify the tablet layout`, and
  `status --json` carries the purpose only with `--verbose`. `banksman whoami` shows the
  holder that banksman would record. Lease files carry the holder, so their schema is now 3.
- Discovery and the allowlist. `banksman admin discover` runs the `discover` hook or the
  preset of each discovered kind, asks which instances and accounts agents may use, and
  writes `~/.config/banksman/inventory.toml`. It selects at first only what the `preselect`
  patterns match, refuses what a person leaves unselected, and never allows a refused name
  again on its own, also not with `--all` or as an instance of another kind. `--yes` and `--json` make it scriptable. It warns
  about an account that is signed in on several selected instances, and an instance whose
  accounts are not known is not offered for work that needs an account. The presets
  `android-emulator` and `android-device` find AVDs, running emulators, and physical
  devices with their facts (such as `manufacturer`, `model`, `codename`, and the
  `display_name` of an AVD) and Google accounts; they only read, and they find the SDK in a
  fixed place or in `[android]`, never through `$ANDROID_HOME`.
- Requests by properties. `banksman acquire --where <clause>` grants a permitted resource
  that is present now and matches every clause, with the operators `=`, `!=`, `~`, `>=`, and
  `<=`, and prints `RESOURCE`, `KIND`, `LEASE`, `STATE`, and `SERIAL` as `KEY=value` lines,
  or JSON with `--json`. Facts come from discovery, and the presets now also give `running`.
  banksman sets `kind`, `account` (whether an allowed account is signed in), and `tag`
  itself, and the operator assigns tags under `[tags]` in the inventory. An unknown
  attribute or kind is an error. banksman chooses the caller's lease that it keeps with
  `--lease`, then the kind with the lowest `rank` (1 for the `android-device` preset, 0 for
  other kinds), then an instance that runs before one that does not run. banksman starts
  nothing: every grant is `ready`, and the holder starts an instance that does not run.
  `--wait` waits while every matching resource is held, and exit status 4 means that they
  are all in use.
- The `on_acquire` hook of a kind resets an instance before a run gets it. When it fails,
  the lease is given back. The lease names the process that runs the hook, and no other
  command takes the resource back or hands it on until that process has ended. After the
  reset, `acquire` reads the facts of the instance again, so that it prints the current
  serial.
- `banksman touch` and `banksman release` take the lease id. `touch` records the agent
  process as the owner process, and `release --all` gives back the leases of the caller's
  agent process. A held resource is never granted again without its lease id, also not to
  the same worktree, because several agents can work in one worktree.
- Joint acquire. `banksman acquire --as <part> ...` grants several resources in one call, all
  or nothing, and prints the keys of each part with the part name as a prefix, for example
  `PHONE_RESOURCE`. A request whose parts could not all be met even with every resource
  free fails at once. Each lease has its own id, which is printed for each part, for example
  `PHONE_LEASE`, and the leases of one `acquire` form one holding: `check`, `enter`, and
  `touch` touch all of them, and `touch --lease` and `release --lease` without `--resource`
  act on all of them, with the id of any of them. The JSON of `acquire` has a list `parts`.
  While a request resets instances, all its new leases are booting and name the `acquire`,
  so that no other process hands one on before `acquire` returns, and each boot deadline
  counts the time of the resets before it.
- Accounts leased with their device. `acquire --accounts N` grants a resource on which N
  allowed accounts are signed in now, together with those accounts, and prints them as
  `ACCOUNTS`. No request gets an account while a lease in any state lists it, so two runs
  never use one account on two devices at the same time. `status` shows the accounts of each
  lease. Lease files carry the accounts and the holding, so their schema is now 4.
- The console. `banksman status` shows every resource that agents may use, free ones
  included, with its form and API level, its state, since when it is held, its last use, when
  it can be free (expected, at the latest, and if abandoned), its accounts, and its holder. It
  never shows a discovered instance that the inventory does not allow, and it shows the notes
  of discovery only as a count, because they can name such an instance; `acquire` does the
  same. `status --json` carries the same data in a new shape, a list `resources` and `notes`.
  `banksman watch` shows the table again every few seconds.
- `banksman log` shows the history of acquire, release, void, reap, quarantine, and forced
  release events, kept in `~/.local/state/banksman/log.jsonl`, with `--since` and
  `--resource`. A release and a void record how long the lease was held and the longest time
  between two touches; a quarantine records the scripts that still ran and whether stopping
  was on for the kind. Lease files carry the time of the grant and the longest time between
  two touches, so their schema is now 5.
- Optional build slots for Gradle, an example of a counted kind that is not a device. A
  project that leases devices does not need them. `banksman admin gradle-init` prints a
  Gradle init script that the operator saves in `~/.gradle/init.d/`, and `banksman admin gradle-init --build-slot` prints
  the build-slot part that it applies, which the operator saves in `~/.gradle/banksman/`.
  Every Gradle build of the user then holds a slot of the counted kind `build` while it runs,
  also when Gradle reuses the configuration cache, and gives it back when it ends. The owner
  process of the slot is the process that runs the build, so the slot is free as soon as a
  daemon ends. A build waits for a slot for 30 minutes, or for the Gradle property
  `banksman.buildSlotWait`, and then fails with a message that says that this is a limit of
  the machine. Without `banksman` on the `PATH`, the build-slot part does nothing. On a Gradle
  older than 7.4, a build runs as it does without banksman.
- `acquire --wait` says on standard error when it starts to wait, and stops waiting when its
  owner process ends.
- `banksman run --lease <id> --resource <name> -- <command>` runs a command under a lease, in
  a process group of its own that is registered with the lease before the command starts. It
  checks the lease while the command runs, stops the group when the lease is lost (SIGTERM,
  then SIGKILL), and leaves the lease only after the group has ended. It exits with the
  status of the command, or with 3 when the lease was lost, also when the command failed after
  that. When it ends first, the command ends too. When its input is the terminal, the command
  gets the terminal, so it can read input, and Ctrl-C and Ctrl-Z work as for any command. With `--where` instead of `--lease`, it leases a resource for
  the command and gives it back after the command, so a counted kind with `count = 1` is a
  mutex for one command at a time. The command gets `BANKSMAN_RESOURCE`, `BANKSMAN_KIND`, and
  `BANKSMAN_LEASE` in its environment, and `BANKSMAN_SERIAL` and `BANKSMAN_ACCOUNTS` when the
  grant has them. Neither the command nor a hook inherits these variables from the
  environment of banksman.
- `acquire` prints `KEPT` for each part: `true` for a lease of the caller's holding that
  `--lease` kept, which can have another id than the one that the caller passed. A lease whose
  owner process still runs and started the caller keeps that owner when the caller keeps or
  touches it, so a script inside `banksman run --where` cannot move the lease of the run to
  the agent.
- The serial in the lease. A lease records the serial of its instance, for example
  `emulator-5554`, from discovery only: at the grant, after an `on_acquire` reset, and
  whenever `acquire`, `run`, `status`, or `watch` runs discovery. An instance that stops loses
  its serial, a slow discovery never undoes a newer one, and one serial belongs to one held
  lease at most. `status` shows the serial in a column and in its JSON. Hooks get
  `BANKSMAN_SERIAL`; the `on_void` hook gets the serial that discovery finds at the take-back.
  `banksman run` asks discovery for the serial before its command starts, also with `--lease`,
  and gives its command only a serial that discovery confirms then, in `BANKSMAN_SERIAL`. For a kind with an Android preset, `run` and the hooks
  also set `ANDROID_SERIAL`, or a value that no device has while the serial is not known. `run`
  replaces each argument that is exactly `{serial}` or `{resource}`, and fails before the
  command starts when it needs a serial that is not known. The `android-emulator` preset finds
  the serial of an emulator that still boots. Lease files carry the serial, so their schema is
  now 6: lease files of an earlier banksman cannot be read after the upgrade, and
  `banksman admin release --force --resource <name>` frees their resources.
- The optional adb guard. `banksman admin adb-shim` prints an `sh` wrapper that the operator
  saves as `adb` in a directory first on the `PATH` of the agents. For every call, it runs
  `banksman guard adb`, which only decides: it refuses an agent's device command with exit
  status 3 when another holding leases the device, or prints the adb of the SDK of the
  configuration, which the wrapper then runs in its own place. A call passes for a person, for a device without a lease, for the holding of the lease
  id in `BANKSMAN_LEASE` or of an owner process above the caller, and for the hooks of the
  `acquire` or the reaper that the lease names. The guard finds the device as adb does, from
  `-t`, `-s`, `-d`, `-e`, `ANDROID_SERIAL`, or the only device, and for `adb emu` by the
  console port or the only emulator. It also refuses `adb kill-server`, `adb reconnect offline`,
  `adb disconnect` without an address, and `adb forward --remove-all` while an instance of
  another holder runs. `strict = true` in the new `[guard]` table also refuses a
  device that no lease of the caller has. The guard reads the lease files without the lock,
  reads the process list and runs `adb devices` only when it must, and lets the call run with
  a warning when it cannot decide. When the configuration names no `sdk` or cannot be read, the
  guard names the adb that the wrapper saved, and when banksman cannot start or fails, the
  wrapper runs that adb itself. The `banksman` command now starts the guard without loading
  the rest of the command line.
- Two schema numbers. The lease schema is the version of the lease file format, and it
  changes on every change of the format, as before. The output schema is the version of the
  JSON that the commands print and of the lines of the log. A new field does not change it,
  and a reader ignores the fields that it does not know. It changes when a field is removed
  or renamed, or changes its type or its meaning. Both are 6 now, so a reader of schema 6
  sees no change. `banksman version` shows both numbers, and `version --json` has the new
  field `lease_schema`. `banksman log` also reads the lines of schema 5 again, so the history
  from before the upgrade to schema 6 is back. The test suite records the shape of every JSON
  document, so a change of the output fails the tests until its shape is recorded.
- Remote devices of Android Device Streaming, with the new preset `android-remote`. An
  instance is a model of the catalogue of the service, such as `tokay:34`. `banksman admin
  discover` fetches the catalogue with the `android` command line tool, whose path is the new
  key `cli` in `[android]`, and the new kind key `project` names the Google Cloud project.
  `cli_state` in `[android]` names the directory where the tool keeps its connections. The
  discovery of every other command reads only local files and adb, never the network; only a
  start, a new connection, and a take-back run the tool. The default `rank` of the preset is
  2. The
  `android-device` preset no longer offers a device whose serial starts with `localhost:`.
- Paid kinds. The new kind key `paid` marks a kind whose every use costs money; it is true by
  default for `android-remote`. `acquire` and `run --where` offer a paid resource only with
  the new flag `--paid`, and after every resource that costs nothing. A request whose matches
  are all paid fails at once and says why. `status` shows `remote (paid)`, and
  [docs/PROJECTS.md](docs/PROJECTS.md) has rules that ask the user before every `--paid`.
- `acquire --start` and `run --where --start`: banksman reserves and connects a remote device
  that does not run, extends the reservation to the hard cap of the lease, and grants it when
  adb lists it. The lease is `booting` meanwhile, under the boot deadline. The lease records
  the id of the reservation as soon as the tool prints it; `acquire` prints it as `HANDLE`,
  and `run` and the hooks get it in `BANKSMAN_HANDLE`. `run` and `acquire --lease` connect a
  dropped remote device again. A release keeps the reservation for the next request, and the
  reaper ends a reservation of a void lease only when banksman created it. Lease files carry
  the id, so the lease schema is now 7: lease files of an earlier banksman cannot be read
  after the upgrade, and `banksman admin release --force --resource <name>` frees their
  resources. The output schema stays 6: `status --json` and the grant only get the new fields
  `paid`, `handle`, and `ends`.
- Named holdings. `acquire --holding <label>` keeps the holding of the caller's agent process
  that has this label, as `--lease` does, also a paid one without a new `--paid`; without such
  a holding, it starts one with the label. The caller chooses the label, so an agent that lost
  its lease id, for example after a compaction of its context, gets the same device again
  with the same command. `run`, `touch`, and `release` take `--holding` instead of `--lease`,
  and `run --holding` needs `--resource` only when the holding has several resources. A
  holding that has a booting lease, for example of an `acquire` that a time limit stopped
  during its reset, is not kept, by a label or by a lease id: the request waits as for a
  resource in use, `run --holding` refuses it, and `release` gives it back. The new
  command `banksman held` lists the held leases of the agent process with their labels, lease
  ids, resources, and serials. `status --json --verbose` shows the label. Lease files carry the
  label, so the lease schema is now 8: lease files of an earlier banksman cannot be read after
  the upgrade, and `banksman admin release --force --resource <name>` frees their resources.
  The output schema stays 6.
- `banksman agent-guide` prints a guide for agents in the format of a skill: how to get a
  device with a label, run work on it, and give it back, the exit statuses, the time limits of
  the shell tools of agents, and the rules for paid devices and for `banksman admin`. Agents
  may run it, so the text always matches the installed banksman, and the operator can save it
  as a skill. The examples in the documentation now wait 5 minutes, less than the longest time
  for which the Bash tool of Claude Code waits for a command.
- The guide for agents describes the time limits of the shell tools as they were measured.
  The Bash tool of Claude Code moves a command that passes its timeout to the background,
  where it continues, and stops it after 10 more minutes; a stop signals every process below
  the command. The shell tool of Codex returns after about 10 seconds while the command
  continues, so the agent reads the output again until the command ends. The guide also says
  that `banksman held` shows a holding whose `acquire` continues in the background, and how to
  give a long command a background time limit. A test parses every `banksman` command that
  the guide shows, so the guide cannot show an option that banksman does not take.
- `acquire --start` and `run --where --start` start emulators too. For a granted AVD of the
  `android-emulator` preset that does not run, banksman chooses a free console port from 5554
  to 5584 and records its serial in the booting lease before the start, under the lock of the
  lease store, so two starts at the same time never get the same serial. It runs
  `emulator -avd <name> -port <port>` with the options of the new kind key `start_args` in a
  session of its own, and grants the emulator when its boot has completed, under the boot
  deadline. A start that fails, or that does not complete in time, ends the emulator and gives
  the lease back. An AVD also counts as running when the process list has its emulator, also
  in the first seconds of a start that adb does not see yet; on macOS, banksman reads the
  arguments of each process from the kernel, so a shell whose script starts an emulator does
  not count. An AVD that runs as several emulators, for example with `-read-only`, has no
  serial. A release leaves the emulator
  running; the reaper ends the emulator of a void lease only when banksman started it, by
  SIGTERM and then SIGKILL to that process only. banksman records the emulators that it
  knows in `~/.local/state/banksman/emulator`, and the output of each start in a log there.
- Unmanaged instances. An emulator or a remote device that runs, but that banksman did not
  start and did not see run when a lease of it ended, has the new state `unmanaged` in
  `status`. A request does not get it, and waits for it as for a resource in use, unless the
  new kind key `unmanaged` is `"grant"`; then it comes after the instances that banksman
  knows. An AVD whose emulator banksman knows is unmanaged too while it also runs as another
  emulator. When a lease ends, banksman records the instance that runs then, so an emulator
  that a holder started under its lease is free afterwards, not unmanaged. The lease schema and
  the output schema do not change; `status --json` has the new state value `unmanaged`.
- The free timeout. With the new kind key `free_timeout`, for example `"30m"`, valid only for
  the `android-emulator` preset and off by default, the reaper ends a free emulator that
  banksman started when no lease of its AVD has existed for that time, counted in awake time.
  Under the lock of the lease store, it first writes a `draining` lease of its own for the AVD,
  with the owner `banksman` and the new void reason `free_timeout`, then ends the emulator and
  runs the `on_void` hook as for a take-back, and deletes the lease. So a request during the end
  waits, and never gets an emulator that ends. When the end finishes after the discovery of a
  request and before its grant, the request looks again, so it never gets the serial of an
  emulator that has ended. An emulator that banksman did not start
  is never ended. The log records the end as a `reap` event with the reason `free_timeout`. The
  reaper runs only at the start of a command, so run `banksman reap` at a fixed interval to end
  free emulators also while no agent works. The record of the emulators keeps since when each
  AVD has no lease, so its schema is now 2; banksman also reads schema 1. The lease schema is
  now 9 for the new void reason, and banksman also reads lease files of schema 8, so the upgrade
  keeps the leases. The output schema stays 6: `void_reason` and the `reason` of the log have a
  new value.
- A start or a reset whose `acquire` is stopped ends at once. A `booting` lease is void as
  soon as the `acquire` that it names has ended, by pid and start time, with the new void
  reason `acquire_gone`, and the next command takes it back: it ends the emulator or the
  reservation that banksman started, and runs the `on_void` hook. Before, the lease waited for
  its boot deadline, and a request with the same label waited for it too. This covers SIGTERM
  and SIGKILL, and a shell tool that signals every process below the command, the emulator
  too. The lease schema is now 10 for the new void reason, and banksman also reads lease files
  of schemas 8 and 9. The output schema stays 6.
- A request does not get an instance whose lease ended after its discovery started. A look of
  `acquire` decides with the facts of its discovery: whether the instance runs, and its serial,
  its handle, and its accounts. A lease that ended meanwhile can have changed the instance: the
  reaper removed the reservation of a remote device, the failed start of another request ended
  its emulator, or the holder stopped its emulator before the release. Every end of a lease now
  records its awake time in `.ended.json` in the state directory, and a resource whose lease
  ended after the discovery of the request started counts as in use for that look. When only
  such resources keep the request from being met, `acquire` looks again at once, also without
  `--wait`; a second such look in a row counts as busy. This replaces the check of the
  emulators that banksman knows, which covered only emulators. The record has a schema of its
  own; the lease schema and the output schema do not change.
- A warn mode for the adb guard, and a record of what the guard refuses. With
  `strict = "warn"` in `[guard]`, the guard lets an agent's device command on a device that no
  lease of its holding has run, says in one line on standard error that strict mode would
  refuse it, and records it in the log. Each refusal, in every mode, is in the log too, as a
  new `guard` event with the new fields `action` (`refused` or `warned`), `command` (only the
  words of the adb command, never its arguments), and `serial`; its `reason` says why, and its
  holder is the caller. A refused command for every device has one event for each running
  device of another holder. `banksman log` has the new options `--event`, which shows only the
  events of one kind, and `--count`, which groups the events by event, device, worktree, and
  agent: `banksman log --event guard --count` lists the flows that still use devices without
  banksman. The guard takes the lock of the lease store only to add an event, and waits for it
  for half a second at most. The strict refusal and the refusal for the device of another
  holder now end with "Run banksman agent-guide and follow it". The output schema stays 6, and
  an earlier banksman leaves the guard events out of its `log`.
- Affinity: a request gets the free instance that its worktree used last first, among the
  instances of the same rank, also before one that runs, so that banksman starts the stopped AVD
  of the worktree instead of granting the running AVD of another worktree. An unmanaged
  instance never counts as the worktree's. `affinity = false` turns it off for a kind. The grant
  prints the new line `PREVIOUS`, and its JSON the new field `previous`: `self` when the last
  lease of the instance that a holder used was of the same worktree, ended with a release on
  this boot, and banksman knows of nothing that changed the instance since, otherwise `other`.
  A take-back hook, a void lease, a forced release, a restart, a new reservation of a remote
  device, and an `on_acquire` hook all make it `other`; a kept lease is `self`. The helper of
  a project sets `BANKSMAN_PREVIOUS`, and the stub prints `PREVIOUS`. The record of the ends of
  leases moved from `.ended.json` in the state directory to
  `~/.local/state/banksman/ended.json`, so that it outlives a restart, and it now keeps the
  last lease that a holder used for each resource; its schema is now 2, and a record of
  schema 1 counts as empty. A record that cannot be written no longer stops the end of a
  lease: the command warns, and deletes the record, so that it does not name an earlier holder
  as the last one. `BANKSMAN_ENDED` changes its path for tests. The lease schema and
  the output schema do not change.
- `release --end`, with `--lease`, `--holding`, `--resource`, or `--all`, gives the lease back
  and ends its instance when banksman started it: the emulator that banksman started, or the
  reservation of a remote device that banksman created. A release otherwise leaves the
  emulator running until the free timeout of its kind, and keeps the reservation, which costs
  money, until its own end. For an instance that banksman did not start, or a reservation that
  it adopted, the release says that it leaves the instance as it is, and releases anyway. While
  another `acquire` still starts or resets the instance, the release decides only when that
  `acquire` has ended, so that it also ends a reservation whose id the start did not know yet.
  The end is a take-back: the lease drains with the new void reason `released_end` and the
  releasing command as its reaper, so that no request gets the instance and the adb guard
  refuses it meanwhile; the command then ends the instance, runs the `on_void` hook of the
  kind, and deletes the lease. While scripts of the lease still run, the lease drains first,
  with `stop = true` the release stops them first, and the instance ends only after them, at a
  later command. An instance that does not end quarantines the lease. The log records a
  `release` event with the new field `end`, then a `reap` with the reason `released_end`. A
  release with an end counts as a release for `PREVIOUS`, unless an `on_void` hook ran. The
  lease schema is now 11 for the new void reason, and banksman also reads lease files of
  schemas 8, 9, and 10. The output schema stays 6.
- `banksman admin doctor` checks an install and changes nothing: the Python version, the
  banksman on the `PATH`, the configuration, the inventory and which allowed instances
  discovery finds now, the adb and the emulator of the Android SDK with `adb version` and
  whether adb can list the devices, the adb that comes first on the `PATH`, the directories of
  banksman, and the quarantined leases. It
  compares the saved adb wrapper, the two Gradle files, and the guide for agents saved as a
  skill with what this banksman prints, and gives the command that saves a file again. Each
  check is `ok`, `warn`, `fail`, or `skip`, the exit status is 1 when a check fails, and
  `--json` prints the checks.
- `run --holding` without `--resource` runs the command under every held lease of the
  holding, also the lease of a port or an account in it, and `--resource` can be repeated to
  choose some of the leases. The run registers its group with each lease, checks each one, and
  stops the command with status 3 when any of them is lost, so that a test runner that shards
  a run over several devices is fenced by the lease of each device. Before, `run --holding`
  needed one `--resource` for a holding of several resources. The command gets
  `BANKSMAN_RESOURCES` and `BANKSMAN_SERIALS`, and the placeholders `{resources}` and
  `{serials}` become one argument each: comma-separated lists in the order of the resource
  names, or of the `--resource` options. The lists of serials have only the serials that are
  known, and `{serials}` is an error while a device of the run has no known serial. Under
  several leases, the variables of one lease are not set, `{serial}` and `{resource}` are an
  error, `BANKSMAN_LEASE` is the id of one lease of the holding, and `ANDROID_SERIAL` names no
  device when the run has several devices, or names the only device of the run. Under one
  lease, nothing changes, and the lists have one value. The stub for tests sets the lists and
  replaces the new placeholders. The lease schema and the output schema do not change.
- A device call of the holder through the adb guard now touches its lease. When the guard lets
  a device command run because a held lease of the caller's holding has the device, through
  `BANKSMAN_LEASE` or through an owner process above the caller, it touches that lease and the
  other held leases of its holding, as `touch` does but without recording an owner process,
  when the last touch of one of these leases is more than a minute old, or more than a quarter
  of its idle timeout when that is shorter. So an agent that uses its device with direct adb calls keeps its lease, and an
  emulator that banksman started no longer ends under the agent after the idle timeout. A call
  within that time takes no lock. A touch that is due waits for the lock for half a second at
  most, never touches a lease that is void or that changed since the guard read it, and when
  it fails, the call runs as before and the guard says nothing. A refused or warned call, a
  call of a person, and a command for every device touch nothing. For a holder behind the
  guard, `longest_quiet` now counts the time without a banksman call and without a device
  call. The lease schema and the output schema do not change.
- The grant prints the new line `STARTED`, and its JSON the new field `started`: `true` for a
  part whose instance this `acquire` started with `--start`, an emulator that it started or
  the reservation of a remote device that it created, and `false` for an instance that ran
  already, a reservation that the start adopted, a kept lease, and a request without
  `--start`. A script can report whether its run started the instance, and end only what it
  started with `release --end`. The helper of a project sets `BANKSMAN_STARTED`, and the stub
  prints `STARTED=false`, or the value of `BANKSMAN_STUB_STARTED`. The guide for agents names
  the key. The lease schema and the output schema do not change.
- `banksman held` now also shows the adb calls of the agent process from the last 15 minutes
  that the adb guard refused or warned about, so that an agent finds a refusal that a script
  hid, for example a script that drops the standard error of adb. It groups them as
  `log --count` does: how many, the time of the last one, the resource, the details as `log`
  shows them, and, for the device of another holder, that holder as `status` shows it, or that
  its lease has ended. It finds them by the pid of the agent process and, for an event with a
  session, by the session too, so that a pid that the system gave to a new agent process does
  not show the calls of the earlier one; with `--owner-pid`, the pid alone counts. It reads
  only the last megabyte of the log. `held --json` has the groups in the new field `guard`, with
  the fields of `log --count --json`, or `null` when the log cannot be read. A guard event now
  records the lease id of the lease of the device. When an agent process has such calls,
  `status` shows a note that points to `held`. The guide for agents tells an agent to run
  `banksman held` first when a device command or a script fails for a reason that it does not
  explain. The lease schema and the output schema do not change.
- A command that has left the process tree of its agent, for example a test runner that a
  script started with `nohup` or in a session of its own, now finds its agent process through
  the pid variable of the agent, `CLAUDE_PID` for `claude`, when no known agent is above it.
  banksman takes the process that the variable names when it runs, its program is that agent
  and is in `agents`, and it started no later than the caller and each of its ancestors below
  the nearest ancestor that they share, so that a pid that the system gave to another agent
  process after the agent ended does not count; the walk up the process tree still comes first.
  Acquire, `touch`, `release --all`, `held`, `whoami`, `status`, and the adb guard use the same
  rule, so the guard refuses such a command on the device of another holding, and lets it use and
  touch the devices of its agent. A script that has left the process tree of `banksman run
  --where` keeps the run as the owner process of its lease when its `BANKSMAN_LEASE` names a
  lease of the holding, so the lease still ends with the run. The lease schema and the output
  schema do not change.
- An emulator that an agent started outside banksman, for example in a script that starts the
  emulator before it asks for a lease, now goes to that agent. Discovery reads the environment
  of the only emulator of an AVD that runs and that banksman does not know, and finds the agent
  process that started it as for a caller: the nearest agent above it, otherwise the agent
  process that its pid variable names. A request whose agent process is that one gets the
  emulator as one that banksman knows, also through `banksman run --where`; for every other
  request it stays unmanaged. The grant prints `STARTED=false` and `PREVIOUS=other`, and the end
  of the lease records the emulator, as for an emulator that the holder started under a lease,
  so from then on every request can get it. banksman still ends no emulator that it did not
  start, also when its agent has ended. `status` shows the agent of an unmanaged emulator in the
  HOLDER column, also when that agent has ended, and `status --json` has it in the new field
  `started_by` of each resource. The guide for agents tells an agent to acquire such an
  emulator of its own and not to start a second AVD, and to prefer `--start`. The lease
  schema and the output schema do not change.
- A start that continues after its `acquire`. `acquire --start --no-wait` prints the grant
  as soon as it has the resources, with `STATE=booting`, and a banksman process of its own
  continues the start and the `on_acquire` hook. `acquire` forks twice, so that this process
  leaves the process tree and the session of the caller before the shell tool of an agent can
  stop it. Under the lock of the lease store, it takes the booting leases over, in place of the
  `acquire`, only while they are valid and name that `acquire`. The leases are void as soon as
  it has ended, so a start that dies frees the instance at the next command. A start of an
  emulator ends early, and ends the emulator, when its lease is no longer booting, so a release
  of the holding stops it; this also applies to a start in a waiting `acquire`. `--no-wait`
  needs `--start`, and a request whose new booting leases would join a holding that has other
  leases is refused. The grant prints `STARTED=true` for a part whose instance the request starts. The new
  command `banksman wait --holding <label>`, or `--lease <id>`, exits with 0 when every lease of
  the holding is ready, and then touches the holding and prints its leases as `held` does, with
  4 while a lease boots, and with 3 when the holding is lost; `--wait` looks again every second.
  `wait --json` prints the leases with the fields of `held --json`. `run --holding` names `wait`
  when it refuses a booting lease. The guide for agents tells an agent to use `--no-wait` with
  `--start`. The lease schema and the output schema do not change.
- An agent's `adb devices` through the adb guard now says which devices are its own. For
  `adb devices` and `adb devices -l` of a caller with an agent process, the guard prints one
  line on standard error before the wrapper runs adb: the devices that the held leases of the
  caller's holdings have, by serial, or by resource while the serial is not known, after the
  label of each holding; or that no device is the caller's, and that `banksman acquire` gets
  one. A lease that is void by the rules of the reaper, for example after its idle timeout, but
  not reaped yet, is not named. Standard output stays the output of adb. The line names no free device, no other
  holder, and no purpose, adds no event to the log, and takes no lock. A person's call, a call
  with `BANKSMAN_LEASE` such as a command of `banksman run`, and `adb track-devices` get
  nothing, and when the guard cannot make the line, it says nothing. The new key
  `devices_note = false` in `[guard]` turns the line off. Outside `banksman run`, `adb devices`
  through the guard now reads the lease files and the process list, which adds about 30 ms to
  the call. The guide for agents names the line. The lease schema and the output schema do not
  change.
- The adb guard now refuses an agent's device command on a lease of its holding that is void by
  the rules of the reaper but not reaped yet, for example after the idle timeout while no
  banksman command ran. It says that the lease is lost, and why, as for a lease that drains,
  and a person's call still passes. Before, the call ran, and the touch left the void lease as
  it was. The guard applies every rule but the one for a restart, and reads the process list
  for them only when a rule needs a process, so a call with `BANKSMAN_LEASE` still decides
  without the process list while its lease is touched. The lease schema and the output schema
  do not change.
- The input age, the unused timeout, and the reap job. The `android-emulator` preset now gives
  the fact `input_age` for a running emulator: the whole seconds since its last input, from
  `dumpsys power` and the uptime of the device, in one `adb shell` call. `status`, `watch`, and
  `acquire` read it; the discovery of `run` does not. A clause such as
  `--where 'input_age>=3600'` uses it, `status --json` has it in `facts`, and for a resource
  without a lease, the LAST USE column of `status` shows the time of the last input. An output
  without a value that banksman knows gives no fact. With the new kind key `unused_timeout`,
  for example `"3h"`, valid only for the `android-emulator` preset and off by default,
  `banksman reap` ends a running emulator of an allowed AVD when no lease of the AVD exists,
  the emulator has had no input for that time, and banksman started it, or an agent started it
  and that agent process has ended. An emulator whose environment names no agent, such as one
  that a person started outside the session of an agent, an emulator whose agent still runs,
  and an emulator whose input age is not known keep running. The look runs adb, so
  only `banksman reap` makes it, before it takes the lock of the lease store. Under the lock,
  the reaper checks that the AVD still has no lease and that the same emulator runs, records
  that emulator, and ends it under a lease of its own with the new void reason `unused`, as for
  the free timeout. The log records a `reap` with the reason `unused`. The new command
  `banksman admin reap-agent` prints a launchd job that runs `banksman reap` every 5 minutes on
  macOS, or a crontab line on other systems. `banksman admin doctor` compares the saved job with
  what banksman prints, and warns when a kind has `free_timeout` or `unused_timeout` and no job
  is saved, or when launchd has not loaded the job. The lease schema is now 12 for the new void
  reason, and banksman also reads lease files of schema 11. The output schema stays 6.
- An opt-in trace for the operator. With `trace = true` in the new `[log]` table of the
  configuration, every banksman command, and the adb guard for every adb call, adds one line of
  JSON to `~/.local/state/banksman/trace.jsonl`: the arguments, the caller, the exit status, the
  duration, each line that the command printed on standard error, and the steps on the way. The
  steps are what discovery found, which permitted resources matched each part of a request and
  the first clause that each other one did not meet, why the request could not get each resource
  (in use, unreadable, ended after the discovery, unmanaged, paid without `--paid`, accounts, or
  booting), the void checks of the reaper, each hook run with its exit status and the last lines
  of its output, and each decision of the adb guard, also for a call that runs, with the full
  command line. The process that continues the start of `acquire --no-wait` writes a line of its
  own, which is the only place where the error of such a start is kept. A line has schema 1 of
  its own. The trace is off by default, because it keeps full adb command lines and the purposes
  of other agents: the file has mode `0600`, no command reads it, and `banksman admin doctor`
  warns while it is on. A trace that cannot be written does not fail a command or refuse an adb
  call. While the trace is on, a hook writes to a pipe of which banksman keeps only the last
  4 KiB, and a small process reads and discards what a program that the hook leaves running
  writes there, so that output fills no file and the program gets no SIGPIPE. The lease schema
  and the output schema do not change.
- [docs/PROJECTS.md](docs/PROJECTS.md): how a project uses banksman. A POSIX `sh` helper that
  a project copies into its repository and that does nothing without banksman, a stub of
  `banksman` for the tests of the project's scripts, deny rules for Claude Code and Codex
  that refuse `banksman admin`, the guide for agents, and an example of the test accounts of
  a server as a kind. Section 15 of the design has an example configuration for an Android
  project.
- Design document ([docs/DESIGN.md](docs/DESIGN.md)), recorded decisions
  ([DECISIONS.md](DECISIONS.md)), security policy and threat model
  ([SECURITY.md](SECURITY.md)), and contribution guide.
- The adb guard for Gradle. The Android Gradle plugin talks to the adb server itself, so
  its tasks that install on a device, remove from it, or run tests on it never pass through
  the adb wrapper, and without `ANDROID_SERIAL` they act on every device of the machine.
  `banksman admin gradle-guard` prints a Gradle init script that the operator saves in
  `~/.gradle/init.d/`, and `banksman admin gradle-guard --part` prints the part that it
  applies on Gradle 7.4 and later, saved in `~/.gradle/banksman/`. Before such a build runs
  its first task, also when Gradle reuses the configuration cache, and again right before
  each device task, the part runs `banksman guard gradle` with the paths of those tasks,
  and the guard decides for each device that the build acts on, the `--serial` option of
  the connected tests, the serials in `ANDROID_SERIAL`, or every online device that adb
  lists, as it decides for an adb call. A refusal fails the build before any task runs,
  and the log and `held` show it with the words `gradle install`, `uninstall`, and
  `connectedAndroidTest`, never the task names. The environment of such a call is the
  environment of the client of the build, so the agent that the pid variable names counts
  also for a Gradle daemon that is older than the agent, and a lease is the caller's only
  through that agent, its session, or `BANKSMAN_LEASE`. Without `banksman` on the `PATH`,
  without the part, or with a banksman that cannot start, a build runs and says that its
  device tasks are not checked.
  `banksman admin doctor` checks the two files, and the guide for agents says to run such
  tasks under `banksman run` or with `ANDROID_SERIAL`.
- Releases on PyPI. A tag `vX.Y.Z` starts a workflow that runs the tests, builds and checks
  the sdist and the wheel, publishes them with trusted publishing, and creates the GitHub
  release with the notes of this file. [CONTRIBUTING.md](CONTRIBUTING.md) has the steps.

### Fixed

- `banksman run` now reliably stops the command on Ctrl-C after the command was stopped with
  Ctrl-Z and continued with `fg`. The terminal sends the signal to the whole foreground
  process group, but a group member can miss a group signal that the group leader receives, so
  under CPU load on macOS the leader got the next Ctrl-C and the command did not. The leader
  program now forwards each terminal signal (SIGHUP, SIGINT, SIGQUIT, SIGTERM) that it receives
  to the command, so the signal always reaches it.
- `banksman run --lease` and `run --holding` now accept `--paid`, run the command, and say on
  standard error that `--paid` is not needed, because their leases are held already and need no
  new acknowledgement. Before, `run --paid --holding` failed with "run --paid needs --where",
  although the guide for agents says to write `--paid` right after `run`. The guide now also
  says that only `acquire` and `run --where` need it.
- The guide for agents now names every key of the grant, the prefix of the keys with `--as`,
  the placeholders and variables of `banksman run`, and the value `banksman-serial-unknown` of
  `ANDROID_SERIAL` under several devices. It also says that `PREVIOUS=self` counts every agent
  in the worktree, also the other subagents of a session, so `self` says nothing about what a
  sibling subagent did on the device.
- Agents no longer see instructions for the operator. Every command reaps first, so a build
  that released its build slot printed the quarantine of another holder's lease into the log
  of an agent, with its pid and `banksman admin release --force`. The notice now goes in full
  only to a person: standard error is a terminal, and no agent process is above the caller.
  Every other caller, such as an agent, a Gradle build, or a scheduled job, gets nothing about
  the lease of another holder, and one line without a pid and without a command about its own.
  The log now also records why a take-back failed. The notes of `status` and `acquire` and the
  messages of a remote kind without a catalogue no longer name `banksman admin`, for any
  caller; `banksman admin doctor` gives the command that fetches the catalogue. The guide for
  agents says to tell the user when only the operator can do something. The lease schema and
  the output schema do not change.
- Each background session of Claude Code is now its own holder. Claude Code gives the process
  of a background session a title, such as `claude bg-spare`, which the process list shows in
  place of the program, so the walk up the process tree passed the session and stopped at the
  service above it, the plain `claude` program that hosts every background session of the user.
  Every background session was one holder: sessions with the same holding label shared a
  device, `release --all` in one session released the leases of the others, the adb guard could
  not tell them apart, and the leases ended only with the service. In the walk, the process that
  `CLAUDE_PID` names now counts as an agent, and the nearest agent wins, so a command of the
  session gets the session. A program whose name is the agent's name, a space, and more text now
  counts as that agent for the process that the variable names, also for a command that has
  left the process tree of its agent and for an emulator that the session started. The lease
  schema and the output schema do not change.

- A foldable is no longer a tablet. The `android-emulator` preset gave a foldable AVD, such as
  the 7.6in Foldable of the AVD manager, the form `tablet`, because unfolded it is as wide as a
  tablet, so `--where form=tablet` could get a foldable in its folded posture. `form` now has
  the value `foldable`: for an AVD with a hinge (`hw.sensor.hinge=yes`), and for a model of a
  remote kind whose name has `Fold` or `Flip`. An AVD of the Resizable profile of the AVD
  manager has a hinge too, so it is `foldable` as well, and no longer `phone`. `form=phone` and
  `form=tablet` never get a foldable, and `form=foldable` asks for one. The preset of physical
  devices does not detect a hinge yet. The guide for agents names the values of `form`. The
  output schema does not change.
- `banksman admin discover` is readable in a terminal. It shows one table for each kind, with
  columns for the form, the API level, the image, the model, and the number of accounts, and
  it leaves out the facts that repeat the name, so a row is about 100 columns instead of more
  than 200; `--json` still shows every fact. The summary wraps between names, and gives one
  line for a group of names instead of one line for each: the instances whose accounts are not
  known, the accounts that are signed in on the same instances, and the allowed instances that
  are not offered now. That last line no longer says "not found" for a device that is
  connected but not authorized. The warning about a selected name outside the preselect
  patterns now comes only for a name that the run selects, with `--all` or by hand, and only
  when its kind, or `[accounts]`, has patterns, so a name that was allowed before, or an
  account on a machine without account patterns, gives no warning. A new warning says when
  an account that agents may not use is signed in on an instance that they may use.
- The reap job of `banksman admin reap-agent` now also runs when launchd loads it
  (`RunAtLoad`), so the operator sees it work at once instead of after the first 5 minutes.
  `banksman admin doctor` asks to save the job again, because it differs from the printed one.
- A device that adb reaches over Wi-Fi is the same device as over USB. The `android-device`
  preset named a device by its adb serial, so a tablet over Wi-Fi after `adb pair`, with a
  serial such as `adb-R5CR1234ABC-aYi6h4._adb-tls-connect._tcp`, was a new device that the
  inventory did not allow, and the allowed `R5CR1234ABC` was not present. A name over Wi-Fi
  that the operator allowed was a second resource of the same device, which two holders could
  lease while it was also connected over USB. The preset now names a device by its serial
  number, the property `ro.serialno`, which adb uses as the serial over USB, so a device over
  USB and over Wi-Fi is one instance, and its serial is the one over USB while it has one. A
  connection over the network whose serial number cannot be read is not offered. The adb guard
  also finds the lease of a device by the serial number in its serial over Wi-Fi. A name over
  Wi-Fi in the inventory is no longer discovered. Release the leases of such a name before the
  upgrade, and then remove it from the inventory: after the upgrade, a lease of it does not keep
  another holder from a lease of the same device under its serial number. The lease schema and
  the output schema do not change.
- A guard event of a physical device without a lease names the device as the inventory does.
  Its resource was the serial, without a kind, so the calls of a tablet over Wi-Fi, with a
  serial such as `adb-R5CR1234ABC-aYi6h4._adb-tls-connect._tcp`, had a resource of their own
  for each such serial, and never one with its calls over USB. When the inventory lists the
  serial number, allowed or refused, the resource is now `R5CR1234ABC` and the kind is the kind
  that lists it, also over USB. `banksman log --count` and `banksman held` also no longer
  group the events by serial, so one device is one line, and the line shows every serial of
  its calls. The JSON of a group has them in the new field `serials`, and `serial` is the serial
  of its last event. The events that are in the log already do not change. The output schema
  does not change.
- A new agent process of a session continues the holdings of the earlier one. An app can run a
  session in a new agent process at any time, for example between two messages of the user, and
  banksman tied each holding to the agent process. So the new process had no holding: the adb
  guard refused its calls on its own devices, `acquire --holding` with its label waited, and
  `release --holding` found nothing, until the grace period voided the leases. A held lease is
  now also the caller's when it has the agent and the session of the caller's agent process,
  and its owner process has ended. `acquire --holding` then prints `KEPT=true`, and it, `touch`,
  `wait`, and `run` with the label record the new agent process in every lease of the holding.
  A lease whose owner process still runs, such as the lease of `banksman run --where` or a
  build slot, stays with that process. With `--owner-pid`, the pid alone counts, as before.
  The adb guard checks the boot id for a holding that the caller has through its session alone,
  so a session that resumes after a restart of the machine cannot use a lease of the earlier
  boot before a banksman command reaps it.
  banksman now also reads `CODEX_SESSION_ID`, the session of Codex, so `whoami`, `status`, and
  the log show it. The lease schema and the output schema do not change.
- The guide for agents now says to put the minimum API level of the project in every request,
  for example `--where 'api>=28'`. The operator allows the emulators for every project on the
  machine, and a request without the clause can get an emulator below that level. The design
  and [docs/PROJECTS.md](docs/PROJECTS.md) now also say that the needs of one project belong in
  its requests, not in the inventory or the `preselect` patterns: an operator who refused the
  emulators below the level of one project refused them to every other project too.
- The guide for agents now says that a lease that nobody uses for 20 minutes, by default, ends,
  and how to keep it, and that an unused timeout of the operator can end an emulator that an
  agent started outside banksman. Its rule for `--no-wait` now names the case that banksman
  refuses. [docs/PROJECTS.md](docs/PROJECTS.md) now says that `banksman_acquire` takes no
  `--holding`, because the helper adds `--lease` under `banksman run`, and that a script takes
  its label from its caller. The stub for tests no longer passes the `BANKSMAN_HANDLE` of its
  caller to the command, as `banksman run` does not.

[Unreleased]: https://github.com/Twinsen81/banksman/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/Twinsen81/banksman/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Twinsen81/banksman/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Twinsen81/banksman/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Twinsen81/banksman/releases/tag/v0.1.0
