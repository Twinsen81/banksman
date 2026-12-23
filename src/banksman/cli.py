"""Command-line entry point."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import select
import shutil
import signal
import sys
import textwrap
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import NoReturn

from banksman import (
    LEASE_SCHEMA,
    OUTPUT_SCHEMA,
    __version__,
    android,
    console,
    doctor,
    emulator,
    fencing,
    guard,
    hooks,
    job,
    printed,
    remote,
    trace,
)
from banksman.assign import MAX_ACCOUNTS, MAX_PARTS
from banksman.config import (
    ANDROID_DEVICE,
    ANDROID_EMULATOR,
    ANDROID_REMOTE,
    SKIP,
    STARTED,
    Config,
    Kind,
    load_config,
    parse_duration,
)
from banksman.discovery import (
    ENDS,
    HANDLE,
    KIND,
    PAID,
    FactValue,
    Found,
    Instance,
    accounts_of,
    discover,
    note_text,
    serial_now,
    serials_seen,
)
from banksman.errors import BanksmanError
from banksman.history import EVENTS, GUARD, Event, History, LogError
from banksman.identity import agent_session, find_agent, find_holder, session_of
from banksman.inventory import (
    ADDRESS_RULE,
    PATTERN_RULE,
    TAG_RULE,
    Decisions,
    HiddenNames,
    Inventory,
    add_tags,
    decide,
    default_inventory_path,
    load_inventory,
    matches,
    preselected,
    remove_tags,
    save_inventory,
    valid_address,
    valid_pattern,
    valid_tag,
)
from banksman.lease import (
    BOOTING,
    LABEL,
    MAX_EMULATORS,
    QUARANTINED,
    READY,
    RELEASED_END,
    UNUSED,
    VOID_REASONS,
    Lease,
    SerialSeen,
    Session,
    User,
)
from banksman.request import (
    PART_NAME,
    Candidate,
    Clause,
    Part,
    check_kinds,
    parse_clause,
    search,
)
from banksman.run import Outcome
from banksman.run import run as run_command
from banksman.sanitize import clean
from banksman.store import (
    Busy,
    Choice,
    FindUnused,
    Full,
    Granted,
    Hooked,
    Limit,
    Need,
    NotHeld,
    Outdated,
    Reaped,
    Record,
    Stopping,
    Store,
    TakeBack,
    Unused,
    Warn,
    default_log_path,
    default_state_dir,
    satisfiable,
    within,
)
from banksman.system import Machine, Process, System

VERSION_LINE = (
    f"banksman {__version__} (output schema {OUTPUT_SCHEMA}, lease schema {LEASE_SCHEMA})"
)
# A script that gets this exit status has lost its lease, and must stop using the resource.
EXIT_LOST = 3
# Every resource that matches is in use, also after the wait. A caller can treat this as a busy
# machine, not as a failure of its own work.
EXIT_BUSY = 4
# The values of PREVIOUS: the instance is as the caller's worktree left it, as far as banksman
# knows, or it is not.
SELF = "self"
OTHER = "other"
# How often a waiting acquire looks again. Each look runs discovery, for example adb.
POLL_SECONDS = 5.0
# How often watch shows the table again by default. Each refresh also runs discovery.
WATCH_SECONDS = 5


def _build_parser() -> argparse.ArgumentParser:
    # Abbreviated flags are refused, so a permission rule that matches a flag in an agent's
    # command text always sees the flag's full name.
    parser = argparse.ArgumentParser(
        prog="banksman",
        description="Lease shared devices and emulators to parallel coding agents.",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=VERSION_LINE)
    commands = parser.add_subparsers(dest="command", metavar="<command>")

    version = commands.add_parser(
        "version", help="print the version and the schema version", allow_abbrev=False
    )
    version.add_argument("--json", action="store_true", help="print JSON")

    status = commands.add_parser(
        "status",
        help="show every resource, who holds it, and when it can be free",
        allow_abbrev=False,
    )
    status.add_argument("--json", action="store_true", help="print JSON")
    _verbose_argument(status)

    watch = commands.add_parser(
        "watch", help="show the table of status again and again", allow_abbrev=False
    )
    watch.add_argument(
        "--interval",
        type=_interval,
        default=WATCH_SECONDS,
        metavar="DURATION",
        help=f"how often to show it again, such as 10s; by default {WATCH_SECONDS}s",
    )

    log = commands.add_parser(
        "log",
        help="show the history of acquire, release, void, reap, and quarantine events, and of"
        " the adb calls that the adb guard refused or warned about",
        allow_abbrev=False,
    )
    log.add_argument(
        "--since",
        type=_since,
        metavar="TIME",
        help="only events from this time on: a duration back from now, such as 3h, or a local"
        " date and time, such as 2026-10-02T03:00",
    )
    log.add_argument("--resource", help="only the events of this resource")
    log.add_argument("--event", choices=EVENTS, help="only the events of this kind")
    log.add_argument(
        "--count",
        action="store_true",
        help="count the events by event, device, worktree, and agent instead of listing them;"
        " with --event guard, it shows which flows still bypass banksman",
    )
    log.add_argument("--json", action="store_true", help="print JSON")
    _verbose_argument(log)

    whoami = commands.add_parser(
        "whoami",
        help="show the holder that banksman would record for a lease taken from here",
        allow_abbrev=False,
    )
    whoami.add_argument("--json", action="store_true", help="print JSON")

    held = commands.add_parser(
        "held",
        help="list the held leases of this agent process, with their labels and lease ids, and"
        " its adb calls that the adb guard refused or warned about in the last 15 minutes",
        allow_abbrev=False,
    )
    held.add_argument(
        "--owner-pid", type=_pid, help="the owner process; by default the agent process"
    )
    held.add_argument("--json", action="store_true", help="print JSON")

    commands.add_parser(
        "agent-guide",
        help="print the guide for agents, in the format of a skill; agents may run it, and the"
        " operator can save it as a skill",
        allow_abbrev=False,
    )

    reap = commands.add_parser(
        "reap", help="take back the resources of void leases now", allow_abbrev=False
    )
    reap.add_argument("--json", action="store_true", help="print JSON")

    acquire = commands.add_parser(
        "acquire",
        help="lease permitted resources that match the request, and print them as KEY=value",
        allow_abbrev=False,
    )
    acquire.set_defaults(parts=None)
    acquire.add_argument(
        "--as",
        action=_PartAction,
        type=_part_name,
        metavar="NAME",
        help="start a part of the request: one more resource that the run needs at the same"
        " time, such as --as phone; the --where and --accounts after it belong to this part",
    )
    acquire.add_argument(
        "--where",
        action=_WhereAction,
        type=_clause,
        metavar="CLAUSE",
        help="a property that the resource must have, such as form=tablet or 'api>=33'; repeat"
        " it for more",
    )
    acquire.add_argument(
        "--accounts",
        action=_AccountsAction,
        type=_account_count,
        metavar="N",
        help="also lease N allowed accounts that are signed in on the resource, such as 1",
    )
    acquire.add_argument(
        "--for",
        dest="purpose",
        metavar="TEXT",
        help="why the resource is needed; people and other agents read it",
    )
    acquire.add_argument(
        "--expect",
        type=_duration,
        metavar="DURATION",
        help="how long the resource is needed, such as 20m; only a hint for others",
    )
    acquire.add_argument(
        "--wait",
        type=_duration,
        default=0,
        metavar="DURATION",
        help="how long to wait while every matching resource is in use, such as 15m",
    )
    acquire.add_argument(
        "--lease",
        metavar="ID",
        help="the id of a lease to keep: its resource is chosen first if it still matches",
    )
    _holding_argument(
        acquire,
        "a label for the holding: keep the holding of this agent process with this label, as"
        " with --lease, or start a holding with it",
    )
    _paid_argument(acquire, "")
    _start_argument(acquire, "")
    acquire.add_argument(
        "--no-wait",
        action="store_true",
        help="with --start: print the grant at once, with the lease booting, and continue the"
        " start in a banksman process of its own; banksman wait waits until it is ready",
    )
    acquire.add_argument("--issue", help="the issue id; by default it comes from the branch name")
    acquire.add_argument(
        "--owner-pid",
        type=_pid,
        help="the process whose end frees the lease; by default the agent process",
    )
    acquire.add_argument("--json", action="store_true", help="print JSON")

    wait_command = commands.add_parser(
        "wait",
        help="wait until every lease of a holding is ready, for example after acquire --start"
        " --no-wait",
        allow_abbrev=False,
    )
    wait_command.add_argument("--lease", metavar="ID", help="the id of a lease of the holding")
    _holding_argument(
        wait_command, "instead of --lease: the label of a holding of this agent process"
    )
    wait_command.add_argument(
        "--wait",
        type=_duration,
        default=0,
        metavar="DURATION",
        help="how long to wait while a lease of the holding is booting, such as 5m",
    )
    wait_command.add_argument(
        "--owner-pid", type=_pid, help="the owner process; by default the agent process"
    )
    wait_command.add_argument("--json", action="store_true", help="print JSON")

    touch = commands.add_parser(
        "touch",
        help="touch the leases of a holding, and record this agent process as their owner process",
        allow_abbrev=False,
    )
    touch.add_argument("--lease", metavar="ID", help="the id of the lease, from acquire")
    _holding_argument(touch, "instead of --lease: the label of a holding of this agent process")
    touch.add_argument("--resource", help="a resource of the lease, to check that it is held")
    touch.add_argument(
        "--expect",
        type=_duration,
        metavar="DURATION",
        help="how long the resource is still needed, such as 20m; only a hint for others",
    )
    touch.add_argument(
        "--owner-pid", type=_pid, help="the owner process; by default the agent process"
    )

    give_back = commands.add_parser(
        "release",
        help="give back the resources of a lease, or every lease of this agent process",
        allow_abbrev=False,
    )
    give_back.add_argument(
        "--lease", metavar="ID", help="the id of the lease: gives back all its resources"
    )
    _holding_argument(
        give_back,
        "instead of --lease: the label of a holding of this agent process; gives back all its"
        " resources",
    )
    give_back.add_argument(
        "--resource", help="with --lease or --holding: give back only this resource"
    )
    give_back.add_argument(
        "--all",
        action="store_true",
        help="every lease whose owner process is this agent process",
    )
    give_back.add_argument(
        "--owner-pid",
        type=_pid,
        help="with --all or --holding: the owner process; by default the agent process",
    )
    give_back.add_argument(
        "--end",
        action="store_true",
        help="also end each instance that banksman started, such as an emulator or the"
        " reservation of a remote device, after the scripts of its lease; banksman never ends an"
        " instance that it did not start",
    )

    enter = commands.add_parser(
        "enter",
        help="check a lease, touch it, and register a script as a user of the resource",
        allow_abbrev=False,
    )
    _lease_arguments(enter)
    enter.add_argument("--pid", type=_pid, required=True, help="the process of the script")
    enter.add_argument(
        "--pgid", type=_pid, help="a process group that the script created for its work"
    )

    check = commands.add_parser(
        "check",
        help="touch a lease and exit 0 while it is yours; exit 3 when it is lost",
        allow_abbrev=False,
    )
    _lease_arguments(check)

    leave = commands.add_parser(
        "leave", help="remove the record of a script from a lease", allow_abbrev=False
    )
    _lease_arguments(leave)
    leave.add_argument("--pid", type=_pid, required=True, help="the process of the script")

    run = commands.add_parser(
        "run",
        help="run a command in a process group of its own under a lease, and stop the group when"
        " the lease is lost",
        allow_abbrev=False,
    )
    run.set_defaults(parts=None)
    run.add_argument(
        "--lease", metavar="ID", help="the id of a lease that the caller holds, from acquire"
    )
    _holding_argument(
        run, "instead of --lease: the label of a holding of this agent process, from acquire"
    )
    run.add_argument(
        "--resource",
        action="append",
        help="with --lease: the leased resource; with --holding: a resource of the holding,"
        " repeat it for more; by default the command runs under every lease of the holding",
    )
    run.add_argument(
        "--where",
        action=_WhereAction,
        type=_clause,
        metavar="CLAUSE",
        help="instead of --lease: lease a resource that matches for the command, and give it"
        " back after the command; repeat it for more",
    )
    run.add_argument(
        "--accounts",
        action=_AccountsAction,
        type=_account_count,
        metavar="N",
        help="with --where: also lease N allowed accounts that are signed in on the resource",
    )
    run.add_argument(
        "--for",
        dest="purpose",
        metavar="TEXT",
        help="with --where: why the resource is needed; people and other agents read it",
    )
    run.add_argument(
        "--expect",
        type=_duration,
        metavar="DURATION",
        help="with --where: how long the resource is needed, such as 20m; only a hint for others",
    )
    run.add_argument(
        "--wait",
        type=_duration,
        metavar="DURATION",
        help="with --where: how long to wait while every matching resource is in use",
    )
    run.add_argument(
        "--issue", help="with --where: the issue id; by default it comes from the branch name"
    )
    run.add_argument(
        "--owner-pid",
        type=_pid,
        help="with --where: the process whose end frees the lease, by default this run; with"
        " --holding: the owner process of the holding, by default the agent process",
    )
    _paid_argument(
        run,
        "with --where: ",
        "; --lease and --holding need none, because their leases are held already",
    )
    _start_argument(run, "with --where: ")
    run.add_argument(
        "command_line",
        nargs=argparse.REMAINDER,
        metavar="-- COMMAND",
        help="the command and its arguments, after --",
    )

    guard_command = commands.add_parser(
        "guard",
        help="check an adb call against the leases, and print the adb to run; the wrapper that"
        " admin adb-shim prints runs it. With gradle, check the device tasks of a build; the"
        " Gradle script that admin gradle-guard prints runs it",
        allow_abbrev=False,
    )
    # Only for the help: main gives the arguments of guard to the guard as they are, because
    # argparse would read the arguments of adb as its own.
    guard_command.add_argument(
        "tool", choices=[guard.ADB, guard.GRADLE], help="the program that the call runs"
    )
    guard_command.add_argument(
        guard.FALLBACK_OPTION,
        metavar="PATH",
        help="with adb: the adb to run when the configuration names no sdk or cannot be read",
    )
    guard_command.add_argument(
        guard.SERIAL_OPTION,
        action="append",
        metavar="SERIAL",
        help="with gradle: a value of the --serial option of the build, which its connected"
        " tests take before ANDROID_SERIAL; repeat it for each value",
    )
    guard_command.add_argument(
        "arguments",
        nargs=argparse.REMAINDER,
        metavar="-- ARGUMENT",
        help="the arguments of the adb call, or the paths of the device tasks of the build,"
        " after --",
    )

    admin = commands.add_parser("admin", help="commands for the operator", allow_abbrev=False)
    admin_commands = admin.add_subparsers(
        dest="admin_command", metavar="<command>", required=True
    )
    release = admin_commands.add_parser(
        "release",
        help="remove a lease in any state, also a quarantined one",
        allow_abbrev=False,
    )
    release.add_argument(
        "--force",
        action="store_true",
        required=True,
        help="take the resource from its holder; its scripts are not stopped",
    )
    release.add_argument("--resource", required=True, help="the resource")
    discover_command = admin_commands.add_parser(
        "discover",
        help="find the instances of the discovered kinds, and choose which agents may use",
        allow_abbrev=False,
    )
    discover_command.add_argument("--kind", help="discover only this kind")
    discover_command.add_argument(
        "--all",
        action="store_true",
        help="select every instance and account at first, except the ones refused before",
    )
    discover_command.add_argument(
        "--yes",
        action="store_true",
        help="take the selection without questions, and write the inventory",
    )
    discover_command.add_argument(
        "--json", action="store_true", help="print JSON; without --yes, write nothing"
    )
    gradle_init_command = admin_commands.add_parser(
        "gradle-init",
        help="print the optional Gradle init script that makes every build hold a build slot;"
        " save it in ~/.gradle/init.d/",
        allow_abbrev=False,
    )
    gradle_init_command.add_argument(
        "--build-slot",
        action="store_true",
        help="print the build-slot part that the init script applies; save it as"
        " ~/.gradle/banksman/build-slot.gradle",
    )
    admin_commands.add_parser(
        "adb-shim",
        help="print the optional adb wrapper that runs the adb guard; save it as adb in a"
        " directory that is first on the PATH of the agents",
        allow_abbrev=False,
    )
    gradle_guard_command = admin_commands.add_parser(
        "gradle-guard",
        help="print the optional Gradle init script that runs the adb guard for the device tasks"
        " of the Android Gradle plugin, which do not run adb; save it in ~/.gradle/init.d/",
        allow_abbrev=False,
    )
    gradle_guard_command.add_argument(
        "--part",
        action="store_true",
        help="print the part that the init script applies; save it as"
        " ~/.gradle/banksman/gradle-guard.gradle",
    )
    admin_commands.add_parser(
        "reap-agent",
        help="print the optional job that runs banksman reap every 5 minutes: on macOS a launchd"
        f" job, to save as ~/{job.LAUNCH_AGENT} and load with launchctl bootstrap; elsewhere a"
        " crontab line",
        allow_abbrev=False,
    )
    tag_command = admin_commands.add_parser(
        "tag",
        help="give resources a tag, a name that a request asks for with --where tag=<tag>; a tag"
        " gives no access",
        allow_abbrev=False,
    )
    tag_command.add_argument(
        "pairs",
        nargs="+",
        type=_tag_pair,
        metavar="TAG=PATTERN",
        help="the tag, and the name of a resource or a name pattern, for example"
        " s24plus=R5CR1234ABC",
    )
    untag_command = admin_commands.add_parser(
        "untag", help="remove a tag, or one pattern of a tag", allow_abbrev=False
    )
    untag_command.add_argument(
        "removals",
        nargs="+",
        type=_tag_removal,
        metavar="TAG[=PATTERN]",
        help="the tag to remove, or the tag and the one pattern to remove from it",
    )
    doctor_command = admin_commands.add_parser(
        "doctor",
        help="check the install, the configuration, and the files that the operator saved, and"
        " change nothing; exit status 1 when a check fails",
        allow_abbrev=False,
    )
    doctor_command.add_argument("--json", action="store_true", help="print JSON")
    return parser


@dataclass
class _PartArguments:
    name: str | None
    clauses: list[Clause] = field(default_factory=list)
    accounts: int | None = None


def _parts_of(namespace: argparse.Namespace) -> list[_PartArguments]:
    # A list of its own for each parse: a list as the default would be shared.
    if namespace.parts is None:
        namespace.parts = []
    return namespace.parts


def _current_part(namespace: argparse.Namespace) -> _PartArguments:
    parts = _parts_of(namespace)
    if not parts:
        parts.append(_PartArguments(None))
    return parts[-1]


class _PartAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        parts = _parts_of(namespace)
        if parts and parts[0].name is None:
            parser.error("put every --where and --accounts after an --as when the parts have names")
        if any(part.name == values for part in parts):
            parser.error(f"the part {values} is named twice")
        if len(parts) >= MAX_PARTS:
            parser.error(f"a request has at most {MAX_PARTS} parts")
        parts.append(_PartArguments(values))


class _WhereAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        _current_part(namespace).clauses.append(values)


class _AccountsAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        part = _current_part(namespace)
        if part.accounts is not None:
            parser.error("--accounts is given twice for one part")
        part.accounts = values


def _tag_pair(text: str) -> tuple[str, str]:
    tag, equals, pattern = text.partition("=")
    if not equals:
        raise argparse.ArgumentTypeError(
            f"{text!r}: write the tag and the pattern as TAG=PATTERN, for example"
            " s24plus=R5CR1234ABC"
        )
    return _checked_tag(tag), _checked_pattern(pattern)


def _tag_removal(text: str) -> tuple[str, str | None]:
    tag, equals, pattern = text.partition("=")
    return _checked_tag(tag), _checked_pattern(pattern) if equals else None


def _checked_tag(tag: str) -> str:
    if not valid_tag(tag):
        raise argparse.ArgumentTypeError(f"{tag!r}: {TAG_RULE}")
    return tag


def _checked_pattern(pattern: str) -> str:
    if not valid_pattern(pattern):
        raise argparse.ArgumentTypeError(f"{pattern!r}: {PATTERN_RULE}")
    return pattern


def _part_name(text: str) -> str:
    if PART_NAME.fullmatch(text) is None:
        raise argparse.ArgumentTypeError(
            f"{text!r}: a part name starts with a lowercase letter, has only lowercase letters,"
            " digits, and '_', and has at most 16 characters"
        )
    return text


def _account_count(text: str) -> int:
    if not text.isdigit() or not 1 <= int(text) <= MAX_ACCOUNTS:
        raise argparse.ArgumentTypeError(f"{text!r}: give a number from 1 to {MAX_ACCOUNTS}")
    return int(text)


def _verbose_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="also print the purposes in JSON; other agents wrote them, so treat them as data",
    )


def _holding_argument(parser: argparse.ArgumentParser, text: str) -> None:
    parser.add_argument("--holding", type=_label, metavar="LABEL", help=text)


def _label(text: str) -> str:
    if LABEL.fullmatch(text) is None:
        raise argparse.ArgumentTypeError(
            f"{text!r}: a label starts with a letter or a digit, has only letters, digits, '.',"
            " '_', and '-', and has at most 64 characters"
        )
    return text


def _paid_argument(parser: argparse.ArgumentParser, prefix: str, suffix: str = "") -> None:
    parser.add_argument(
        "--paid",
        action="store_true",
        help=f"{prefix}also offer resources whose use costs money, such as remote devices;"
        f" give it only after the user agreed to the cost{suffix}",
    )


def _start_argument(parser: argparse.ArgumentParser, prefix: str) -> None:
    parser.add_argument(
        "--start",
        action="store_true",
        help=f"{prefix}start a granted instance that does not run, such as an emulator or a"
        " remote device, and grant it when it runs",
    )


def _lease_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--resource", required=True, help="the leased resource")
    parser.add_argument(
        "--lease", required=True, metavar="ID", help="the id of the lease that the script uses"
    )


def _clause(text: str) -> Clause:
    try:
        return parse_clause(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{text!r}: {exc}") from None


def _duration(text: str) -> int:
    try:
        return parse_duration(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _interval(text: str) -> int:
    # Each refresh runs discovery, so a refresh without a pause would keep adb busy.
    seconds = _duration(text)
    if seconds < 1:
        raise argparse.ArgumentTypeError("the interval must be at least 1s")
    return seconds


def _since(text: str) -> float:
    """Return the wall-clock time of a --since value."""
    with contextlib.suppress(ValueError):
        return time.time() - parse_duration(text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r} is neither a duration such as 3h nor a date and time such as"
            " 2026-10-02T03:00"
        ) from None
    # A time without a zone is local time, as the table of log shows it.
    return (moment if moment.tzinfo is not None else moment.astimezone()).timestamp()


def _pid(text: str) -> int:
    # 0 and negative numbers name groups of processes in kill(2), never one process.
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"not a process id: {text!r}")
    return int(text)


def _print_json(payload: dict[str, object]) -> None:
    json.dump(payload, sys.stdout, indent=2)
    sys.stdout.write("\n")


def _print_table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    print(console.table(header, rows))


@dataclass(frozen=True)
class _Caller:
    # An agent process is above the caller, or the caller's environment names one.
    agent: bool
    # The processes whose leases are the caller's, by pid and start time: the caller, its
    # ancestors, and its agent process.
    processes: frozenset[tuple[int, str]]
    # The session of the agent process, which continues the leases of the session whose owner
    # process has ended.
    session: Session | None = None
    # The start time of each process that runs.
    running: Mapping[int, str] = field(default_factory=dict)


def _caller_of(
    table: Mapping[int, Process], agents: Sequence[str], pid: int, env: Mapping[str, str]
) -> _Caller:
    agent, name = find_agent(table, agents, pid, env)
    pids = [pid, *fencing.ancestors(table, pid), *([] if agent is None else [agent])]
    return _Caller(
        agent is not None,
        frozenset((each, table[each].started) for each in pids if each in table),
        session_of(name, env),
        {each: process.started for each, process in table.items()},
    )


class _Audience:
    """Who reads the notices that a command prints on standard error about the leases.

    Any command can reap the leases of other holders. A notice for the operator, such as the
    command that releases a quarantine, goes only to a person. An agent reads such a command as
    its next step, and a build or a scheduled job has no reader. So everyone else gets only a
    short line about a lease of their own, and the log keeps every fact.
    """

    def __init__(self, agents: Sequence[str]) -> None:
        self._agents = agents
        self._caller: _Caller | None = None

    def _find(self) -> _Caller:
        # Only when there is something to tell: it reads the process list.
        if self._caller is None:
            try:
                table = Machine().process_table()
            except (BanksmanError, OSError):
                # Nothing about any lease, rather than a command for the operator to an agent.
                self._caller = _Caller(True, frozenset())
            else:
                self._caller = _caller_of(table, self._agents, os.getpid(), os.environ)
        return self._caller

    def person(self) -> bool:
        """Whether a person reads standard error: it is a terminal, and no agent process is
        above the caller. A Gradle daemon can be older than the agent that uses it now, so
        banksman does not find that agent; but the daemon reads the output of banksman through
        a pipe."""
        return _stderr_is_terminal() and not self._find().agent

    def owns(self, lease: Lease) -> bool:
        caller = self._find()
        return (lease.owner_pid, lease.owner_started) in caller.processes or (
            caller.session is not None and caller.session.continues(lease, caller.running)
        )


def _stderr_is_terminal() -> bool:
    return sys.stderr.isatty()


def _open_store(
    config: Config, audience: _Audience, idle: Sequence[tuple[Kind, emulator.Idle]] = ()
) -> Store:
    machine = Machine()
    return Store(
        default_state_dir(),
        machine,
        take_back=_take_back(config, audience),
        stopping=_stopping(config),
        record=_recorder(),
        unused=_unused(config, machine, idle),
        hooked=_hooked(config),
        warn=_warn_once(),
    )


def _recorder() -> Record:
    warned = False

    def record(event: Event) -> None:
        # The change to the lease is already written, so a log that cannot be written must not
        # fail the command. The operator sees why the event is missing.
        nonlocal warned
        try:
            History(default_log_path()).append(event)
        except (BanksmanError, OSError) as exc:
            if not warned:
                reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else exc
                print(
                    clean(f"banksman: warning: an event is not in the log: {reason}"),
                    file=sys.stderr,
                )
                warned = True

    return record


def _warn_once() -> Warn:
    warned = False

    def warn(text: str) -> None:
        nonlocal warned
        if not warned:
            _warn(f"warning: {text}")
            warned = True

    return warn


def _hooked(config: Config) -> Hooked:
    # Read from the current configuration, as the take-back itself.
    def hooked(lease: Lease) -> bool:
        kind = config.kinds.get(lease.kind)
        return kind is not None and kind.on_void is not None

    return hooked


def _take_back(config: Config, audience: _Audience) -> TakeBack:
    def take_back(lease: Lease) -> str | None:
        failure = _failed_take_back(config, lease)
        if failure is not None and audience.person():
            print(clean(f"banksman: cannot take back {lease.resource}: {failure}"), file=sys.stderr)
        return failure

    return take_back


def _failed_take_back(config: Config, lease: Lease) -> str | None:
    """Take back the instance of a void lease. Return why that cannot be confirmed, or None."""
    kind = config.kinds.get(lease.kind)
    if lease.void_reason == RELEASED_END and _released_as_it_is(config, lease):
        return None
    # banksman ends only an instance that it started, and a hook of the kind runs after that.
    failure = None
    if kind is not None and kind.preset == ANDROID_REMOTE and lease.handle is not None:
        failure = remote.take_back(kind, config.android, lease.resource, lease.handle)
    elif kind is not None and kind.preset == ANDROID_EMULATOR:
        failure = emulator.take_back(kind, lease.resource, unused=lease.void_reason == UNUSED)
    if failure is not None:
        return failure
    if kind is not None and kind.on_void is not None:
        # The hook can end the instance by its serial. The serial in the lease can be old, and
        # an emulator takes the lowest free port, so another instance can have it now.
        lease = replace(lease, serial=_serial_found(config, kind, lease))
    return hooks.take_back(config.kinds, lease)


def _released_as_it_is(config: Config, lease: Lease) -> bool:
    """Whether the holder asked for the end of an instance that banksman did not start after
    all, so that the take-back gives it back as a release does, without the hook of its kind.

    That happens when the release came while another acquire still started or reset the
    instance. The end of the lease still counts as one that ran the hook, which only makes
    PREVIOUS other.
    """
    try:
        kept = _not_started(config, lease)
    except BanksmanError:
        # The take-back reads the records again, says why it cannot, and quarantines the lease.
        return False
    if kept is not None:
        _adopt(config, [lease])
    return kept is not None


def _unused(
    config: Config, system: System, idle: Sequence[tuple[Kind, emulator.Idle]] = ()
) -> FindUnused:
    """Find the free instances that the reaper ends: the emulators after the free timeout of
    their kind, and of `idle`, the emulators that `_idle_emulators` found before the lock, those
    that still have no lease and still run."""

    # Read from the current configuration, as the on_void hook: when the operator turns the free
    # timeout off, it is off at once.
    def unused(leased: frozenset[str], now: float) -> list[Unused]:
        found = []
        for kind in config.kinds.values():
            if kind.preset != ANDROID_EMULATOR or kind.free_timeout is None:
                continue
            # A record that cannot be read ends nothing, and status shows why in a note. It must
            # not fail the command, which can be any command of any caller.
            with contextlib.suppress(BanksmanError, OSError):
                found.extend(
                    Unused(entry.resource, kind.name, entry.serial)
                    for entry in emulator.unused(kind, leased, now, system)
                )
        chosen = {each.resource for each in found}
        for kind, entry in idle:
            if entry.resource in leased or entry.resource in chosen:
                continue
            with contextlib.suppress(BanksmanError, OSError):
                if emulator.ending(kind, entry, system):
                    found.append(Unused(entry.resource, kind.name, entry.serial, UNUSED))
        return found

    return unused


def _limit(config: Config, system: System) -> Limit | None:
    """Return the limit of the operator for the emulators that may run, or None."""
    most = config.android.max_emulators
    if most is None:
        return None
    kinds = [kind for kind in config.kinds.values() if kind.preset == ANDROID_EMULATOR]

    def spare(leased: frozenset[str], now: float) -> list[Unused]:
        return [
            Unused(entry.resource, kind.name, entry.serial, MAX_EMULATORS)
            for kind, entry in emulator.spare(kinds, leased, now, system)
        ]

    return Limit(
        most,
        frozenset(kind.name for kind in kinds),
        lambda: emulator.running(system),
        spare,
    )


def _idle_emulators(config: Config) -> list[tuple[Kind, emulator.Idle]]:
    """Find the emulators that the unused timeout of their kind ends, before the reap takes the
    lock of the lease store. Only allowed AVDs count, as for a request."""
    kinds = [
        kind
        for kind in config.kinds.values()
        if kind.preset == ANDROID_EMULATOR and kind.unused_timeout is not None
    ]
    if not kinds:
        return []
    try:
        inventory = load_inventory()
    except BanksmanError:
        # Without the inventory, no AVD is allowed, and status says why.
        return []
    declared = {name: kind.name for kind in config.kinds.values() for name in kind.instances()}
    machine = Machine()
    found: list[tuple[Kind, emulator.Idle]] = []
    for kind in kinds:

        def allowed(name: str, kind: Kind = kind) -> bool:
            # A name that another kind declares has its lease file under that kind.
            return declared.get(name, kind.name) == kind.name and inventory.allows(kind.name, name)

        # As for the free timeout, a look that fails ends nothing, and must not fail the reap.
        with contextlib.suppress(BanksmanError, OSError):
            found.extend(
                (kind, each)
                for each in emulator.idle(
                    kind, config.android, allowed, agents=config.holder.agents, system=machine
                )
            )
    return found


def _serial_found(config: Config, kind: Kind, lease: Lease) -> str | None:
    """Return the serial that discovery finds now for the instance of a lease, or None."""
    seen = serial_now(kind, config, lease.resource, lease.serial, Machine().clock)
    return next((each.serial for each in seen if each.resource == lease.resource), None)


def _stopping(config: Config) -> Stopping:
    # Read from the current configuration, like the on_void hook: when the operator turns
    # stopping off, it is off at once, also for void leases that are not taken back yet.
    def stopping(lease: Lease) -> bool:
        kind = config.kinds.get(lease.kind)
        return kind is not None and kind.stop

    return stopping


def _reaped_store(
    config: Config | None = None, idle: Sequence[tuple[Kind, emulator.Idle]] = ()
) -> tuple[Store, list[Reaped]]:
    """Open the store and reap first, as every command that reads or changes leases does.

    `idle` has the emulators that the unused timeout of their kind ends, when they still have
    no lease (see `_idle_emulators`).
    """
    config = load_config() if config is None else config
    audience = _Audience(config.holder.agents)
    store = _open_store(config, audience, idle)
    reaped = store.reap()
    for item in reaped:
        if item.outcome != QUARANTINED:
            continue
        resource = item.lease.resource
        if audience.person():
            if item.running:
                print(clean(_still_running(item, config)), file=sys.stderr)
            elif item.problem is not None:
                print(clean(f"banksman: quarantined {resource}: {item.problem}"), file=sys.stderr)
            # Otherwise the take-back failed, and it said why.
        elif audience.owns(item.lease):
            print(
                clean(
                    f"banksman: your lease on {resource} is quarantined, because"
                    f" {_quarantined_because(item)}. Only the operator can release it."
                ),
                file=sys.stderr,
            )
    return store, reaped


def _quarantined_because(item: Reaped) -> str:
    if item.running:
        return "its scripts still ran at the drain deadline"
    if item.problem is not None:
        return item.problem
    return "banksman could not take back its instance"


def _still_running(item: Reaped, config: Config) -> str:
    resource = item.lease.resource
    kind = config.kinds.get(item.lease.kind)
    stopping = (
        ""
        if kind is not None and kind.stop
        else f" Stopping is off for kind {item.lease.kind}, so banksman sent them no signal."
    )
    return (
        f"banksman: quarantined {resource}: its scripts still run after the drain timeout:"
        f" {_processes(item.running)}.{stopping} When they have ended, run:"
        f" banksman admin release --force --resource {resource}"
    )


def _processes(users: Sequence[User]) -> str:
    return console.processes_text(users)


def _reaped_json(reaped: Reaped) -> dict[str, object]:
    return {
        "resource": reaped.lease.resource,
        "kind": reaped.lease.kind,
        "owner": reaped.lease.owner,
        "void_reason": reaped.lease.void_reason,
        "outcome": reaped.outcome,
        "running": console.users_json(reaped.running),
    }


def _cmd_version(args: argparse.Namespace) -> int:
    if args.json:
        _print_json(
            {"schema": OUTPUT_SCHEMA, "version": __version__, "lease_schema": LEASE_SCHEMA}
        )
    else:
        print(VERSION_LINE)
    return 0


@dataclass(frozen=True)
class _Status:
    resources: list[console.Resource]
    notes: tuple[str, ...]
    clock: console.Clock
    # The owner processes of the leases that run now, for the time at which a lease is void.
    running: Mapping[int, str]


def _status(config: Config) -> _Status:
    store, _ = _reaped_store(config)
    # Discovery finds the free resources and their facts. It runs before the leases are read,
    # because it can take seconds. What it finds about serials goes into the leases first.
    inventory = load_inventory()
    found = search(config, inventory, [Part()], clock=store.system.clock)
    store.observe(found.serials)
    resources = console.resources(
        store.snapshot(), found, paid=_paid_kinds(config), tags=inventory.tags_of
    )
    machine = store.system
    pids = console.owner_pids(resources)
    return _Status(
        resources,
        found.notes,
        console.Clock(machine.clock(), machine.wall_clock()),
        machine.running(pids) if pids else {},
    )


def _status_text(status: _Status) -> str:
    if not status.resources:
        text = (
            "No resources. The operator declares the kinds in the configuration, and chooses the"
            " instances that agents may use."
        )
    else:
        text = console.table(
            console.STATUS_HEADER,
            console.status_rows(status.resources, status.clock, status.running),
        )
    return "\n".join([text, *(clean(f"note: {note}") for note in status.notes)])


def _cmd_status(args: argparse.Namespace) -> int:
    config = load_config()
    status = _status(config)
    if args.json:
        shown = console.status_json(
            status.resources, status.notes, status.clock, status.running, verbose=args.verbose
        )
        _print_json({"schema": OUTPUT_SCHEMA, **shown})
        return 0
    print(_status_text(status))
    # An agent often runs status when a script failed. The calls are its own, so held shows
    # them, and status only points there; the JSON stays the same for every caller.
    with contextlib.suppress(BanksmanError, OSError):
        owner, agent = find_agent(
            Machine().process_table(), config.holder.agents, os.getpid(), os.environ
        )
        if owner is not None and _guard_calls(
            owner, status.clock.wall, agent_session(agent, os.environ)
        ):
            print(
                "note: the adb guard refused or warned about adb calls of your agent process in"
                f" the last {GUARD_WINDOW // 60} minutes: banksman held shows them"
            )
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    try:
        while True:
            # The configuration is read again on every refresh, as by a waiting acquire, so that
            # the reaper uses the current hooks. An error is shown, and the next refresh tries
            # again, for example after the operator fixed the configuration.
            try:
                text = _status_text(_status(load_config()))
            except (BanksmanError, OSError) as exc:
                text = clean(f"banksman: {exc}")
            if sys.stdout.isatty():
                # This command's own output, so the escape sequence is its own to write.
                sys.stdout.write("\x1b[H\x1b[2J")
            now = time.strftime("%H:%M:%S")
            sys.stdout.write(
                f"{text}\n\n{now}: shown every {console.span(args.interval)}. Press Ctrl-C to"
                " stop.\n"
            )
            sys.stdout.flush()
            _pause(args.interval)
    except KeyboardInterrupt:
        print()
        return 0


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _cmd_log(args: argparse.Namespace) -> int:
    # The reaper first, so that the log also has the leases that became void just now.
    _reaped_store()
    events, skipped = History(default_log_path()).read()
    events = [
        event
        for event in events
        if (args.since is None or event.at >= args.since)
        and (args.resource is None or event.resource == args.resource)
        and (args.event is None or event.event == args.event)
    ]
    grouped = console.groups(events) if args.count else []
    if args.json:
        listed: dict[str, object] = (
            {"counts": [console.count_json(group) for group in grouped]}
            if args.count
            else {"events": [console.event_json(event, verbose=args.verbose) for event in events]}
        )
        _print_json({"schema": OUTPUT_SCHEMA, **listed, "skipped": skipped})
        return 0
    if not events:
        print("No events.")
    elif args.count:
        _print_table(console.COUNT_HEADER, console.count_rows(grouped))
    else:
        _print_table(console.LOG_HEADER, console.log_rows(events))
    if skipped:
        print(f"note: {skipped} lines of the log are not valid events, so they are left out")
    return 0


def _cmd_whoami(args: argparse.Namespace) -> int:
    config = load_config()
    holder = find_holder(Machine().process_table(), config.holder)
    if args.json:
        _print_json(
            {
                "schema": OUTPUT_SCHEMA,
                "owner": holder.owner,
                "owner_pid": holder.owner_pid,
                "agent": holder.agent,
                "issue": holder.issue,
                "session": holder.session,
            }
        )
        return 0
    agent = (
        "none: only a touch keeps a lease, and the owner process cannot end it"
        if holder.agent is None
        else f"{holder.agent} (pid {holder.owner_pid})"
    )
    rows = [
        ["owner", holder.owner],
        ["agent", agent],
        ["issue", holder.issue or "none"],
        ["session", holder.session or "none"],
    ]
    _print_table(["FIELD", "VALUE"], rows)
    return 0


def _cmd_held(args: argparse.Namespace) -> int:
    config = load_config()
    store, _ = _reaped_store(config)
    owner, session = _owner_process(config, args.owner_pid)
    if owner is None:
        raise BanksmanError("held needs the agent process, and none was found: pass --owner-pid")
    # The leases of one holding are next to each other, and the holdings with a label first.
    leases = sorted(
        store.held_by(owner, session),
        key=lambda lease: (lease.label is None, lease.label or "", lease.holding, lease.resource),
    )
    calls: list[list[Event]] | None = None
    problem = None
    try:
        # banksman does not know the session of a process that the caller names.
        calls = _guard_calls(
            owner,
            store.system.wall_clock(),
            None if session is None else session.session_id,
            by_session=args.owner_pid is None,
        )
    except (LogError, OSError) as exc:
        problem = exc
    if args.json:
        _print_json(
            {
                "schema": OUTPUT_SCHEMA,
                "owner_pid": owner,
                "leases": [_held_json(lease) for lease in leases],
                # Null when the log cannot be read.
                "guard": None if calls is None else [console.count_json(group) for group in calls],
            }
        )
        return 0
    if not leases:
        print(f"Process {owner} holds no lease.")
    else:
        _print_held(leases)
    window = f"{GUARD_WINDOW // 60} minutes"
    print()
    if calls is None:
        print(clean(f"note: the log cannot be read, so the guard events are not shown: {problem}"))
    elif not calls:
        print(f"No refused or warned adb calls of process {owner} in the last {window}.")
    else:
        print(
            f"The adb guard refused or warned about these adb calls of process {owner} in the last"
            f" {window}. A refused call did not run: do not run it again, and use a device of your"
            " own holding."
        )
        by_id = {lease.lease_id: lease for lease in store.snapshot().leases}
        _print_table(console.GUARD_HEADER, console.guard_rows(calls, by_id))
    return 0


def _held_json(lease: Lease) -> dict[str, object]:
    return {
        "label": lease.label,
        "lease_id": lease.lease_id,
        "resource": lease.resource,
        "kind": lease.kind,
        "state": lease.state,
        "serial": lease.serial,
        "handle": lease.handle,
    }


def _print_held(leases: Sequence[Lease]) -> None:
    rows = [
        [
            lease.label or console.NONE,
            lease.lease_id,
            lease.resource,
            lease.kind,
            lease.state,
            lease.serial or console.NONE,
        ]
        for lease in leases
    ]
    _print_table(["LABEL", "LEASE", "RESOURCE", "KIND", "STATE", "SERIAL"], rows)


# `held` shows the adb calls of this time that the adb guard refused or warned about. The events
# carry wall-clock time, and the start of a process has another form of time, so a window is
# simpler than the events since the start of the agent process.
GUARD_WINDOW = 15 * 60


def _guard_calls(
    owner: int, now: float, session: str | None, *, by_session: bool = True
) -> list[list[Event]]:
    """Return the guard events of an agent process from the last GUARD_WINDOW, in groups.

    The events count by the pid of the agent process. A pid that the system gave to a new agent
    process must not show the calls of the earlier one, so with `by_session`, an event with a
    session counts only when it is `session`, the session of the agent process.
    """
    since = now - GUARD_WINDOW
    return console.groups(
        [
            event
            for event in History(default_log_path()).tail(GUARD)
            if event.at >= since
            and event.owner_pid == owner
            and (not by_session or event.session is None or event.session == session)
        ]
    )


def _cmd_agent_guide(args: argparse.Namespace) -> int:
    sys.stdout.write(printed.agent_guide())
    return 0


def _cmd_reap(args: argparse.Namespace) -> int:
    config = load_config()
    # Only this command looks for emulators without input: the look runs adb, and every command
    # reaps first, also those that must be fast, such as check and touch. The reap job runs it.
    _, reaped = _reaped_store(config, _idle_emulators(config))
    if args.json:
        _print_json({"schema": OUTPUT_SCHEMA, "reaped": [_reaped_json(item) for item in reaped]})
        return 0
    for item in reaped:
        reason = VOID_REASONS.get(item.lease.void_reason or "", "the lease was void")
        line = f"{item.lease.resource}: {item.outcome}, because {reason}"
        if item.running:
            line += f"; its scripts still run: {_processes(item.running)}"
        print(clean(line))
    if not reaped:
        print("Nothing to reap.")
    return 0


def _cmd_enter(args: argparse.Namespace) -> int:
    store, _ = _reaped_store()
    store.enter(args.resource, args.lease, args.pid, args.pgid)
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    store, _ = _reaped_store()
    store.check(args.resource, args.lease)
    return 0


def _cmd_leave(args: argparse.Namespace) -> int:
    store, _ = _reaped_store()
    store.leave(args.resource, args.lease, args.pid)
    return 0


# When the command ends by one of these signals, banksman ends by the same signal, so that the
# shell that runs banksman sees the same end; for example, a script stops on Ctrl-C. For a
# signal that dumps core, banksman exits with 128 and the number of the signal instead.
_PASSED_ON = (signal.SIGHUP, signal.SIGINT, signal.SIGKILL, signal.SIGPIPE, signal.SIGTERM)


def _cmd_run(args: argparse.Namespace) -> int:
    command = args.command_line
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        raise BanksmanError(
            "give the command after --, for example: banksman run --lease <id> --resource <name>"
            " -- ./run-tests"
        )
    ways = [args.parts is not None, args.lease is not None, args.holding is not None]
    if ways.count(True) != 1:
        raise BanksmanError(
            "run needs one of --lease and --resource, --holding, or --where, and only one"
        )
    if args.parts is None:
        chosen = args.resource or []
        if args.lease is not None and not chosen:
            raise BanksmanError("run --lease needs --resource, the leased resource")
        if args.lease is not None and len(chosen) > 1:
            raise BanksmanError(
                "run --lease takes one --resource; for several resources of a holding, use"
                " --holding"
            )
        # --paid is not in the list: it acknowledges the cost of a new lease, and the leases
        # here are held already, so they need none (as for acquire --holding). An agent that
        # writes it after run as for acquire gets the run and a note, not an error: the user can
        # have agreed already in a permission prompt for the flag.
        given = [
            flag
            for flag, value in (
                ("--for", args.purpose),
                ("--expect", args.expect),
                ("--wait", args.wait),
                ("--issue", args.issue),
                ("--owner-pid", args.owner_pid if args.holding is None else None),
                ("--start", args.start or None),
            )
            if value is not None
        ]
        if given:
            needs = "--where or --holding" if given[0] == "--owner-pid" else "--where"
            raise BanksmanError(f"run {given[0]} needs {needs}")
        if args.paid:
            way = "--lease" if args.holding is None else "--holding"
            _print_notes(
                [
                    f"run {way} needs no --paid, because its leases are held already. Leave"
                    " --paid out, so that the user gets no question about a cost"
                ]
            )
        config = load_config()
        store, _ = _reaped_store(config)
        if args.holding is None:
            named = [(chosen[0], args.lease)]
        else:
            owner, session = _owner_process(config, args.owner_pid)
            held = _labelled_leases(store, owner, args.holding, chosen, session)
            booting = [lease.resource for lease in held if lease.state == BOOTING]
            if booting:
                # Only the acquire that starts or resets the instance gives the lease to its
                # holder, so a command must not use the instance before that.
                raise Busy(
                    f"{', '.join(booting)} of the holding {args.holding} is still booting:"
                    f" {_BOOTING}. Wait until it is ready with banksman wait --holding"
                    f" {args.holding}, or give it back with banksman release --holding"
                    f" {args.holding}"
                )
            if any(lease.owner_pid != owner for lease in held):
                # A new agent process of the session takes the holding over, as acquire does, so
                # that it lives with that process.
                store.touch_holding(held[0].lease_id, owner)
            named = [(lease.resource, lease.lease_id) for lease in held]
        leases, unknown = _with_serials_now(store, config, named)
        command = _command_line(command, leases, unknown)
        env = _command_env(leases, config.kinds, unknown)
        outcome = run_command(store, leases, command, env, _warn)
        return _run_status(outcome, command)
    if args.resource is not None:
        raise BanksmanError(
            "run --resource needs --lease or --holding; with --where, banksman chooses it"
        )
    parts = _parts(args)
    grant = _acquire(
        parts,
        purpose=args.purpose,
        expect=args.expect,
        wait=args.wait or 0,
        keep=None,
        issue=args.issue,
        # The lease belongs to this run, so it ends with it, also when something kills it.
        owner_pid=os.getpid() if args.owner_pid is None else args.owner_pid,
        paid=args.paid,
        start=args.start,
    )
    (lease,) = grant.leases
    kind = grant.config.kinds.get(lease.kind)
    unknown = [lease.resource] if lease.serial is None and _has_serial(lease, kind, ()) else []
    try:
        command = _command_line(command, [lease], unknown)
        env = _command_env([lease], grant.config.kinds, unknown)
        outcome = run_command(grant.store, [lease], command, env, _warn)
    finally:
        _give_back_after_run(lease)
    return _run_status(outcome, command)


def _with_serials_now(
    store: Store, config: Config, named: Sequence[tuple[str, str]]
) -> tuple[list[Lease], list[str]]:
    """Check the leases, given by resource and lease id, and return them with the serials that
    discovery confirms now, and the resources whose instance has a serial that it does not
    confirm."""
    # A lease that is lost runs no discovery.
    leases = store.check_leases(named)
    kinds = [config.kinds.get(lease.kind) for lease in leases]
    seen: tuple[SerialSeen, ...] = ()
    for lease, kind in zip(leases, kinds):
        # One discovery of a kind can find the instances of several leases.
        if kind is not None and kind.discovered and lease.resource not in _found(seen):
            # The holder can have started or restarted the instance since the grant.
            seen += serial_now(kind, config, lease.resource, lease.serial, store.system.clock)
    if any(kind is not None and kind.discovered for kind in kinds):
        store.observe(seen)
        leases = store.check_leases(named)
        disconnected = [
            (lease, kind)
            for lease, kind in zip(leases, kinds)
            if kind is not None and _disconnected(kind, lease, seen)
        ]
        for lease, kind in disconnected:
            again = _reconnect(store, config, kind, lease)
            store.observe([again])
            seen += (again,)
        if disconnected:
            leases = store.check_leases(named)
    # The command acts on the serials, so it gets only those that discovery confirms now: a
    # discovery that fails cannot tell whether another instance has the serial by now.
    confirmed = _found(each for each in seen if each.serial is not None)
    reported = _found(seen)
    unknown = [
        lease.resource
        for lease, kind in zip(leases, kinds)
        if lease.resource not in confirmed and _has_serial(lease, kind, reported)
    ]
    leases = [each if each.resource in confirmed else replace(each, serial=None) for each in leases]
    return leases, unknown


def _found(seen: Iterable[SerialSeen]) -> set[str]:
    return {each.resource for each in seen}


def _has_serial(lease: Lease, kind: Kind | None, reported: Collection[str]) -> bool:
    """Whether the instance of a lease has a serial while it runs: a device of an Android preset,
    or an instance whose serial its discovery reports, also as not running. A discover hook can
    also list resources without a serial, such as accounts."""
    return hooks.is_android(kind) or lease.serial is not None or lease.resource in reported


# The arguments of a command that run replaces. The shell of the caller cannot expand a variable
# that banksman sets only for the command, so a placeholder is the short way to pass a value.
SERIAL_PLACEHOLDER = "{serial}"
RESOURCE_PLACEHOLDER = "{resource}"
# The lists of a run under several leases, comma-separated. They have one value for one lease.
SERIALS_PLACEHOLDER = "{serials}"
RESOURCES_PLACEHOLDER = "{resources}"


def _command_line(
    command: Sequence[str], leases: Sequence[Lease], unknown: Sequence[str]
) -> list[str]:
    """Replace each argument that is a placeholder, as a whole, with its value. `unknown` are
    the resources whose serial is not known now, although their instance has one."""
    names = ", ".join(lease.resource for lease in leases)
    values = {RESOURCES_PLACEHOLDER: ",".join(lease.resource for lease in leases)}
    if SERIALS_PLACEHOLDER in command:
        if unknown:
            raise BanksmanError(_unknown_serial(unknown[0], SERIALS_PLACEHOLDER))
        serials = _serials(leases)
        if not serials:
            raise BanksmanError(
                f"no resource of the run has a serial: {names}, so {SERIALS_PLACEHOLDER} cannot"
                " be replaced"
            )
        values[SERIALS_PLACEHOLDER] = serials
    if len(leases) == 1:
        (lease,) = leases
        if SERIAL_PLACEHOLDER in command and lease.serial is None:
            raise BanksmanError(_unknown_serial(lease.resource, SERIAL_PLACEHOLDER))
        values.update({SERIAL_PLACEHOLDER: lease.serial, RESOURCE_PLACEHOLDER: lease.resource})
    else:
        for one, every in (
            (SERIAL_PLACEHOLDER, SERIALS_PLACEHOLDER),
            (RESOURCE_PLACEHOLDER, RESOURCES_PLACEHOLDER),
        ):
            if one in command:
                raise BanksmanError(
                    f"the command runs under several leases: {names}, so {one} cannot be"
                    f" replaced. Use {every}, which lists them with commas, or choose one with"
                    " --resource"
                )
    return [values.get(argument) or argument for argument in command]


def _unknown_serial(resource: str, placeholder: str) -> str:
    return (
        f"the serial of {resource} is not known, so {placeholder} cannot be replaced: the"
        " instance does not run, or discovery does not find its serial. Start the instance, and"
        " run the command again"
    )


def _serials(leases: Sequence[Lease]) -> str:
    """Return the known serials of the leases, comma-separated. No serial has a comma."""
    return ",".join(lease.serial for lease in leases if lease.serial is not None)


def _command_env(
    leases: Sequence[Lease], kinds: Mapping[str, Kind], unknown: Sequence[str]
) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in hooks.VARIABLES}
    env["BANKSMAN_RESOURCES"] = ",".join(lease.resource for lease in leases)
    if serials := _serials(leases):
        env["BANKSMAN_SERIALS"] = serials
    devices = [lease for lease in leases if hooks.is_android(kinds.get(lease.kind))]
    if len(leases) == 1:
        (lease,) = leases
        env.update(hooks.variables(lease, android=bool(devices)), BANKSMAN_LEASE=lease.lease_id)
        if lease.accounts:
            env["BANKSMAN_ACCOUNTS"] = ",".join(lease.accounts)
        if devices and lease.serial is None:
            _warn(
                f"the serial of {lease.resource} is not known, so {hooks.ANDROID_SERIAL} names no"
                f" device ({hooks.NO_SERIAL}): adb without -s, and the connected tests of Gradle,"
                " find no device"
            )
        return env
    # Every lease id names its holding, so with any one of them the adb guard lets the command
    # use every device of the holding, without the process list.
    env["BANKSMAN_LEASE"] = leases[0].lease_id
    if len(devices) == 1 and devices[0].serial is not None:
        # One device with a port or an account, for example: the command has one device, as
        # under the lease of the device alone.
        env[hooks.ANDROID_SERIAL] = devices[0].serial
    elif devices:
        # adb without -s must not choose one of several devices, which can also be the device
        # of another holder.
        env[hooks.ANDROID_SERIAL] = hooks.NO_SERIAL
    for resource in unknown:
        _warn(f"the serial of {resource} is not known, so BANKSMAN_SERIALS does not list it")
    return env


def _give_back_after_run(lease: Lease) -> None:
    # The reaper first, as for banksman release, so that a lease that became void is taken back
    # with the hooks of the current configuration. The lease can be lost already.
    try:
        config = load_config()
        store, _ = _reaped_store(config)
        released = store.release_holding(lease.lease_id)
        for each, drained in released:
            if drained is not None:
                _warn(_released(each.resource, drained))
        _adopt(config, [each for each, _ in released])
    except NotHeld:
        pass
    except (BanksmanError, OSError) as exc:
        _warn(f"cannot give back {lease.resource}: {exc}")


def _run_status(outcome: Outcome, command: Sequence[str]) -> int:
    if outcome.lost is not None:
        if outcome.running:
            pids = ", ".join(f"pid {pid}" for pid in outcome.running)
            stopped = (
                f"processes of the command still run: {pids}. The resource is handed on only"
                " after they have ended"
            )
        else:
            stopped = "the command was stopped"
        _warn(f"the lease is lost: {outcome.lost}; {stopped}")
        return EXIT_LOST
    if outcome.error is not None:
        _warn(f"cannot run {command[0]}: {outcome.error}")
    returncode = outcome.returncode
    assert returncode is not None
    if outcome.terminal and returncode in (-signal.SIGINT, 128 + signal.SIGINT):
        # Ctrl-C reached only the group of the command, which had the terminal. Without
        # banksman, the script that runs the command would get it too. A program such as a JVM
        # exits with 130 after Ctrl-C instead of ending by the signal.
        _end_by(signal.SIGINT, os.getpgrp())
    if returncode >= 0:
        return returncode
    signum = -returncode
    if signum in _PASSED_ON:
        _end_by(signum, None)
    return 128 + signum


def _end_by(signum: int, group: int | None) -> None:
    """End banksman by a signal, together with its process group when one is given."""
    # The shell sees the end by the signal as this status.
    trace.finish(128 + signum)
    sys.stdout.flush()
    sys.stderr.flush()
    if signum != signal.SIGKILL:
        signal.signal(signum, signal.SIG_DFL)
    if group is not None:
        os.killpg(group, signum)
    else:
        os.kill(os.getpid(), signum)


def _warn(text: str) -> None:
    print(clean(f"banksman: {text}"), file=sys.stderr)


def _cmd_acquire(args: argparse.Namespace) -> int:
    if args.lease is not None and args.holding is not None:
        raise BanksmanError("acquire takes --lease or --holding, not both")
    if args.no_wait and not args.start:
        raise BanksmanError(
            "acquire --no-wait needs --start: it returns before the start of an instance ends,"
            " and a request without --start starts nothing"
        )
    parts = _parts(args)
    grant = _acquire(
        parts,
        purpose=args.purpose,
        expect=args.expect,
        wait=args.wait,
        keep=args.lease,
        issue=args.issue,
        owner_pid=args.owner_pid,
        paid=args.paid,
        start=args.start,
        label=args.holding,
        no_wait=args.no_wait,
    )
    _print_grant(parts, grant, args.json)
    booting = [lease for lease in grant.leases if lease.state == BOOTING]
    if booting:
        named = f"--holding {args.holding}" if args.holding else f"--lease {booting[0].lease_id}"
        _print_notes(
            [
                f"{', '.join(lease.resource for lease in booting)} is still booting: banksman"
                f" process {booting[0].reaper_pid} starts or resets it in the background, also"
                f" after this command has ended. banksman wait {named} --wait 5m waits until it"
                " is ready"
            ]
        )
    return 0


def _parts(args: argparse.Namespace) -> list[Part]:
    return [
        Part(tuple(each.clauses), each.name, each.accounts or 0)
        for each in args.parts or [_PartArguments(None)]
    ]


@dataclass(frozen=True)
class _Grant:
    store: Store
    config: Config
    granted: list[Granted]
    leases: list[Lease]
    # For each part, whether the instance is as the caller's worktree left it, as far as
    # banksman knows.
    previous: list[bool]
    # For each part, whether this request started the instance: an emulator that it started, or
    # a reservation that it created, not one that it adopted.
    started: list[bool]


def _acquire(
    parts: Sequence[Part],
    *,
    purpose: str | None,
    expect: int | None,
    wait: int,
    keep: str | None,
    issue: str | None,
    owner_pid: int | None,
    paid: bool = False,
    start: bool = False,
    label: str | None = None,
    no_wait: bool = False,
) -> _Grant:
    """Grant the parts of a request, and start and reset their instances.

    With `no_wait`, a process of its own continues the starts and the resets, and the new leases
    are still booting when this returns.
    """
    config = load_config()
    check_kinds([clause for part in parts for clause in part.clauses], config)
    machine = Machine()
    table = machine.process_table()
    holder = find_holder(
        table,
        config.holder,
        issue=issue,
        owner_pid=owner_pid,
        purpose=purpose,
    )
    # Also when the owner process is another one, such as the process of banksman run: an
    # unmanaged emulator that the agent process started is not unmanaged for its requests.
    agent_pid = find_agent(table, config.holder.agents, os.getpid(), os.environ)[0]
    if label is not None and holder.owner_pid is None:
        raise BanksmanError(_no_agent("--holding"))
    # banksman does not know the session of a process that the caller names.
    session = (
        Session(holder.agent, holder.session)
        if owner_pid is None and holder.agent is not None and holder.session is not None
        else None
    )
    give_up = machine.clock() + wait
    waiting = False
    owner_started = None
    # Whether this look runs at once because the facts of the last one were out of date.
    again = False
    while True:
        # The configuration, the inventory, and the machine are read again on every look. The
        # reaper must use the hooks of the current configuration, so that a hook that the
        # operator removes stops at once, also for a caller that waits.
        config = load_config()
        store, _ = _reaped_store(config)
        mine = {
            resource
            for resource, end in store.ends().items()
            if end.last_use is not None and end.last_use.owner == holder.owner
        }
        looked = machine.clock()
        found = search(
            config,
            load_inventory(),
            parts,
            clock=machine.clock,
            preferred=mine,
            agent_pid=agent_pid,
        )
        needs = [
            Need(
                tuple(_choice(candidate, config, start, agent_pid) for candidate in candidates),
                part.accounts,
            )
            for part, candidates in zip(parts, found.candidates)
        ]
        # Waiting helps only when the request could be met if the resources in use were free.
        if not satisfiable(needs):
            _print_notes(
                [
                    *found.notes,
                    *(
                        f"{name} (kind {kind}) is allowed but not present now"
                        for kind, name in found.absent
                    ),
                ]
            )
            raise BanksmanError(_no_match(parts, found.candidates))
        full = False
        holding: dict[str, Lease] = {}
        if keep is not None:
            holding = store.holding(keep)
        elif label is not None:
            holding = store.labelled(holder.owner_pid, label, session)  # type: ignore[arg-type]
        # A paid resource takes part only when the caller acknowledges the cost, or keeps a
        # lease on it. The store checks that again under its lock.
        kept = set() if paid else set(holding)

        def offered(resource: str, costs: bool) -> bool:
            return paid or not costs or resource in kept

        usable = [
            tuple(each for each in candidates if offered(each.resource, each.paid))
            for candidates in found.candidates
        ]
        payable = _payable(found.candidates, usable)
        # The store does not keep a holding while a lease of it boots.
        booting = sorted(each.resource for each in holding.values() if each.state == BOOTING)
        in_use = sorted({each.resource for need in needs for each in need.choices if each.in_use})
        notes = [_paid_note(payable)] if payable else []
        notes += [_booting_note(booting)] if booting else []
        notes += [_unmanaged_note(in_use)] if in_use else []
        unpaid = [
            Need(
                tuple(each for each in need.choices if offered(each.resource, each.paid)),
                need.accounts,
            )
            for need in needs
        ]
        if not satisfiable(unpaid):
            raise BanksmanError(_paid_only(payable))
        limit = _limit(config, machine)
        # A kept lease has its place also when its emulator does not run now.
        placed = {
            *(each.resource for every in found.candidates for each in every if not each.cold),
            *holding,
        }
        if limit is not None and not within(unpaid, limit.most, placed):
            _print_notes([_paid_note(payable)] if payable else [])
            raise BanksmanError(
                "the request needs more emulators than may run at the same time: the operator"
                f" allows {limit.most} (max_emulators). Ask for fewer emulators"
            )
        try:
            granted = store.grant(
                needs,
                holder,
                keep=keep,
                expect=expect,
                reset_time=hooks.HOOK_TIMEOUT_SECONDS,
                seen=found.serials,
                paid=paid,
                label=label,
                since=looked,
                session=session,
                limit=limit,
            )
        except Full as exc:
            # A free emulator that banksman started only saves its next holder a start, so it
            # makes room for this request.
            if store.make_room(exc):
                continue
            granted, full = None, True
        except Outdated:
            # A lease ended after this discovery saw its instance, for example after a take-back
            # that ended an emulator or removed a reservation, so the facts of this look are out
            # of date. The next look runs at once. A second such look in a row waits as for a
            # resource in use, so that leases that end in every look never keep it busy.
            if not again:
                again = True
                continue
            granted = None
        again = False
        starts = {choice.resource for need in needs for choice in need.choices if choice.start}
        if granted is not None:
            break
        left = give_up - machine.clock()
        if left <= 0:
            _print_notes(notes)
            raise Busy(
                _full(limit.most, still=bool(wait))  # type: ignore[union-attr]
                if full
                else _busy(parts, usable, still=bool(wait))
            )
        owner_started = _owner_still_runs(machine, holder.owner_pid, owner_started)
        if not waiting:
            # A caller that waits, such as a build, shows why it does not go on.
            busy = (
                _full(limit.most, still=False)  # type: ignore[union-attr]
                if full
                else _busy(parts, usable, still=False)
            )
            print(
                clean(
                    f"banksman: {busy}; waiting up to {console.span(wait)}. banksman status"
                    " shows who holds them"
                ),
                file=sys.stderr,
            )
            _print_notes(notes)
            waiting = True
        machine.sleep(min(POLL_SECONDS, left))
    # A kept remote device that is not connected now is connected again first, so that a
    # request that cannot get it spends no start.
    granted = _reconnect_kept(store, config, granted, found.serials)
    new = [grant.lease for grant in granted if not grant.kept]
    if no_wait and any(lease.state == BOOTING for lease in new):
        # The new leases join a held holding with the label or the lease id of the request, also
        # when the request keeps none of its leases.
        others = set(store.holding(new[0].lease_id)) - {lease.resource for lease in new}
        if others:
            for lease in new:
                _give_back(store, lease)
            given_back = "the new lease is" if len(new) == 1 else "the new leases are"
            raise BanksmanError(
                "acquire --no-wait starts a holding of its own, and this request joins a holding"
                f" that has other leases: {', '.join(sorted(others))}. banksman wait could not"
                " tell that holding, after its new lease was lost, from one that is ready. Use"
                f" another label, or acquire without --no-wait; {given_back} given back"
            )
        leases = _detach(store, config, granted, starts)
        created = [lease.resource in starts for lease in leases]
    else:
        leases, created = _prepare(store, config, granted, starts)
    boot_id = store.system.boot_id()
    unmanaged = {each.resource for every in found.candidates for each in every if each.unmanaged}
    previous = [
        _left_as_is(grant, lease, holder.owner, config.kinds[lease.kind], boot_id, unmanaged)
        for grant, lease in zip(granted, leases)
    ]
    return _Grant(store, config, granted, leases, previous, created)


def _seen_after_resets(
    store: Store, config: Config, reset: Sequence[Lease]
) -> list[SerialSeen]:
    """Return what discovery finds now about the serials of the instances that were reset."""
    seen: list[SerialSeen] = []
    for name in sorted({lease.kind for lease in reset}):
        kind = config.kinds[name]
        if not kind.discovered:
            continue
        started = store.system.clock()
        after = serials_seen(discover(kind, config), started)
        seen.extend(after)
        # The serial from before the reset can name another instance now, so an instance that
        # discovery does not find with a serial now, also because it fails, has none.
        known = {each.resource for each in after if each.serial is not None}
        seen.extend(
            SerialSeen(lease.resource, name, None, started)
            for lease in reset
            if lease.kind == name and lease.resource not in known
        )
    return seen


# How long acquire --no-wait waits until the process that continues its start has taken the
# leases over. That process waits at most 10 seconds for the lock of the lease store.
HANDOVER_SECONDS = 30.0


def _detach(
    store: Store, config: Config, granted: Sequence[Granted], starts: Collection[str]
) -> list[Lease]:
    """Continue the starts and the resets of the new leases in a process that has left the
    process tree of the caller. Return the leases when that process has taken them over: they
    name it in place of this acquire, which can then end.

    The shell tool of an agent can stop every process below its command, also one in a session
    of its own, so the process leaves the tree with a double fork: its parent ends at once, and
    the init process adopts it. The leases are void as soon as it has ended, as they are when
    their acquire ends, so a start that dies still frees the instance.
    """
    new = [grant.lease for grant in granted if not grant.kept]
    # The output of this process must not appear twice.
    sys.stdout.flush()
    sys.stderr.flush()
    reading, writing = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(reading)
        _continue_start(writing, store, config, granted, starts)
    os.close(writing)
    try:
        os.waitpid(child, 0)
        try:
            answer = _handover_answer(reading)
        finally:
            os.close(reading)
        if "pid" not in answer:
            given_back = "the lease is" if len(new) == 1 else "the new leases are"
            problem = answer.get("error") or "it ended before it took the leases over"
            raise BanksmanError(
                f"cannot continue the start in a process of its own: {problem}; {given_back}"
                " given back"
            )
        current = {lease.lease_id: lease for lease in store.snapshot().leases}
    except BaseException:
        # Also after the handover: the process that continues the start then sees that its
        # leases are no longer booting, and ends what it started.
        for lease in new:
            _give_back(store, lease)
        raise
    starter = {"reaper_pid": answer["pid"], "reaper_started": answer["started"]}
    # A lease can already have ended, for example when its start failed at once.
    return [
        current.get(grant.lease.lease_id, replace(grant.lease, **starter))  # type: ignore[arg-type]
        for grant in granted
    ]


def _handover_answer(reading: int) -> dict[str, object]:
    """Read what the process that continues the start says: its pid and start time, or why it
    did not take the leases over. It closes its end of the pipe after that."""
    data = b""
    give_up = time.monotonic() + HANDOVER_SECONDS
    while (left := give_up - time.monotonic()) > 0:
        if not select.select([reading], [], [], left)[0]:
            break
        chunk = os.read(reading, 4096)
        if not chunk:
            break
        data += chunk
    with contextlib.suppress(ValueError):
        answer = json.loads(data)
        if isinstance(answer, dict):
            return answer
    return {}


def _continue_start(
    answer: int,
    store: Store,
    config: Config,
    granted: Sequence[Granted],
    starts: Collection[str],
) -> NoReturn:
    """In the child of acquire: fork again, and continue the starts and the resets of the new
    leases in the grandchild. Neither process returns."""
    # The steps of the acquire are in its own line of the trace, and the start gets a line of its
    # own, which is the only place where its error reaches anybody.
    trace.restart(os.getppid())
    try:
        # A session of its own: no terminal and no process group of the caller reaches it.
        os.setsid()
        if os.fork() != 0:
            os._exit(0)
        _leave_caller(answer)
        new = [grant.lease for grant in granted if not grant.kept]
        before = (new[0].reaper_pid, new[0].reaper_started)
        try:
            taken = store.hand_over([(lease.resource, lease.lease_id) for lease in new], before)
        except BaseException as exc:
            _tell(answer, {"error": str(exc)})
            trace.finish(1, trace.error_text(exc))
            os._exit(1)
        _tell(answer, {"pid": taken[0].reaper_pid, "started": taken[0].reaper_started})
        by_id = {lease.lease_id: lease for lease in taken}
        handed = [
            replace(grant, lease=by_id.get(grant.lease.lease_id, grant.lease)) for grant in granted
        ]
        _prepare(store, config, handed, starts)
    except BaseException as exc:
        # A start that fails gives its leases back. Its error reaches nobody but the trace: the
        # caller has gone, and banksman wait reports the holding as lost.
        trace.finish(1, trace.error_text(exc))
        os._exit(1)
    trace.finish(0)
    os._exit(0)


def _tell(answer: int, message: dict[str, object]) -> None:
    with contextlib.suppress(OSError):
        os.write(answer, json.dumps(message).encode())
    with contextlib.suppress(OSError):
        os.close(answer)


def _leave_caller(keep: int) -> None:
    """Let go of what ties this process to the command of the caller: its terminal, its pipes,
    and its working directory."""
    os.chdir("/")
    nothing = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(nothing, fd)
    os.close(nothing)
    # A tool reads the output of its command until every copy of the pipe is closed, so a copy
    # in this process would make the tool wait for the whole start. Only a descriptor that the
    # caller passed on is inherited: the ones that Python opens are not.
    for name in os.listdir("/dev/fd"):
        fd = int(name)
        with contextlib.suppress(OSError):
            if fd > 2 and fd != keep and os.get_inheritable(fd):
                os.close(fd)


def _left_as_is(
    grant: Granted,
    lease: Lease,
    owner: str,
    kind: Kind,
    boot_id: str,
    unmanaged: Collection[str],
) -> bool:
    """Whether the caller's worktree used the instance last and gave it back with a plain release
    on this boot, and banksman knows of nothing that changed it since.

    It is a hint, not a proof: a person or a program outside banksman can have used the instance.
    """
    if grant.kept:
        return True
    # The reset hook changes the instance for every new lease, and a person or a program outside
    # banksman can use an unmanaged instance.
    if kind.on_acquire is not None or lease.resource in unmanaged:
        return False
    return grant.previous is not None and grant.previous.left_as_is(owner, boot_id, lease.handle)


def _reconnect_kept(
    store: Store, config: Config, granted: list[Granted], seen: Sequence[SerialSeen]
) -> list[Granted]:
    """Connect again each kept remote device that the search found not connected.

    A request gets all its parts or none: when a device cannot be connected, every new lease of
    the request is given back.
    """
    new = [grant for grant in granted if not grant.kept]
    connected = []
    try:
        for grant in granted:
            lease = grant.lease
            kind = config.kinds.get(lease.kind)
            if grant.kept and kind is not None and _disconnected(kind, lease, seen):
                now = store.observe([_reconnect(store, config, kind, lease)])
                if lease.resource in now and now[lease.resource].lease_id == lease.lease_id:
                    grant = replace(grant, lease=now[lease.resource])
            connected.append(grant)
    except BanksmanError as exc:
        for grant in new:
            _give_back(store, grant.lease)
        if not new:
            raise
        given_back = "the new lease is" if len(new) == 1 else "the new leases are"
        raise BanksmanError(f"{exc}; {given_back} given back") from None
    except BaseException:
        for grant in new:
            _give_back(store, grant.lease)
        raise
    return connected


def _disconnected(kind: Kind, lease: Lease, seen: Sequence[SerialSeen]) -> bool:
    """Whether a lease has the reservation of a remote device whose connection discovery does
    not find now."""
    if kind.preset != ANDROID_REMOTE or lease.handle is None:
        return False
    return lease.resource not in {each.resource for each in seen if each.serial is not None}


def _reconnect(store: Store, config: Config, kind: Kind, lease: Lease) -> SerialSeen:
    """Connect the remote device of a lease again, and return its new serial for the lease.

    The connection ends when adb drops it, for example after adb kill-server or a restart of
    the machine, and the reservation stays.
    """
    assert lease.handle is not None
    try:
        serial = remote.connect(kind, config.android, lease.handle)
    except remote.Ended as exc:
        raise BanksmanError(
            f"the reservation {lease.handle} of {lease.resource} has ended, so its device is"
            f" gone ({exc}). Release the lease"
        ) from None
    except BanksmanError as exc:
        raise BanksmanError(f"cannot connect {lease.resource} again: {exc}") from None
    return SerialSeen(lease.resource, lease.kind, serial, store.system.clock(), lease.handle)


def _payable(
    candidates: Sequence[Sequence[Candidate]], usable: Sequence[Sequence[Candidate]]
) -> dict[str, int]:
    """Return how many paid resources of each kind match but need --paid."""
    left_out: dict[str, set[str]] = {}
    for every, offered in zip(candidates, usable):
        names = {each.resource for each in offered}
        for each in every:
            if each.resource not in names:
                left_out.setdefault(each.kind, set()).add(each.resource)
    return {kind: len(names) for kind, names in sorted(left_out.items())}


def _paid_counts(payable: Mapping[str, int]) -> str:
    return ", ".join(f"{count} of kind {kind}" for kind, count in payable.items())


def _paid_only(payable: Mapping[str, int]) -> str:
    return (
        f"every permitted resource that can meet the request costs money: {_paid_counts(payable)}."
        " Tell the user that the resource is paid, and only when the user agrees, run the"
        " command again with --paid"
    )


def _paid_note(payable: Mapping[str, int]) -> str:
    return (
        f"paid resources match too: {_paid_counts(payable)}. banksman offers them only with"
        " --paid, after the user agreed to the cost"
    )


# Why a lease of a holding boots, for the messages about a holding that is not ready.
_BOOTING = (
    "a banksman process still starts or resets its instance: an acquire, for example one that"
    " runs in the background, or the process that continues the start of acquire --no-wait"
)


def _booting_note(resources: Sequence[str]) -> str:
    return (
        f"{', '.join(resources)} of the kept holding is still booting: {_BOOTING}. The request"
        " waits until that process is done"
    )


def _unmanaged_note(resources: Sequence[str]) -> str:
    return (
        f"{', '.join(resources)} runs, but banksman did not start it, so a person or another"
        " program can use it, and banksman does not grant it: banksman status shows it as"
        " unmanaged. banksman grants it when it no longer runs, or when the operator sets"
        ' unmanaged = "grant" for its kind'
    )


def _owner_still_runs(machine: Machine, owner_pid: int | None, started: str | None) -> str | None:
    """Return the start time of the owner process of a request that waits, or raise when that
    process has ended.

    Nothing would use what an ended owner gets, and the grant would end at the next reap. A
    Gradle daemon that stops while its build waits for a slot leaves its acquire behind.
    """
    if owner_pid is None:
        return None
    now = machine.running([owner_pid]).get(owner_pid)
    # The start time guards against a pid that the system has given to a new process.
    if now is None or started not in (None, now):
        raise BanksmanError(
            f"the owner process {owner_pid} has ended, so the request stops waiting"
        )
    return now


def _some(candidates: Sequence[Candidate], shown: int = 10) -> str:
    names = ", ".join(candidate.resource for candidate in candidates[:shown])
    more = len(candidates) - shown
    return f"{names}, and {more} more" if more > 0 else names


def _choice(
    candidate: Candidate, config: Config, start: bool, agent_pid: int | None = None
) -> Choice:
    kind = config.kinds[candidate.kind]
    # The holder starts an instance that does not run, unless the caller asks banksman with
    # --start and banksman can start the kind. A lease is booting only while banksman starts its
    # instance or the on_acquire hook resets it, so that a caller that dies in the middle loses
    # the lease as soon as it has ended. An instance that banksman did not start can be the
    # emulator of a person, so a request gets it only when its kind says so, or when the agent
    # process of the caller started it.
    return Choice(
        candidate.resource,
        candidate.kind,
        kind.timeouts,
        reset=kind.on_acquire is not None,
        accounts=candidate.accounts or (),
        start=start and candidate.cold and kind.preset in STARTED,
        paid=candidate.paid,
        in_use=candidate.unmanaged_for(agent_pid) and kind.unmanaged == SKIP,
        emulator=kind.preset == ANDROID_EMULATOR,
    )


def _prepare(
    store: Store, config: Config, granted: Sequence[Granted], starts: Collection[str] = ()
) -> tuple[list[Lease], list[bool]]:
    """Start the instances of the new leases that `starts` names, reset the instances of the
    new leases with the on_acquire hooks of their kinds, and then mark every new lease ready.
    Return the leases, and for each whether the request started its instance.

    The hook can restart an instance, and a restarted emulator can get another serial, so
    discovery runs again after the resets, and each lease gets what it found when it becomes
    ready, in the same write: nobody sees a ready lease with the serial from before its reset.

    A request gets all its parts or none: if a start or a reset fails, or a new lease is lost
    meanwhile, every new lease of the request is given back.
    """
    leases = [grant.lease for grant in granted]
    started = [False] * len(granted)
    new = [index for index, grant in enumerate(granted) if not grant.kept]
    if all(leases[index].state == READY for index in new):
        return leases, started
    given_back = "the lease is" if len(granted) == 1 else "the new leases are"
    try:
        for index in new:
            lease = leases[index]
            if lease.resource in starts:
                lease, started[index] = _start(store, config, lease, given_back)
                leases[index] = lease
            if config.kinds[lease.kind].on_acquire is None:
                continue
            failure = hooks.reset(config.kinds, lease)
            if failure is not None:
                # A failed reset does not make the instance unsafe for the next holder, as a
                # failed take-back does, so the lease is given back, not quarantined.
                raise BanksmanError(
                    f"cannot reset {lease.resource}: {failure}; {given_back} given back"
                )
            # The resets run one after another. A check keeps the other leases of the holding
            # from becoming idle meanwhile.
            store.check(lease.resource, lease.lease_id)
        reset = [
            leases[index]
            for index in new
            if config.kinds[leases[index].kind].on_acquire is not None
        ]
        seen = _seen_after_resets(store, config, reset)
        for index in new:
            leases[index] = store.ready(leases[index].resource, leases[index].lease_id, seen)
    except NotHeld as exc:
        for grant in granted:
            if not grant.kept:
                _give_back(store, grant.lease)
        raise BanksmanError(
            f"{exc} while the instances of the request were started or reset; {given_back} given"
            " back"
        ) from None
    except BaseException:
        for grant in granted:
            if not grant.kept:
                _give_back(store, grant.lease)
        raise
    return leases, started


def _start(store: Store, config: Config, lease: Lease, given_back: str) -> tuple[Lease, bool]:
    """Start the instance of a new booting lease. Return the lease with its serial, and whether
    the start created the instance: a remote device can have a reservation already, which the
    start adopts."""
    kind = config.kinds[lease.kind]
    assert lease.boot_deadline is not None
    # The on_acquire hook needs its time before the boot deadline too.
    reset = hooks.HOOK_TIMEOUT_SECONDS if kind.on_acquire is not None else 0
    if kind.preset == ANDROID_EMULATOR:
        try:
            serial = emulator.start(
                kind,
                config.android,
                lease.resource,
                deadline=lease.boot_deadline - reset,
                claim=lambda serials: _claim(store, lease, serials),
                system=store.system,
                clock=store.system.clock,
                sleep=store.system.sleep,
                check=lambda: _still_booting(store, lease),
            ).serial
        except NotHeld:
            raise
        except BanksmanError as exc:
            raise BanksmanError(
                f"cannot start {lease.resource}: {exc}; {given_back} given back"
            ) from None
        return store.started(lease.resource, lease.lease_id, serial=serial), True
    clock = console.Clock(store.system.clock(), store.system.wall_clock())
    try:
        started = remote.start(
            kind,
            config.android,
            lease.resource,
            until=clock.wall_time(lease.hard_deadline),
            deadline=clock.wall_time(lease.boot_deadline) - reset,
            record=lambda handle: store.started(lease.resource, lease.lease_id, handle=handle),
        )
    except NotHeld:
        raise
    except BanksmanError as exc:
        raise BanksmanError(
            f"cannot start {lease.resource}: {exc}; {given_back} given back"
        ) from None
    lease = store.started(
        lease.resource, lease.lease_id, handle=started.handle, serial=started.serial
    )
    return lease, started.created


def _still_booting(store: Store, lease: Lease) -> None:
    # Nobody gets the instance from a lease that was released, or that a reaper found void, so
    # its start ends at once. The holder stops a start that continues after its acquire this way.
    if not store.still_booting(lease.resource, lease.lease_id):
        raise NotHeld(f"the lease on {lease.resource} was given back or became void")


def _claim(store: Store, lease: Lease, serials: Sequence[str]) -> str:
    serial = store.claim_serial(lease.resource, lease.lease_id, serials).serial
    assert serial is not None
    return serial


def _give_back(store: Store, lease: Lease) -> None:
    with contextlib.suppress(BanksmanError):
        store.release(lease.resource, lease.lease_id)


def _no_match(parts: Sequence[Part], candidates: Sequence[Sequence[Candidate]]) -> str:
    empty = next((part for part, matching in zip(parts, candidates) if not matching), None)
    if empty is None:
        found = (
            "the permitted resources that are present now cannot meet all parts of the request"
            " at the same time"
        )
    else:
        request = ", ".join(str(clause) for clause in empty.clauses)
        accounts = f" with {empty.accounts} allowed accounts signed in" if empty.accounts else ""
        found = (
            f"no permitted resource that is present now matches {request}{accounts}"
            if request
            else f"no permitted resource{accounts} is present now"
        )
        if empty.name is not None:
            found = f"part {empty.name}: {found}"
    return f"{found}. The operator decides what agents may use"


def _busy(parts: Sequence[Part], candidates: Sequence[Sequence[Candidate]], *, still: bool) -> str:
    now = " still" if still else ""
    if len(parts) == 1:
        accounts = ", or the accounts on it," if parts[0].accounts else ""
        return f"every matching resource{accounts} is{now} in use: {_some(candidates[0])}"
    matches = "; ".join(f"{part.name}: {_some(each)}" for part, each in zip(parts, candidates))
    return (
        f"the parts of the request cannot all be granted, because resources or accounts that"
        f" they need are{now} in use: {matches}"
    )


def _full(most: int, *, still: bool) -> str:
    now = " still" if still else ""
    return (
        "matching resources are free, but the request must start an emulator, and more emulators"
        f" would{now} run than the operator allows: {most} (max_emulators)"
    )


def _print_notes(notes: Sequence[str]) -> None:
    for note in notes:
        print(clean(f"banksman: note: {note}"), file=sys.stderr)


def _print_grant(parts: Sequence[Part], grant: _Grant, as_json: bool) -> None:
    # A serial and a handle in a lease have only the characters of a resource name, as every
    # value here, so that a shell script can use them as they are. Account names are resource
    # names too.
    granted, leases = grant.granted, grant.leases
    serials = [lease.serial for lease in leases]
    paid = [_is_paid(grant.config, lease.kind) for lease in leases]
    previous = [SELF if each else OTHER for each in grant.previous]
    if as_json:
        _print_json(
            {
                "schema": OUTPUT_SCHEMA,
                "parts": [
                    {
                        "part": part.name,
                        "lease_id": lease.lease_id,
                        "resource": lease.resource,
                        "kind": lease.kind,
                        "state": lease.state,
                        "serial": serial,
                        "handle": lease.handle,
                        "paid": each_paid,
                        "accounts": list(each.accounts),
                        "kept": each.kept,
                        "previous": each_previous,
                        "started": each_started,
                    }
                    for part, each, lease, serial, each_paid, each_previous, each_started in zip(
                        parts, granted, leases, serials, paid, previous, grant.started
                    )
                ],
            }
        )
        return
    if parts[0].name is None:
        lines = [
            ("RESOURCE", leases[0].resource),
            ("KIND", leases[0].kind),
            ("LEASE", leases[0].lease_id),
            ("STATE", leases[0].state),
            ("KEPT", _flag(granted[0].kept)),
            ("PREVIOUS", previous[0]),
            ("STARTED", _flag(grant.started[0])),
        ]
        lines += [("SERIAL", serials[0])] if serials[0] is not None else []
        lines += [("HANDLE", leases[0].handle)] if leases[0].handle is not None else []
        lines += [("ACCOUNTS", ",".join(granted[0].accounts))] if parts[0].accounts else []
    else:
        lines = []
        for part, each, lease, serial, each_previous, each_started in zip(
            parts, granted, leases, serials, previous, grant.started
        ):
            prefix = f"{part.name.upper()}_"  # type: ignore[union-attr]
            lines += [
                (f"{prefix}RESOURCE", lease.resource),
                (f"{prefix}KIND", lease.kind),
                (f"{prefix}LEASE", lease.lease_id),
                (f"{prefix}STATE", lease.state),
                (f"{prefix}KEPT", _flag(each.kept)),
                (f"{prefix}PREVIOUS", each_previous),
                (f"{prefix}STARTED", _flag(each_started)),
            ]
            lines += [(f"{prefix}SERIAL", serial)] if serial is not None else []
            lines += [(f"{prefix}HANDLE", lease.handle)] if lease.handle is not None else []
            lines += [(f"{prefix}ACCOUNTS", ",".join(each.accounts))] if part.accounts else []
    for key, value in lines:
        print(f"{key}={value}")


def _is_paid(config: Config, kind: str) -> bool:
    found = config.kinds.get(kind)
    return found is not None and found.paid


def _paid_kinds(config: Config) -> set[str]:
    return {kind.name for kind in config.kinds.values() if kind.paid}


def _flag(value: bool) -> str:
    return "true" if value else "false"


# How often wait looks at the leases of a holding again. A look reads the lease files and the
# process list, but runs no discovery.
WAIT_SECONDS = 1.0
# What a holder that finds its holding lost needs to know: banksman wait cannot say why.
_LOST_START = (
    "When acquire --no-wait granted it, its start failed or was stopped, or the holding was"
    " released: acquire again without --no-wait to see why a start fails"
)


def _cmd_wait(args: argparse.Namespace) -> int:
    if (args.lease is None) == (args.holding is None):
        raise BanksmanError("wait needs --lease, the id of a lease, or --holding, its label")
    if args.owner_pid is not None and args.lease is not None:
        raise BanksmanError("wait --owner-pid needs --holding")
    config = load_config()
    owner, session = (
        (None, None) if args.holding is None else _owner_process(config, args.owner_pid)
    )
    if args.holding is not None and owner is None:
        raise BanksmanError(_no_agent("--holding"))
    machine = Machine()
    give_up = machine.clock() + args.wait
    # The leases that an earlier look found, by id. One that is no longer held is lost, also
    # when the holding still has other leases.
    seen: dict[str, str] = {}
    while True:
        # Every look reaps first, as acquire does, so that a start that died frees its instance.
        config = load_config()
        store, _ = _reaped_store(config)
        if args.holding is not None:
            leases = store.labelled(owner, args.holding, session)  # type: ignore[arg-type]
            holding = f"the holding {args.holding}"
            none = f"process {owner} has no held holding with the label {args.holding}"
        else:
            leases = store.holding(args.lease)
            holding = f"the holding of the lease {args.lease}"
            none = f"{holding} has no held lease"
        if not leases:
            raise NotHeld(f"{none}. {_LOST_START}")
        ids = {lease.lease_id for lease in leases.values()}
        lost = sorted(resource for lease_id, resource in seen.items() if lease_id not in ids)
        if lost:
            raise NotHeld(
                f"the lease on {', '.join(lost)} of {holding} was given back or became void."
                f" {_LOST_START}"
            )
        seen.update((lease.lease_id, lease.resource) for lease in leases.values())
        booting = sorted(lease.resource for lease in leases.values() if lease.state == BOOTING)
        if not booting:
            break
        left = give_up - machine.clock()
        if left <= 0:
            raise Busy(f"{', '.join(booting)} of {holding} is still booting: {_BOOTING}")
        machine.sleep(min(WAIT_SECONDS, left))
    # The holder is back, and uses the resources now. With a label, a new agent process of the
    # session takes the holding over, as acquire does.
    touched = sorted(
        store.touch_holding(next(iter(leases.values())).lease_id, owner),
        key=lambda lease: lease.resource,
    )
    if args.json:
        _print_json(
            {"schema": OUTPUT_SCHEMA, "leases": [_held_json(lease) for lease in touched]}
        )
    else:
        _print_held(touched)
    return 0


def _cmd_touch(args: argparse.Namespace) -> int:
    if (args.lease is None) == (args.holding is None):
        raise BanksmanError("touch needs --lease, the id of the lease, or --holding, its label")
    config = load_config()
    store, _ = _reaped_store(config)
    owner, session = _owner_process(config, args.owner_pid)
    lease_id = args.lease
    if args.holding is not None:
        lease_id = _labelled(store, owner, args.holding, args.resource, session).lease_id
    # A touch keeps every lease of the holding, so the resource only checks that it is held.
    if args.resource is None:
        store.touch_holding(lease_id, owner, expect=args.expect)
    else:
        store.touch(args.resource, lease_id, owner, expect=args.expect)
    return 0


def _cmd_release(args: argparse.Namespace) -> int:
    named = args.lease is not None or args.holding is not None
    if args.all and (named or args.resource is not None):
        raise BanksmanError("release --all takes no --lease, no --holding, and no --resource")
    if not args.all and not named:
        raise BanksmanError(
            "release needs --lease, the id of the lease, --holding, its label, or --all"
        )
    if args.lease is not None and args.holding is not None:
        raise BanksmanError("release takes --lease or --holding, not both")
    if args.owner_pid is not None and args.lease is not None:
        raise BanksmanError("release --owner-pid needs --all or --holding")
    config = load_config()
    store, _ = _reaped_store(config)
    lease_id = args.lease
    owner = session = None
    if args.holding is not None:
        owner, session = _owner_process(config, args.owner_pid)
        lease_id = _labelled(store, owner, args.holding, args.resource, session).lease_id
    elif args.all:
        owner, session = _owner_process(config, args.owner_pid)
        if owner is None:
            raise BanksmanError(
                "release --all needs the agent process, and none was found: pass --owner-pid, or"
                " release each lease with --resource and --lease"
            )
    # banksman ends only an instance that it started. It decides while the leases are still
    # held: no other banksman process changes the record of an instance that has a held lease.
    end: set[str] = set()
    kept: dict[str, str] = {}
    if args.end:
        for lease in _to_release(store, args, lease_id, owner, session):
            why = _kept_instance(config, lease)
            if why is None:
                end.add(lease.resource)
            else:
                kept[lease.resource] = why
    if args.resource is not None:
        given = store.holding(lease_id).get(args.resource)
        after = store.release(args.resource, lease_id, end=args.resource in end)
        released = [(args.resource, after)]
        given_back = [] if given is None else [given]
    else:
        if args.all:
            assert owner is not None
            leases = store.release_all(owner, session=session, end=end)
        else:
            leases = store.release_holding(lease_id, end=end)
        released = [(lease.resource, after) for lease, after in leases]
        given_back = [lease for lease, _ in leases]
    for resource, after in released:
        print(clean(_released(resource, after, end=resource in end, kept=kept.get(resource))))
    # An instance that the release ends is not recorded as one that runs.
    _adopt(config, [lease for lease in given_back if lease.resource not in end])
    if args.all and not released:
        print(f"Process {owner} holds no lease.")
    return 0


def _to_release(
    store: Store,
    args: argparse.Namespace,
    lease_id: str | None,
    owner: int | None,
    session: Session | None,
) -> list[Lease]:
    """Return the held leases that a release gives back."""
    if args.all:
        assert owner is not None
        return store.held_by(owner, session)
    assert lease_id is not None
    leases = store.holding(lease_id)
    if args.resource is None:
        return list(leases.values())
    return [leases[args.resource]] if args.resource in leases else []


def _kept_instance(config: Config, lease: Lease) -> str | None:
    """Return None when release --end ends the instance of a lease, or why the release leaves
    the instance as it is."""
    kind = config.kinds.get(lease.kind)
    if lease.state == BOOTING and kind is not None and kind.preset in STARTED:
        # A start can still run, and its records do not show yet what it starts, such as a
        # reservation before the tool prints its id. The lease drains until that acquire has
        # ended, and the take-back then decides from the records.
        return None
    try:
        return _not_started(config, lease)
    except BanksmanError as exc:
        return f"banksman cannot tell whether it started the instance, so it leaves it: {exc}"


def _not_started(config: Config, lease: Lease) -> str | None:
    """Return None when the records say that banksman started the instance of a lease, or why
    banksman leaves the instance as it is. Raise when a record cannot be read."""
    kind = config.kinds.get(lease.kind)
    if kind is not None and kind.preset == ANDROID_EMULATOR:
        machine = Machine()
        entry = emulator.load(kind, machine).get(lease.resource)
        if entry is not None and entry.created:
            return None
        if entry is None and lease.resource not in emulator.by_avd(machine.commands()):
            return "Its emulator does not run, so there is nothing to end"
        return "banksman did not start its emulator, so it leaves it running"
    if kind is not None and kind.preset == ANDROID_REMOTE:
        if lease.handle is None:
            return "It has no reservation, so there is nothing to end"
        session = remote.load_sessions(kind).get(lease.handle)
        if session is not None and session.created:
            return None
        return f"banksman did not create its reservation {lease.handle}, so it keeps it"
    return "banksman did not start its instance, so it leaves it as it is"


def _adopt(config: Config, leases: Sequence[Lease]) -> None:
    """Record each instance that still runs when its lease ends, for the presets that start
    their instances, so that it is not unmanaged when it is free.

    The holder started it under the lease, or banksman did. A failure only leaves the instance
    unmanaged, so it does not fail the release.
    """
    for lease in leases:
        kind = config.kinds.get(lease.kind)
        if kind is None or kind.preset not in STARTED:
            continue
        try:
            if kind.preset == ANDROID_EMULATOR:
                emulator.adopt(kind, lease.resource)
            elif lease.handle is not None:
                remote.adopt(kind, lease.resource, lease.handle)
        except BanksmanError as exc:
            _warn(f"cannot record that {lease.resource} runs, so it is unmanaged now: {exc}")


def _labelled(
    store: Store,
    owner: int | None,
    label: str,
    resource: str | None,
    session: Session | None = None,
) -> Lease:
    """Return a held lease of the holding with this label of the owner process or of its
    session: the lease of `resource`, or any lease of the holding."""
    return _labelled_leases(
        store, owner, label, [] if resource is None else [resource], session
    )[0]


def _labelled_leases(
    store: Store,
    owner: int | None,
    label: str,
    resources: Sequence[str],
    session: Session | None = None,
) -> list[Lease]:
    """Return the held leases of the holding with this label of the owner process or of its
    session (see `Session.continues`): the leases of `resources`, in their order, or every lease
    of the holding, in the order of the resources."""
    if owner is None:
        raise BanksmanError(_no_agent("--holding"))
    leases = store.labelled(owner, label, session)
    if not leases:
        raise NotHeld(f"process {owner} has no held holding with the label {label}")
    for resource in resources:
        if resource not in leases:
            raise NotHeld(f"the holding {label} has no held lease on {resource}")
    return [leases[resource] for resource in dict.fromkeys(resources or sorted(leases))]


def _no_agent(flag: str) -> str:
    # Without an owner process, every caller of the user would share one label.
    return (
        f"{flag} needs the agent process, and none was found: pass --owner-pid, or use --lease"
        " with the id of the lease"
    )


def _owner_process(config: Config, owner_pid: int | None) -> tuple[int | None, Session | None]:
    """Return the owner process whose leases the caller acts on, and the session that continues
    the leases of its earlier processes.

    The owner process is the nearest agent process, as for a new lease: after a restart of the
    agent, a touch records its new process, so that the lease does not end with the earlier one.
    banksman does not know the session of a process that the caller names, so with `owner_pid`,
    the pid alone counts.
    """
    if owner_pid is not None:
        return owner_pid, None
    table = Machine().process_table()
    pid, agent = find_agent(table, config.holder.agents, os.getpid(), os.environ)
    return pid, session_of(agent, os.environ)


def _released(
    resource: str, drained: Lease | None, *, end: bool = False, kept: str | None = None
) -> str:
    """Return what a release did. `end` says that the release ends the instance, and `kept` why
    it leaves the instance as it is, when the holder asked for the end."""
    if drained is None:
        done = "banksman ended its instance, and it is free" if end else "it is free"
    elif drained.state == QUARANTINED:
        why = (
            "its scripts still ran at the drain deadline"
            if drained.users
            else "its instance did not end"
        )
        done = f"{why}, so it is quarantined until the operator releases it"
    else:
        waits = []
        if drained.users:
            waits.append(f"its scripts have ended: {_processes(drained.users)}")
        if drained.reaper_pid is not None:
            waits.append(f"banksman process {drained.reaper_pid} has ended its reset")
        if end:
            # A start or a reset of another process still runs, and banksman ends the instance
            # only when that start was its own.
            maybe = ", if it started it" if drained.reaper_pid is not None else ""
            waits.append(f"banksman has ended its instance{maybe}")
        done = f"it is free when {', and '.join(waits)}"
    text = f"Released {resource}: {done}."
    return text if kept is None else f"{text} {kept}."


def _cmd_admin_release(args: argparse.Namespace) -> int:
    store, _ = _reaped_store()
    removed, running = store.force_release(args.resource)
    if isinstance(removed, Lease):
        print(clean(f"Released {args.resource}: its lease was {removed.state}."))
    else:
        print(clean(f"Released {args.resource}: its lease file could not be read."))
    if running:
        print(
            clean(f"banksman: scripts of {args.resource} still run: {_processes(running)}"),
            file=sys.stderr,
        )
    return 0


def _cmd_admin_tag(args: argparse.Namespace) -> int:
    config = load_config()
    path = default_inventory_path()
    inventory = load_inventory(path)
    updated = add_tags(inventory, args.pairs)
    for tag in dict.fromkeys(tag for tag, _ in args.pairs):
        print(clean(f"Tag {tag}: {', '.join(updated.tags[tag])}"))
    # A pattern can name a device that is not plugged in yet, so a pattern that matches nothing
    # is only a warning. It is often a typing error in a serial number.
    names = _permitted_names(config, updated)
    for tag, pattern in dict.fromkeys(args.pairs):
        if not any(matches((pattern,), name) for name in names):
            print(
                clean(
                    f"Warning: the pattern {pattern} of the tag {tag} matches no resource that"
                    " agents may use."
                )
            )
    return _write_tags(inventory, updated, path)


def _cmd_admin_untag(args: argparse.Namespace) -> int:
    path = default_inventory_path()
    inventory = load_inventory(path)
    updated = remove_tags(inventory, args.removals)
    for tag in dict.fromkeys(tag for tag, _ in args.removals):
        if tag in updated.tags:
            print(clean(f"Tag {tag}: {', '.join(updated.tags[tag])}"))
        else:
            print(clean(f"Tag {tag}: removed"))
    return _write_tags(inventory, updated, path)


def _permitted_names(config: Config, inventory: Inventory) -> set[str]:
    """Return the names of the resources that agents may use: the allowed instances of the
    inventory, and the instances that the configuration declares."""
    names = {name for decisions in inventory.kinds.values() for name in decisions.allowed}
    for kind in config.kinds.values():
        if not kind.discovered:
            names.update(kind.instances())
    return names


def _write_tags(inventory: Inventory, updated: Inventory, path: Path) -> int:
    if updated.tags == inventory.tags:
        print("The inventory has these tags already. Nothing was written.")
        return 0
    save_inventory(updated, path)
    print(f"Wrote {path}.")
    return 0


def _cmd_admin_gradle_init(args: argparse.Namespace) -> int:
    # banksman does not write the files itself: ~/.gradle belongs to Gradle and to the operator.
    sys.stdout.write(printed.build_slot() if args.build_slot else printed.gradle_init())
    return 0


def _cmd_admin_gradle_guard(args: argparse.Namespace) -> int:
    # As for the build slots: ~/.gradle belongs to Gradle and to the operator.
    sys.stdout.write(printed.gradle_guard() if args.part else printed.gradle_guard_init())
    return 0


def _cmd_admin_adb_shim(args: argparse.Namespace) -> int:
    # banksman does not install the wrapper itself: the operator chooses where it goes on the
    # PATH.
    adb = android.adb_path(load_config().android)
    if not os.path.isfile(adb):
        _warn(f"{adb} does not exist. Set sdk in [android] to the Android SDK")
    sys.stdout.write(printed.adb_shim(adb))
    return 0


def _cmd_admin_reap_agent(args: argparse.Namespace) -> int:
    # banksman does not install the job itself: ~/Library/LaunchAgents and the crontab belong to
    # the operator.
    sys.stdout.write(job.printed(job.program(sys.argv[0])))
    return 0


def _cmd_admin_doctor(args: argparse.Namespace) -> int:
    shell = doctor.Shell(doctor.home_directory(), os.environ.get("PATH", ""), sys.argv[0])
    checks = doctor.run(shell)
    if args.json:
        _print_json(
            {
                "schema": OUTPUT_SCHEMA,
                "version": __version__,
                "checks": [
                    {
                        "check": check.name,
                        "status": check.status,
                        "detail": clean(check.detail),
                        "fix": None if check.fix is None else clean(check.fix),
                    }
                    for check in checks
                ],
            }
        )
    else:
        print(doctor.report(checks))
    return 1 if doctor.failed(checks) else 0


_ALLOWED_BEFORE = "allowed before"
_REFUSED_BEFORE = "refused before"
_NEW = "new"
# What the tables of discover show of what the inventory said before. The JSON keeps the words
# above.
_BEFORE = {_ALLOWED_BEFORE: "allowed", _REFUSED_BEFORE: "refused", _NEW: "new"}
# The facts that discover shows in a column of their own, in this order. The other facts go in
# the details, except those below.
_COLUMNS = (("form", "FORM"), ("api", "API"), ("image", "IMAGE"), ("model", "MODEL"))
_COLUMN_KEYS = frozenset(key for key, _ in _COLUMNS)
# Facts that the tables leave out, so that a row fits in a terminal: they repeat the name or a
# column, or they say what the instance does now rather than what it is. --json shows them.
_LEFT_OUT = frozenset(
    {
        KIND,
        PAID,
        HANDLE,
        ENDS,
        android.INPUT_AGE,
        "avd",
        "serial",
        "running",
        "display_name",
        "manufacturer",
        "codename",
    }
)
_MAX_WIDTH = 100


@dataclass
class _Choice:
    """An instance or an account that discover shows, and whether it is selected."""

    name: str
    selected: bool
    # What the inventory said before: "allowed before", "refused before", or "new".
    before: str
    # The kind of an instance; None for an account.
    kind: str | None = None
    instance: Instance | None = None
    # The instances that an account is signed in on.
    hosts: tuple[str, ...] = ()


def _cmd_admin_discover(args: argparse.Namespace) -> int:
    config = load_config()
    kinds = _discovered_kinds(config, args.kind)
    interactive = not (args.yes or args.json)
    if interactive and not _is_terminal():
        raise BanksmanError(
            "standard input is not a terminal: use --yes to take the selection without"
            " questions, or --json to see it"
        )
    path = default_inventory_path()
    inventory = load_inventory(path)
    found = _discover_all(config, kinds, inventory)
    instances = [
        _Choice(
            name=instance.name,
            selected=preselected(
                inventory.kinds.get(each.kind, Decisions()),
                instance.name,
                config.kinds[each.kind].preselect,
                args.all,
            ),
            before=_before(inventory.kinds.get(each.kind, Decisions()), instance.name),
            kind=each.kind,
            instance=instance,
        )
        for each in found
        for instance in each.instances
    ]
    if not args.json:
        _print_found(found, instances)
    if interactive and instances:
        _choose(instances, "instances", lambda: _print_found(found, instances, notes=False))
    chosen = [choice for choice in instances if choice.selected]
    # The names typed for the hidden accounts of an instance that this run sees are replaced:
    # an instance that is not selected, or whose accounts changed, keeps none.
    seen = {choice.name for choice in instances}
    hidden = {name: typed for name, typed in inventory.hidden.items() if name not in seen}
    hidden.update(_hidden_names(chosen, inventory, interactive))
    known = replace(inventory, hidden=hidden)
    hosts: dict[str, list[str]] = {}
    for choice in chosen:
        for account in accounts_of(_instance(choice), known) or ():
            hosts.setdefault(account, []).append(choice.name)
    accounts = [
        _Choice(
            name=account,
            selected=preselected(inventory.accounts, account, config.account_preselect, args.all),
            before=_before(inventory.accounts, account),
            hosts=tuple(on),
        )
        for account, on in sorted(hosts.items())
    ]
    if accounts and not args.json:
        print("\nAccounts on the selected instances:")
        _print_accounts(accounts)
    if interactive and accounts:
        _choose(accounts, "accounts", lambda: _print_accounts(accounts))
    updated = Inventory(
        kinds={
            **inventory.kinds,
            **{
                kind.name: decide(
                    inventory.kinds.get(kind.name, Decisions()),
                    [choice.name for choice in instances if choice.kind == kind.name],
                    [choice.name for choice in chosen if choice.kind == kind.name],
                    refuse_unselected=interactive,
                )
                for kind in kinds
            },
        },
        accounts=decide(
            inventory.accounts,
            [choice.name for choice in accounts],
            [choice.name for choice in accounts if choice.selected],
            refuse_unselected=interactive,
        ),
        tags=inventory.tags,
        hidden=hidden,
    )
    shown = {(choice.kind, choice.name) for choice in instances}
    missing = [
        (kind.name, name)
        for kind in kinds
        for name in inventory.kinds.get(kind.name, Decisions()).allowed
        if (kind.name, name) not in shown
    ]
    outside = [
        choice
        for choice in chosen
        if _outside(choice, config.kinds[choice.kind].preselect)  # type: ignore[index]
    ] + [choice for choice in accounts if _outside(choice, config.account_preselect)]
    if not args.json:
        _print_summary(updated, kinds, chosen, accounts, missing, outside)
    write = args.yes or (interactive and _confirm(f"Write {path}?"))
    if write:
        save_inventory(updated, path)
    if args.json:
        _print_json(
            {
                "schema": OUTPUT_SCHEMA,
                "inventory_path": str(path),
                "written": write,
                "instances": [_instance_json(choice, updated) for choice in instances],
                "accounts": [
                    {"name": choice.name, "on": list(choice.hosts), "selected": choice.selected}
                    for choice in accounts
                ],
                "notes": [
                    {"kind": each.kind, "note": note} for each in found for note in each.notes
                ],
                "missing": [{"kind": kind, "name": name} for kind, name in missing],
                "outside_patterns": [
                    {"kind": choice.kind, "name": choice.name} for choice in outside
                ],
                "inventory": {
                    "kinds": {
                        name: {"allowed": list(each.allowed), "refused": list(each.refused)}
                        for name, each in sorted(updated.kinds.items())
                    },
                    "accounts": {
                        "allowed": list(updated.accounts.allowed),
                        "refused": list(updated.accounts.refused),
                    },
                    "tags": {tag: list(patterns) for tag, patterns in sorted(updated.tags.items())},
                    "hidden_accounts": {
                        name: {"names": list(typed.names), "state": typed.state}
                        for name, typed in sorted(updated.hidden.items())
                    },
                },
            }
        )
    else:
        print(f"Wrote {path}." if write else "Nothing was written.")
        # After the write: a tag that the operator adds while the question waits would be lost
        # when discover writes the tags that it read at its start.
        _print_untagged(updated if write else inventory, kinds)
    return 0


def _hidden_names(
    chosen: Sequence[_Choice], inventory: Inventory, interactive: bool
) -> dict[str, HiddenNames]:
    """Return the names for the hidden accounts on the selected instances: typed now, or kept
    from the inventory while the state of the accounts is the same.

    An instance without a state cannot show that its accounts changed, so it gets no names.
    """
    typed = {}
    for choice in chosen:
        instance = _instance(choice)
        if instance.accounts is None or not instance.hidden or instance.state is None:
            continue
        kept = inventory.typed_names(choice.name, instance.hidden, instance.state)
        if interactive:
            changed = kept is None and choice.name in inventory.hidden
            names = _ask_hidden_names(choice.name, instance, kept, changed)
        else:
            names = kept
        if names is not None:
            typed[choice.name] = HiddenNames(names, instance.state)
    return typed


def _ask_hidden_names(
    name: str, instance: Instance, kept: tuple[str, ...] | None, changed: bool
) -> tuple[str, ...] | None:
    """Ask for the address of each hidden account on an instance. Return None when the person
    types none, so that the accounts on the instance stay unknown.

    `changed` says that the addresses typed before do not count, because the accounts changed.
    """
    count = instance.hidden
    print()
    if kept is not None:
        answer = _ask(
            clean(
                f"{name} hides the names of its accounts. Keep the addresses {', '.join(kept)}"
                " that were typed for them? [Y/n] "
            )
        )
        if answer.strip().lower() not in ("n", "no"):
            return kept
    accounts = "1 account" if count == 1 else f"{count} accounts"
    before = (
        " The addresses typed before do not count, because an account on it changed since then."
        if changed
        else ""
    )
    _say(
        f"{name} hides the names of {accounts}.{before} Type the address of each, as the"
        " settings of the device show it. banksman cannot check the addresses: it checks only"
        f" their number, and it stops using them when an account on {name} is added, removed,"
        " or changed. Press Enter without an address to leave the accounts unknown."
    )
    names: list[str] = []
    while len(names) < count:
        answer = _ask(f"Account {len(names) + 1} of {count}: ").strip()
        if not answer:
            return None
        if not valid_address(answer):
            print(f"That is not an address. Type {ADDRESS_RULE}")
        elif answer in names or answer in (instance.accounts or ()):
            print(f"{answer} is typed already.")
        else:
            names.append(answer)
    return tuple(names)


def _discovered_kinds(config: Config, only: str | None) -> list[Kind]:
    kinds = [kind for kind in config.kinds.values() if kind.discovered]
    if only is not None:
        kinds = [kind for kind in kinds if kind.name == only]
        if not kinds:
            raise BanksmanError(
                f"the configuration declares no kind {only} with discover or a preset"
            )
    if not kinds:
        raise BanksmanError(
            "no kind gets its instances from discovery: give a kind discover or a preset in"
            " the configuration"
        )
    return kinds


def _discover_all(config: Config, kinds: Sequence[Kind], inventory: Inventory) -> list[Found]:
    # Each resource has one lease file, so a name can belong to only one kind. A name that the
    # inventory already has under another kind stays there, also when a person refused it:
    # otherwise a scan of a second kind would offer a refused device again.
    decided = {
        name: kind
        for kind, decisions in inventory.kinds.items()
        for name in (*decisions.allowed, *decisions.refused)
    }
    owners = {name: kind.name for kind in config.kinds.values() for name in kind.instances()}
    found = []
    for kind in kinds:
        renewed = _renew_catalogue(kind, config) if kind.preset == ANDROID_REMOTE else []
        each = discover(kind, config)
        instances, notes = [], [*renewed, *each.notes]
        for instance in each.instances:
            other = decided.get(instance.name)
            if other is not None and other != kind.name:
                notes.append(
                    f"{instance.name} is an instance of kind {other} in the inventory, so it is"
                    " left out"
                )
                continue
            other = owners.setdefault(instance.name, kind.name)
            if other == kind.name:
                instances.append(instance)
            else:
                notes.append(
                    f"{instance.name} is also an instance of kind {other}, so it is left out"
                )
        found.append(Found(each.kind, tuple(instances), tuple(notes)))
    return found


def _renew_catalogue(kind: Kind, config: Config) -> list[str]:
    """Fetch the catalogue of models of a remote kind again, and list the reservations of the
    account. Return what happened, as notes for the operator."""
    notes = []
    try:
        count = remote.renew_catalogue(kind, config.android)
        notes.append(f"the catalogue has {count} models now")
    except BanksmanError as exc:
        notes.append(f"cannot renew the catalogue of models, so the earlier one is used: {exc}")
    try:
        for each in remote.reservations(kind, config.android):
            notes.append(
                f"the account has the reservation {each.handle} of {each.model}"
                f" ({each.codename}/{each.api}): {each.state}, until {each.expires}"
            )
    except BanksmanError as exc:
        notes.append(f"cannot list the reservations of the account: {exc}")
    return [note_text(note) for note in notes]


def _before(decisions: Decisions, name: str) -> str:
    if name in decisions.allowed:
        return _ALLOWED_BEFORE
    if name in decisions.refused:
        return _REFUSED_BEFORE
    return _NEW


def _outside(choice: _Choice, patterns: Sequence[str]) -> bool:
    """Whether this run selects a name that the preselect patterns do not match.

    Only a kind, or [accounts], with patterns says what it expects. A name that was allowed
    before is selected because of that decision, not because of this run.
    """
    return (
        choice.selected
        and choice.before != _ALLOWED_BEFORE
        and bool(patterns)
        and not matches(patterns, choice.name)
    )


def _print_found(
    found: Sequence[Found], instances: Sequence[_Choice], *, notes: bool = True
) -> None:
    """Print one table for each kind. The numbers go on from one table to the next, so that a
    person switches any instance by its number. Without `notes`, the notes of discovery are
    left out, as when the tables are printed again after a switch."""
    numbered = list(enumerate(instances, 1))
    for index, each in enumerate(found):
        rows = [(number, choice) for number, choice in numbered if choice.kind == each.kind]
        common = _common_facts([_instance(choice) for _, choice in rows])
        shared = f", each with {_facts_text(common)}" if common else ""
        if index:
            print()
        print(clean(f"Kind {each.kind}: {len(each.instances)} found{shared}"))
        for note in each.notes if notes else ():
            print(clean(f"  note: {note}"))
        if rows:
            _print_instances(rows, common)


def _print_instances(rows: Sequence[tuple[int, _Choice]], common: Mapping[str, FactValue]) -> None:
    instances = [_instance(choice) for _, choice in rows]
    columns = [
        (key, title) for key, title in _COLUMNS if any(key in each.facts for each in instances)
    ]
    lines = []
    for (number, choice), instance in zip(rows, instances):
        details = [
            f"{key}={console.fact_text(value)}"
            for key, value in sorted(instance.facts.items())
            if _is_detail(key) and key not in common
        ]
        if instance.facts.get(PAID) is True:
            details.insert(0, "paid")
        if instance.note:
            details.append(f"note: {instance.note}")
        lines.append(
            [
                _mark(choice),
                str(number),
                choice.name,
                _BEFORE[choice.before],
                *(_column_text(instance.facts, key) for key, _ in columns),
                _accounts_text(instance),
                "  ".join(details),
            ]
        )
    header = ["", "#", "NAME", "BEFORE", *(title for _, title in columns), "ACCOUNTS", "DETAILS"]
    if not any(line[-1] for line in lines):
        header.pop()
        lines = [line[:-1] for line in lines]
    _print_table(header, lines)


def _accounts_text(instance: Instance) -> str:
    if instance.accounts is None:
        return "?"
    if not instance.hidden:
        return str(len(instance.accounts))
    shown = f"{len(instance.accounts)}+" if instance.accounts else ""
    return f"{shown}{instance.hidden} hidden"


def _print_accounts(accounts: Sequence[_Choice]) -> None:
    rows = [
        [_mark(choice), str(number), choice.name, _BEFORE[choice.before], ", ".join(choice.hosts)]
        for number, choice in enumerate(accounts, 1)
    ]
    _print_table(["", "#", "ACCOUNT", "BEFORE", "ON"], rows)


def _instance(choice: _Choice) -> Instance:
    assert choice.instance is not None
    return choice.instance


def _mark(choice: _Choice) -> str:
    return "[x]" if choice.selected else "[ ]"


def _common_facts(instances: Sequence[Instance]) -> dict[str, FactValue]:
    """Return the facts of the details that every instance has, with one value, when there are
    several instances. The title of the table names them once."""
    if len(instances) < 2:
        return {}
    first, *others = instances
    return {
        key: value
        for key, value in sorted(first.facts.items())
        if _is_detail(key)
        and all(
            key in other.facts and console.fact_text(other.facts[key]) == console.fact_text(value)
            for other in others
        )
    }


def _is_detail(key: str) -> bool:
    return key not in _LEFT_OUT and key not in _COLUMN_KEYS


def _column_text(facts: Mapping[str, FactValue], key: str) -> str:
    if key not in facts:
        return ""
    if key == "model":
        return console.model_text(facts) or ""
    return console.fact_text(facts[key])


def _facts_text(facts: Mapping[str, FactValue]) -> str:
    return " ".join(f"{key}={console.fact_text(value)}" for key, value in facts.items())


def _choose(choices: list[_Choice], what: str, show: Callable[[], None]) -> None:
    numbers = set(range(1, len(choices) + 1))
    while True:
        answer = _ask(
            f"Switch {what} by number (for example: 1 3), or type all or none. Press Enter to"
            " go on: "
        ).strip().lower()
        if not answer:
            return
        if answer in ("all", "none"):
            for choice in choices:
                choice.selected = answer == "all"
        else:
            try:
                picked = {int(word) for word in answer.replace(",", " ").split()}
            except ValueError:
                picked = set()
            if not picked or not picked <= numbers:
                print(f"Type numbers from 1 to {len(choices)}, all, or none.")
                continue
            for number in picked:
                choices[number - 1].selected = not choices[number - 1].selected
        show()


def _print_summary(
    updated: Inventory,
    kinds: Sequence[Kind],
    chosen: Sequence[_Choice],
    accounts: Sequence[_Choice],
    missing: Sequence[tuple[str, str]],
    outside: Sequence[_Choice],
) -> None:
    print()
    for kind in kinds:
        allowed = updated.kinds.get(kind.name, Decisions()).allowed
        _say(f"Kind {kind.name}: agents may use {_names(allowed)}.")
    _say(f"Accounts: agents may use {_names(updated.accounts.allowed)}.")
    for kind_name, names in _by_kind(missing).items():
        if len(names) == 1:
            _say(f"{names[0]} (kind {kind_name}) is allowed but not offered now. It stays allowed.")
        else:
            _say(
                f"{_names(names)} (kind {kind_name}) are allowed but not offered now. They stay"
                " allowed."
            )
    for choice in chosen:
        instance = _instance(choice)
        if instance.accounts is None or not instance.hidden:
            continue
        if instance.state is None:
            _say(
                f"{choice.name} hides the names of its accounts and shows no history of them, so"
                " banksman cannot tell when they change. It is not offered for work that needs"
                " an account."
            )
        elif accounts_of(instance, updated) is None:
            _say(
                f"{choice.name} hides the names of its accounts, and no addresses are typed for"
                " them, so it is not offered for work that needs an account. banksman admin"
                " discover asks for them in a terminal, without --yes."
            )
        else:
            _say(
                f"banksman uses the addresses typed for the hidden accounts on {choice.name} until"
                " an account on it is added, removed, or changed. It cannot check the addresses."
            )
    unknown = _by_kind(
        (choice.kind, choice.name)
        for choice in chosen
        if choice.kind is not None
        and accounts_of(_instance(choice), updated) is None
        and not _instance(choice).hidden
    )
    for kind_name, names in unknown.items():
        if len(names) == 1:
            _say(
                f"The accounts on {names[0]} are not known, so it is not offered for work that"
                " needs an account."
            )
        else:
            _say(
                f"The accounts on {len(names)} instances of kind {kind_name} are not known (? in"
                " the ACCOUNTS column), so they are not offered for work that needs an account."
            )
    shared: dict[tuple[str, ...], list[str]] = {}
    for choice in accounts:
        if choice.selected and len(choice.hosts) > 1:
            shared.setdefault(choice.hosts, []).append(choice.name)
    for hosts, names in shared.items():
        if len(names) == 1:
            _say(
                f"Warning: {names[0]} is signed in on {', '.join(hosts)}. Runs that need it wait"
                " for each other; give each instance its own account to avoid that."
            )
        else:
            _say(
                f"Warning: {len(names)} accounts are signed in on {', '.join(hosts)}:"
                f" {_names(names)}. Runs that need them wait for each other; give each instance"
                " its own accounts to avoid that."
            )
    # Leaving an account out stops banksman from leasing it, not an agent from using the apps
    # in which it is signed in.
    refused = {choice.name for choice in accounts if not choice.selected}
    exposed: dict[str, int] = {}
    for choice in chosen:
        count = sum(account in refused for account in accounts_of(_instance(choice), updated) or ())
        if count:
            exposed[choice.name] = count
    if len(exposed) == 1:
        ((name, count),) = exposed.items()
        signed_in, which = (
            ("1 account that agents may not use is", "that account is")
            if count == 1
            else (f"{count} accounts that agents may not use are", "those accounts are")
        )
        _say(
            f"Warning: agents may use {name}, and {signed_in} signed in on it. An agent that"
            f" holds it can still open the apps in which {which} signed in."
        )
    elif exposed:
        listed = ", ".join(f"{name} ({count})" for name, count in exposed.items())
        _say(
            f"Warning: agents may use {len(exposed)} instances on which accounts that agents may"
            f" not use are signed in: {listed}. An agent that holds one of them can still open"
            " the apps in which those accounts are signed in."
        )
    for kind_name, names in _by_kind(
        (choice.kind, choice.name) for choice in outside if choice.kind is not None
    ).items():
        if len(names) == 1:
            _say(
                f"Warning: {names[0]} (kind {kind_name}) is selected, but no preselect pattern"
                " matches it."
            )
        else:
            _say(
                f"Warning: {_names(names)} (kind {kind_name}) are selected, but no preselect"
                " pattern matches them."
            )
    names = [choice.name for choice in outside if choice.kind is None]
    if len(names) == 1:
        _say(f"Warning: the account {names[0]} is selected, but no preselect pattern matches it.")
    elif names:
        _say(
            f"Warning: the accounts {_names(names)} are selected, but no preselect pattern"
            " matches them."
        )


def _print_untagged(inventory: Inventory, kinds: Sequence[Kind]) -> None:
    """Name the allowed devices without a tag. A device is named by its serial number, which says
    nothing to a person who asks an agent for "the S24+"."""
    for kind in kinds:
        if kind.preset != ANDROID_DEVICE:
            continue
        allowed = inventory.kinds.get(kind.name, Decisions()).allowed
        untagged = [name for name in allowed if not inventory.tags_of(name)]
        if untagged:
            subject = (
                f"{untagged[0]} (kind {kind.name}) has"
                if len(untagged) == 1
                else f"{_names(untagged)} (kind {kind.name}) have"
            )
            _say(
                f"{subject} no tag. Give each device a tag with the name that people use for it,"
                " so that an agent can ask for it with --where tag=<tag>: banksman admin tag"
                f" <tag>={untagged[0]}"
            )


def _by_kind(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for kind, name in pairs:
        grouped.setdefault(kind, []).append(name)
    return grouped


def _say(text: str) -> None:
    """Print a sentence of the summary, wrapped between names, so that a long list of names
    stays readable in a terminal."""
    print(
        textwrap.fill(
            clean(text),
            _width(),
            subsequent_indent="  ",
            break_long_words=False,
            break_on_hyphens=False,
        )
    )


def _width() -> int:
    if not sys.stdout.isatty():
        return _MAX_WIDTH
    return max(40, min(_MAX_WIDTH, shutil.get_terminal_size((_MAX_WIDTH, 24)).columns))


def _names(names: Sequence[str]) -> str:
    return ", ".join(names) if names else "none"


def _instance_json(choice: _Choice, inventory: Inventory) -> dict[str, object]:
    instance = _instance(choice)
    return {
        "kind": choice.kind,
        "name": choice.name,
        "selected": choice.selected,
        "before": choice.before,
        "facts": dict(instance.facts),
        # Only whether the accounts are known: the addresses of an instance that is not
        # selected are often personal, so only the accounts list shows addresses, and only
        # those on the selected instances.
        "accounts_known": accounts_of(instance, inventory) is not None,
        "hidden_accounts": instance.hidden,
        "note": instance.note,
    }


def _is_terminal() -> bool:
    return sys.stdin.isatty()


def _ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        raise BanksmanError("no answer, so nothing was written") from None


def _confirm(question: str) -> bool:
    return _ask(clean(f"{question} [y/N] ")).strip().lower() in ("y", "yes")


_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "status": _cmd_status,
    "watch": _cmd_watch,
    "log": _cmd_log,
    "whoami": _cmd_whoami,
    "held": _cmd_held,
    "agent-guide": _cmd_agent_guide,
    "reap": _cmd_reap,
    "enter": _cmd_enter,
    "check": _cmd_check,
    "leave": _cmd_leave,
    "run": _cmd_run,
    "acquire": _cmd_acquire,
    "wait": _cmd_wait,
    "touch": _cmd_touch,
    "release": _cmd_release,
    "admin release": _cmd_admin_release,
    "admin discover": _cmd_admin_discover,
    "admin gradle-init": _cmd_admin_gradle_init,
    "admin adb-shim": _cmd_admin_adb_shim,
    "admin gradle-guard": _cmd_admin_gradle_guard,
    "admin reap-agent": _cmd_admin_reap_agent,
    "admin tag": _cmd_admin_tag,
    "admin untag": _cmd_admin_untag,
    "admin doctor": _cmd_admin_doctor,
}


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["guard"]:
        return guard.main(arguments[1:])
    _start_trace(arguments)
    status = None
    error = None
    try:
        status = _main(arguments)
        return status
    except SystemExit as exc:
        # argparse exits on a usage error, after it printed the error.
        status = exc.code if isinstance(exc.code, int) else 0 if exc.code is None else 1
        raise
    except BaseException as exc:
        error = trace.error_text(exc)
        raise
    finally:
        trace.finish(status, error)


def _start_trace(arguments: Sequence[str]) -> None:
    """Start the trace of the command when the operator turned it on.

    A configuration that does not load turns nothing on: the command says why it fails itself.
    """
    try:
        config = load_config()
    except (BanksmanError, OSError):
        return
    if not config.log.trace:
        return
    trace.start(arguments)
    with contextlib.suppress(BanksmanError, OSError):
        trace.caller(find_holder(Machine().process_table(), config.holder))


def _main(arguments: list[str]) -> int:
    parser = _build_parser()
    args = parser.parse_args(arguments)
    if args.command == "version":
        return _cmd_version(args)
    name = args.command if args.command != "admin" else f"admin {args.admin_command}"
    command = _COMMANDS.get(name)
    if command is None:
        parser.print_help()
        return 2
    if name == "admin doctor":
        # The doctor changes nothing, and creates no file: it only shows whether the trace is on.
        trace.cancel()
    try:
        return command(args)
    except NotHeld as exc:
        print(f"banksman: the lease is lost: {clean(str(exc))}", file=sys.stderr)
        return EXIT_LOST
    except Busy as exc:
        print(f"banksman: {clean(str(exc))}", file=sys.stderr)
        return EXIT_BUSY
    except (BanksmanError, OSError) as exc:
        print(f"banksman: {clean(str(exc))}", file=sys.stderr)
        return 1
