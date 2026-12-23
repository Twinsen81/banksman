"""What `status` and `watch` show: every resource, who holds it, and when it can be free.

The functions here work on plain data and print nothing, so that `status`, `watch`, and the
JSON show the same thing.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

from banksman.android import INPUT_AGE
from banksman.discovery import ENDS, FactValue, handle_of, serial_of
from banksman.history import (
    ACQUIRE,
    EVERY_DEVICE,
    FORCE_RELEASE,
    GRADLE,
    GUARD,
    LOST,
    NOT_LEASED,
    OTHER_HOLDER,
    QUARANTINE,
    RELEASE,
    UNREADABLE,
    VOID,
    WARNED,
    Event,
)
from banksman.identity import StartedBy
from banksman.lease import (
    DRAINING,
    FREE_TIMEOUT,
    MAX_EMULATORS,
    RELEASED_END,
    UNUSED,
    VOID_REASONS,
    Lease,
    User,
    free_by,
)
from banksman.request import Search
from banksman.sanitize import clean
from banksman.store import Snapshot

FREE = "free"
# An instance without a lease that runs, but that banksman did not start: a person or a program
# outside banksman uses it.
UNMANAGED = "unmanaged"
# An allowed instance that discovery does not find now, for example an unplugged phone.
ABSENT = "absent"
UNREADABLE = "unreadable"
# The facts that the console shows, and those of them that the table shows in columns of their
# own. The manufacturer and the model let an agent find the device that a person names. The
# others are for requests.
SHOWN_FACTS = ("form", "api", "manufacturer", "model", INPUT_AGE)
COLUMN_FACTS = ("form", "api")
NONE = "-"


@dataclass(frozen=True)
class Resource:
    name: str
    kind: str | None
    state: str
    present: bool
    facts: Mapping[str, FactValue] = field(default_factory=dict)
    lease: Lease | None = None
    # Why the lease file cannot be read.
    error: str | None = None
    # The serial in the lease, or for a resource without a lease, the one that discovery found.
    serial: str | None = None
    # Each use costs money.
    paid: bool = False
    # The id of the reservation of a remote device, from the lease or from discovery.
    handle: str | None = None
    # When that reservation ends, in wall-clock time, when discovery knows it.
    ends: float | None = None
    # For an unmanaged instance, the agent process that started it, when banksman finds one.
    started_by: StartedBy | None = None
    # The tags that the operator gave the resource in the inventory.
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Clock:
    """Now, in awake time and in wall-clock time.

    Lease deadlines count awake time. A deadline is shown as the time of day at which it comes
    if the machine does not sleep before then.
    """

    awake: float
    wall: float

    def wall_time(self, awake: float) -> float:
        return self.wall + (awake - self.awake)


def resources(
    snapshot: Snapshot,
    found: Search,
    paid: Collection[str] = (),
    tags: Callable[[str], tuple[str, ...]] = lambda name: (),
) -> list[Resource]:
    """Return every resource that agents may use or that has a lease file.

    `found` is a search with one part without clauses: every permitted resource that is present
    now. A resource that discovery finds but that the operator does not permit is never shown,
    because it can be personal, also to the agents that read the JSON. `paid` names the kinds
    whose use costs money, and `tags` gives the tags of a resource, also of an absent one.
    """
    present = {candidate.resource: candidate for candidate in found.candidates[0]}
    absent = {name: kind for kind, name in found.absent}
    shown: dict[str, Resource] = {}
    for lease in snapshot.leases:
        candidate = present.get(lease.resource)
        facts = candidate.facts if candidate is not None else {}
        shown[lease.resource] = Resource(
            lease.resource,
            lease.kind,
            lease.state,
            present=candidate is not None,
            facts=_shown(facts),
            lease=lease,
            serial=lease.serial,
            paid=lease.kind in paid,
            handle=lease.handle or handle_of(facts),
            ends=_ends(facts),
        )
    for entry in snapshot.unreadable:
        candidate = present.get(entry.resource)
        facts = candidate.facts if candidate is not None else {}
        kind = candidate.kind if candidate is not None else absent.get(entry.resource)
        shown[entry.resource] = Resource(
            entry.resource,
            kind,
            UNREADABLE,
            present=candidate is not None,
            facts=_shown(facts),
            error=entry.error,
            serial=serial_of(facts),
            paid=kind in paid,
            handle=handle_of(facts),
            ends=_ends(facts),
        )
    for name, candidate in present.items():
        if name not in shown:
            shown[name] = Resource(
                name,
                candidate.kind,
                UNMANAGED if candidate.unmanaged else FREE,
                True,
                _shown(candidate.facts),
                serial=serial_of(candidate.facts),
                paid=candidate.paid,
                handle=handle_of(candidate.facts),
                ends=_ends(candidate.facts),
                started_by=candidate.started_by if candidate.unmanaged else None,
            )
    for name, kind in absent.items():
        if name not in shown:
            shown[name] = Resource(name, kind, ABSENT, False, paid=kind in paid)
    return sorted(
        (replace(each, tags=tags(each.name)) for each in shown.values()),
        key=lambda each: (each.kind is None, each.kind or "", each.name),
    )


def _shown(facts: Mapping[str, FactValue]) -> dict[str, FactValue]:
    return {name: facts[name] for name in SHOWN_FACTS if name in facts}


def model_text(facts: Mapping[str, FactValue]) -> str | None:
    """Return the model with its manufacturer, for example "samsung SM-S926B", or None."""
    if "model" not in facts:
        return None
    text = fact_text(facts["model"])
    maker = facts.get("manufacturer")
    # A device model such as SM-S926B says little without its manufacturer.
    if isinstance(maker, str) and not text.lower().startswith(maker.lower()):
        return f"{maker} {text}"
    return text


def fact_text(value: FactValue) -> str:
    # As a request writes it, for example running=true.
    return str(value).lower() if isinstance(value, bool) else str(value)


def _ends(facts: Mapping[str, FactValue]) -> float | None:
    # A discover hook can set the fact to any text, so only a valid time counts.
    text = facts.get(ENDS)
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    value = moment.timestamp()
    return value if math.isfinite(value) else None


def owner_pids(items: Sequence[Resource]) -> list[int]:
    return sorted(
        {
            each.lease.owner_pid
            for each in items
            if each.lease is not None and each.lease.owner_pid is not None
        }
    )


def status_json(
    items: Sequence[Resource],
    notes: Sequence[str],
    clock: Clock,
    running: Mapping[int, str],
    *,
    verbose: bool,
) -> dict[str, object]:
    return {
        "resources": [_resource_json(each, clock, running, verbose) for each in items],
        "notes": list(notes),
    }


def _resource_json(
    item: Resource, clock: Clock, running: Mapping[int, str], verbose: bool
) -> dict[str, object]:
    shown: dict[str, object] = {
        "resource": item.name,
        "kind": item.kind,
        "state": item.state,
        "present": item.present,
        "paid": item.paid,
        "serial": item.serial,
        "handle": item.handle,
        # When the reservation of a remote device ends. "in" counts wall-clock time, because
        # the service ends the reservation also while the machine sleeps.
        "ends": None
        if item.ends is None
        else {"at": utc(item.ends), "in": round(item.ends - clock.wall)},
        "facts": dict(item.facts),
        "tags": list(item.tags),
        "lease": None if item.lease is None else lease_json(item.lease, clock, running, verbose),
        "started_by": None
        if item.started_by is None
        else {
            "agent": item.started_by.agent,
            "pid": item.started_by.pid,
            "running": item.started_by.running,
        },
    }
    if item.error is not None:
        shown["error"] = item.error
    return shown


def lease_json(
    lease: Lease, clock: Clock, running: Mapping[int, str], verbose: bool = False
) -> dict[str, object]:
    ends = free_by(lease, running)
    shown: dict[str, object] = {
        "resource": lease.resource,
        "kind": lease.kind,
        "state": lease.state,
        "owner": lease.owner,
        "owner_pid": lease.owner_pid,
        "agent": lease.agent,
        "issue": lease.issue,
        "session": lease.session,
        "serial": lease.serial,
        "handle": lease.handle,
        "acquired_at": utc(lease.acquired_at),
        "touched_at": utc(lease.touched_at),
        "free_by": None
        if ends is None
        else {
            "expected": _moment(ends.expected, clock),
            "latest": _moment(ends.latest, clock),
            "abandoned": _moment(ends.abandoned, clock),
        },
        # A draining lease is freed when its scripts end, and quarantined when they still run
        # at this time.
        "drain_deadline": _moment(lease.drain_deadline, clock)
        if lease.state == DRAINING
        else None,
        "void_reason": lease.void_reason,
        "users": users_json(lease.users),
        "accounts": list(lease.accounts),
    }
    # The purpose is the only free text in a lease, and other agents wrote it. JSON is what
    # agents read, so it carries the purpose only when the caller asks for it, and the label of
    # the holding, which another agent chose too.
    if verbose:
        shown["purpose"] = lease.purpose
        shown["label"] = lease.label
    return shown


def _moment(awake: float | None, clock: Clock) -> dict[str, object] | None:
    # "in" is negative when the time has passed, for example an expected end that is overdue.
    if awake is None:
        return None
    return {"at": utc(clock.wall_time(awake)), "in": round(awake - clock.awake)}


def users_json(users: Sequence[User]) -> list[dict[str, object]]:
    return [{"pid": user.pid, "pgid": user.pgid} for user in users]


def processes_text(items: Sequence[object]) -> str:
    """Return, for example, "pid 51234 in group 51240, pid 51300" for scripts or processes."""
    return ", ".join(
        f"pid {item.pid}"  # type: ignore[attr-defined]
        + ("" if item.pgid is None else f" in group {item.pgid}")  # type: ignore[attr-defined]
        for item in items
    )


STATUS_HEADER = (
    "RESOURCE",
    "KIND",
    "SERIAL",
    "FORM",
    "API",
    "MODEL",
    "TAGS",
    "STATE",
    "SINCE",
    "LAST USE",
    "EXPECTED",
    "LATEST",
    "IF ABANDONED",
    "ACCOUNTS",
    "HOLDER",
)


def status_rows(
    items: Sequence[Resource], clock: Clock, running: Mapping[int, str]
) -> list[list[str]]:
    rows = []
    for item in items:
        lease = item.lease
        facts = [str(item.facts[name]) if name in item.facts else NONE for name in COLUMN_FACTS]
        facts += [model_text(item.facts) or NONE, ",".join(item.tags) or NONE]
        serial = item.serial or NONE
        kind = item.kind or NONE
        if item.paid:
            kind = f"{kind} (paid)"
        if lease is None:
            holder = NONE
            if item.error is not None:
                holder = f"lease file: {item.error}"
            elif item.started_by is not None:
                holder = started_text(item.started_by)
            rows.append(
                [item.name, kind, serial, *facts, item.state, NONE, _last_input(item, clock)]
                + [NONE] * 4
                + [holder]
            )
            continue
        ends = free_by(lease, running)
        times = [NONE, NONE, NONE]
        if ends is not None:
            times = [
                NONE if ends.expected is None else _time(clock.wall_time(ends.expected), clock),
                _time(clock.wall_time(ends.latest), clock),
                _time(clock.wall_time(ends.abandoned), clock),
            ]
        rows.append(
            [
                item.name,
                kind,
                serial,
                *facts,
                lease.state,
                _time(lease.acquired_at, clock),
                _time(lease.touched_at, clock),
                *times,
                ",".join(lease.accounts) or NONE,
                holder_label(lease),
            ]
        )
    return rows


def _last_input(item: Resource, clock: Clock) -> str:
    # The input age counts the awake time of the device, so after the machine slept, the time of
    # day is later than the real one, as for the deadlines.
    age = item.facts.get(INPUT_AGE)
    if not isinstance(age, int) or isinstance(age, bool):
        return NONE
    return _time(clock.wall_time(clock.awake - age), clock)


def started_text(started: StartedBy) -> str:
    """Return, for example, "started by claude (pid 4242)" for an unmanaged instance."""
    text = f"started by {started.agent} (pid {started.pid})"
    return text if started.running else f"{text}, which has ended"


def holder_label(lease: Lease | Event) -> str:
    # For example "codex · #123 · verify the tablet layout". Without an issue id, the name of
    # the worktree tells the holders apart.
    owner = lease.owner or ""
    where = lease.issue or os.path.basename(owner) or owner
    return " · ".join(part for part in (lease.agent, where, lease.purpose) if part) or NONE


def _time(wall: float, clock: Clock) -> str:
    moment = time.localtime(wall)
    if time.strftime("%Y-%m-%d", moment) == time.strftime("%Y-%m-%d", time.localtime(clock.wall)):
        return time.strftime("%H:%M", moment)
    return time.strftime("%m-%d %H:%M", moment)


def table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    cells = [[clean(cell) for cell in row] for row in [header, *rows]]
    widths = [max(len(row[column]) for row in cells) for column in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in cells
    )


def utc(timestamp: float) -> str:
    moment = datetime.fromtimestamp(timestamp, timezone.utc)
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def span(seconds: float) -> str:
    """Return a duration such as 45s, 26m, or 1h 20m."""
    seconds = max(0, round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h {minutes % 60}m"


def void_text(reason: str | None) -> str:
    return VOID_REASONS.get(reason or "", "the lease was void")


LOG_HEADER = ("TIME", "EVENT", "RESOURCE", "KIND", "DETAILS", "HOLDER")


def log_rows(events: Sequence[Event]) -> list[list[str]]:
    return [
        [
            _local_time(event.at),
            event.event,
            event.resource,
            event.kind or NONE,
            _details(event),
            NONE if event.owner is None else holder_label(event),
        ]
        for event in events
    ]


COUNT_HEADER = ("COUNT", "FIRST", "LAST", "EVENT", "RESOURCE", "DETAILS", "HOLDER")


def groups(events: Sequence[Event]) -> list[list[Event]]:
    """Group the events by what happened and who caused it, in the order of their first event.

    The events of a group have the same event, action, reason, resource, worktree, and agent. So
    the guard events of a flow that still uses devices without a lease are one group for each
    device, however many adb calls the flow makes. The serial is not in the key: a device has
    one serial over USB and another over Wi-Fi, and an emulator gets another serial when it
    starts again.
    """
    found: dict[tuple[object, ...], list[Event]] = {}
    for event in events:
        key = (
            event.event,
            event.action,
            event.reason,
            event.resource,
            event.owner,
            event.agent,
        )
        found.setdefault(key, []).append(event)
    return list(found.values())


def count_rows(grouped: Sequence[Sequence[Event]]) -> list[list[str]]:
    rows = []
    for group in grouped:
        last = group[-1]
        if last.event == GUARD:
            details = _guard_details(last, _commands(group), _serials(group))
        else:
            details = void_text(last.reason) if last.reason else NONE
        rows.append(
            [
                str(len(group)),
                _local_time(min(event.at for event in group)),
                _local_time(max(event.at for event in group)),
                last.event,
                last.resource,
                details,
                # The purpose can differ within a group.
                NONE if last.owner is None else holder_label(replace(last, purpose=None)),
            ]
        )
    return rows


def count_json(group: Sequence[Event]) -> dict[str, object]:
    last = group[-1]
    return {
        "count": len(group),
        # Two guard processes can add their events in another order than the order of their
        # times, so the first and the last are the earliest and the latest time.
        "first": utc(min(event.at for event in group)),
        "last": utc(max(event.at for event in group)),
        "event": last.event,
        "action": last.action,
        "reason": last.reason,
        "resource": last.resource,
        # The serial of the last event, and every serial of the group.
        "serial": last.serial,
        "serials": _serials(group),
        "owner": last.owner,
        "agent": last.agent,
        "commands": _commands(group),
    }


GUARD_HEADER = ("COUNT", "LAST", "RESOURCE", "DETAILS", "OTHER HOLDER")


def guard_rows(grouped: Sequence[Sequence[Event]], leases: Mapping[str, Lease]) -> list[list[str]]:
    """Return the rows that `held` shows for groups of guard events of the caller.

    `leases` has the leases that exist now, by their ids. The holder of a device that another
    holder leases is that of the lease that the event names, as `status` shows it.
    """
    rows = []
    for group in grouped:
        last = group[-1]
        holder = NONE
        if last.reason in (OTHER_HOLDER, EVERY_DEVICE) and last.lease_id is not None:
            lease = leases.get(last.lease_id)
            holder = "its lease has ended" if lease is None else holder_label(lease)
        rows.append(
            [
                str(len(group)),
                time.strftime("%H:%M:%S", time.localtime(max(event.at for event in group))),
                last.resource,
                _guard_details(last, _commands(group), _serials(group)),
                holder,
            ]
        )
    return rows


def event_json(event: Event, *, verbose: bool) -> dict[str, object]:
    shown = event.to_json()
    del shown["schema"]
    shown["at"] = utc(event.at)
    # The purpose is untrusted text from another agent, as in status.
    if not verbose:
        del shown["purpose"]
    return shown


_GUARD_REASONS = {
    NOT_LEASED: "no lease of the caller has the device",
    OTHER_HOLDER: "another holder leases the device",
    LOST: "the lease of the caller is lost",
    UNREADABLE: "the lease file of the device cannot be read",
    EVERY_DEVICE: "the command acts on every device, also on this device of another holder",
}


def _local_time(wall: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(wall))


def _guard_details(event: Event, commands: Sequence[str], serials: Sequence[str]) -> str:
    # For example "refused adb shell on emulator-5554: another holder leases the device, and the
    # lease is ready". The words of a Gradle build, such as "gradle install", name the tool
    # already, and they come after the adb commands.
    builds = [each for each in commands if each.split()[0] == GRADLE]
    calls = [each for each in commands if each not in builds]
    named = ([f"adb {', '.join(calls)}"] if calls else []) + builds
    command = ", ".join(named) if named else "an adb command"
    device = f" on {', '.join(serials)}" if serials else ""
    why = _GUARD_REASONS.get(event.reason or "", "unknown")
    if event.state is not None:
        why += f", and the lease is {event.state}"
    if event.action == WARNED:
        why += "; a strict adb guard refuses the call"
    return f"{event.action} {command}{device}: {why}"


def _commands(group: Sequence[Event]) -> list[str]:
    return sorted({event.command for event in group if event.command is not None})


def _serials(group: Sequence[Event]) -> list[str]:
    return sorted({event.serial for event in group if event.serial is not None})


def _details(event: Event) -> str:
    if event.event == GUARD:
        return _guard_details(event, _commands([event]), _serials([event]))
    if event.event == ACQUIRE:
        return f"with the accounts {','.join(event.accounts)}" if event.accounts else NONE
    if event.event == RELEASE:
        drains = ""
        if event.running:
            drains = f"it drains while its scripts run: {processes_text(event.running)}"
        elif event.drained:
            drains = "it drains while another banksman process resets its instance"
        end = ""
        if event.end:
            end = "banksman ends its instance" + (" after that" if drains else "")
        return "; ".join(part for part in (_held(event), drains, end) if part) or NONE
    if event.event == VOID:
        return "; ".join(part for part in (void_text(event.reason), _held(event)) if part)
    if event.event == QUARANTINE:
        if event.problem is not None:
            return event.problem
        stopping = "on" if event.stopping else "off"
        return (
            f"its scripts still ran at the drain deadline: {processes_text(event.running)};"
            f" stopping was {stopping}"
        )
    if event.event == FORCE_RELEASE:
        if event.problem is not None:
            return event.problem
        text = f"a person released the {event.state} lease"
        if event.running:
            text += f"; its scripts still ran: {processes_text(event.running)}"
        return text
    if event.reason == FREE_TIMEOUT:
        return "banksman ended the instance, which had no lease for the free timeout of its kind"
    if event.reason == MAX_EMULATORS:
        return (
            "banksman ended the instance, which had no lease, because a request needed its place to"
            " start another emulator"
        )
    if event.reason == UNUSED:
        return (
            "banksman ended the instance, which had no lease, and no input for the unused timeout"
            " of its kind"
        )
    if event.reason == RELEASED_END:
        return "banksman ended the instance, as its holder asked at the release"
    # A reap frees the resource of a void or released lease.
    return f"the resource is free again ({void_text(event.reason)})"


def _held(event: Event) -> str:
    parts = []
    if event.held is not None:
        parts.append(f"held {span(event.held)}")
    if event.longest_quiet is not None:
        parts.append(f"longest time without a touch {span(event.longest_quiet)}")
    return ", ".join(parts)
