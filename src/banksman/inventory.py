"""The inventory: which discovered instances and accounts agents may use on this machine.

`banksman admin discover` writes it, and the operator can edit it. It is policy, not a cache:
it holds only names, and what is on the machine is read again whenever it is needed. A name
that a person refused stays refused when discover runs again, until a person allows it. The
operator also tags resources in it, with name patterns.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import pwd
import re
import stat
import tempfile
import tomllib
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from banksman.config import CONFIG_ENV
from banksman.errors import BanksmanError
from banksman.lease import KIND_NAME, RESOURCE_NAME

INVENTORY_ENV = "BANKSMAN_INVENTORY"
_FILE_NAME = "inventory.toml"
_HEADER = """\
# The discovered resources that agents may use on this machine. "banksman admin discover"
# writes this file, and you can edit it. Agents may use an instance or an account only when it
# is under "allowed". A name under "refused" stays refused when discover runs again, until you
# allow it.
#
# Under [tags], each tag names the resources that its patterns match, for example
# lab = ["qa_*"]. A request asks for a tag with --where tag=lab. A tag gives no access.
#
# Under [hidden_accounts], each instance that hides the names of its accounts has the names that
# you typed for them, and the state of its accounts then. banksman uses the names while the
# state stays the same, and only for the accounts under "allowed".
"""
_MAX_PATTERNS = 100
_MAX_HIDDEN = 100
_MAX_PATTERN_LENGTH = 256
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
TAG_RULE = (
    "a tag starts with a lowercase letter, has only lowercase letters, digits, '_', and '-',"
    " and has at most 32 characters"
)
# The state of the accounts on an instance, from its discovery.
ACCOUNTS_STATE = re.compile(r"[A-Za-z0-9._:+/=-]{1,128}")
ADDRESS_RULE = (
    "an address such as qa@example.test, with only letters, digits, and the characters . _ : @"
    " + -"
)
PATTERN_RULE = (
    f"a name pattern has 1 to {_MAX_PATTERN_LENGTH} characters and no control characters,"
    " where * matches any text and ? matches one character"
)


class InventoryError(BanksmanError):
    """The inventory file cannot be used."""


@dataclass(frozen=True)
class Decisions:
    allowed: tuple[str, ...] = ()
    refused: tuple[str, ...] = ()


@dataclass(frozen=True)
class HiddenNames:
    """The names that the operator typed for the accounts whose names an instance hides, and
    the state of the accounts on the instance then."""

    names: tuple[str, ...]
    state: str


@dataclass(frozen=True)
class Inventory:
    kinds: Mapping[str, Decisions] = field(default_factory=dict)
    accounts: Decisions = Decisions()
    # Each tag and the name patterns of the resources that have it.
    tags: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # For each instance that hides the names of its accounts.
    hidden: Mapping[str, HiddenNames] = field(default_factory=dict)

    def allows(self, kind: str, name: str) -> bool:
        return name in self.kinds.get(kind, Decisions()).allowed

    def kind_of(self, name: str) -> str | None:
        """Return the kind that lists the name, as allowed or as refused, or None."""
        return next(
            (
                kind
                for kind, decisions in self.kinds.items()
                if name in decisions.allowed or name in decisions.refused
            ),
            None,
        )

    def allows_account(self, name: str) -> bool:
        return name in self.accounts.allowed

    def typed_names(self, instance: str, count: int, state: str | None) -> tuple[str, ...] | None:
        """Return the names that the operator typed for the hidden accounts on an instance, or
        None when there are none for this number of accounts and this state of them.

        The device does not show the names, so only the state can tell that an account has
        changed since then.
        """
        typed = self.hidden.get(instance)
        if typed is None or state is None or typed.state != state or len(typed.names) != count:
            return None
        return typed.names

    def tags_of(self, name: str) -> tuple[str, ...]:
        return tuple(sorted(tag for tag, patterns in self.tags.items() if matches(patterns, name)))


def default_inventory_path() -> Path:
    override = os.environ.get(INVENTORY_ENV)
    if override:
        return Path(override)
    # Next to a configuration file for tests, so that a test never reads the real inventory.
    config = os.environ.get(CONFIG_ENV)
    if config:
        return Path(config).with_name(_FILE_NAME)
    # The home directory from the user database, as for the configuration file: every caller
    # must apply the same policy.
    try:
        home = pwd.getpwuid(os.geteuid()).pw_dir
    except KeyError as exc:
        raise InventoryError(
            f"cannot find the home directory of user {os.geteuid()}; set {INVENTORY_ENV}"
        ) from exc
    return Path(home) / ".config" / "banksman" / _FILE_NAME


def load_inventory(path: Path | None = None) -> Inventory:
    """Read the inventory. Without a file, agents may use no discovered instance."""
    path = default_inventory_path() if path is None else Path(path)
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return Inventory()
    except OSError as exc:
        raise InventoryError(f"cannot open {path}: {exc.strerror}") from exc
    try:
        _check_file(path, os.fstat(fd))
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as file:
        raw = file.read()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise InventoryError(f"{path}: {exc}") from exc
    try:
        return _inventory(data)
    except _Invalid as exc:
        raise InventoryError(f"{path}: {exc}") from None


def save_inventory(inventory: Inventory, path: Path | None = None) -> Path:
    path = default_inventory_path() if path is None else Path(path)
    try:
        _check_unique(inventory)
    except _Invalid as exc:
        raise InventoryError(f"not written to {path}: {exc}") from None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".inventory-", dir=path.parent)
    except OSError as exc:
        raise InventoryError(f"cannot write {path}: {exc.strerror}") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(to_toml(inventory))
        # rename is atomic: a command that reads the inventory sees the old file or the new one.
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)
        raise
    return path


def to_toml(inventory: Inventory) -> str:
    sections = [_HEADER]
    for kind in sorted(inventory.kinds):
        sections.append(_section(f"kinds.{kind}", inventory.kinds[kind]))
    sections.append(_section("accounts", inventory.accounts))
    for instance in sorted(inventory.hidden):
        typed = inventory.hidden[instance]
        sections.append(
            f"[hidden_accounts.{json.dumps(instance)}]\n"
            f"names = {_list(typed.names)}\n"
            f"state = {json.dumps(typed.state)}\n"
        )
    sections.append(
        "[tags]\n"
        + "".join(f"{tag} = {_list(inventory.tags[tag])}\n" for tag in sorted(inventory.tags))
    )
    return "\n".join(sections)


def preselected(decisions: Decisions, name: str, patterns: Sequence[str], select_all: bool) -> bool:
    """Whether discover selects a name at first.

    A refusal wins over a pattern and over --all: only a person who selects the name again
    allows it. So a new pattern or --all can never silently widen access to a refused name.
    """
    if name in decisions.refused:
        return False
    if name in decisions.allowed:
        return True
    return select_all or matches(patterns, name)


def matches(patterns: Sequence[str], name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def valid_tag(tag: str) -> bool:
    return KIND_NAME.fullmatch(tag) is not None


def valid_address(name: str) -> bool:
    """Whether a name that the operator typed for a hidden account can be the address of an
    account, and is not a mask such as xx@xxxxx.xxx."""
    return (
        RESOURCE_NAME.fullmatch(name) is not None
        and "@" in name[1:-1]
        and any(c.isalnum() and c not in "xX" for c in name)
    )


def valid_pattern(pattern: str) -> bool:
    return 0 < len(pattern) <= _MAX_PATTERN_LENGTH and _CONTROL.search(pattern) is None


def add_tags(inventory: Inventory, pairs: Iterable[tuple[str, str]]) -> Inventory:
    """Return the inventory with each pattern added to its tag. A pattern that the tag has
    already changes nothing."""
    tags = {tag: list(patterns) for tag, patterns in inventory.tags.items()}
    for tag, pattern in pairs:
        patterns = tags.setdefault(tag, [])
        if pattern not in patterns:
            patterns.append(pattern)
    return _with_tags(inventory, tags)


def remove_tags(inventory: Inventory, removals: Iterable[tuple[str, str | None]]) -> Inventory:
    """Return the inventory without each tag, or, with a pattern, without that pattern of the
    tag. A tag without patterns is removed. A tag or a pattern that the inventory does not have
    is an error, so that a typing error does not pass for a removal."""
    tags = {tag: list(patterns) for tag, patterns in inventory.tags.items()}
    for tag, pattern in removals:
        if tag not in tags:
            raise InventoryError(f"the inventory has no tag {tag}")
        if pattern is None:
            del tags[tag]
            continue
        if pattern not in tags[tag]:
            raise InventoryError(f"the tag {tag} has no pattern {pattern!r}")
        tags[tag].remove(pattern)
        if not tags[tag]:
            del tags[tag]
    return _with_tags(inventory, tags)


def _with_tags(inventory: Inventory, tags: dict[str, list[str]]) -> Inventory:
    try:
        return replace(inventory, tags=_tags(tags))
    except _Invalid as exc:
        raise InventoryError(str(exc)) from None


def decide(
    decisions: Decisions,
    seen: Iterable[str],
    selected: Collection[str],
    *,
    refuse_unselected: bool,
) -> Decisions:
    """Return the decisions after discover: the selected names are allowed.

    A person who sees a name and leaves it unselected refuses it (`refuse_unselected`). Without
    a person, an unselected name gets no decision, so that a pattern can still select it later.
    A name that discover did not see keeps its decision, so that a device that is unplugged
    during discover keeps its place.
    """
    seen = set(seen)
    allowed = {name for name in decisions.allowed if name not in seen or name in selected}
    allowed |= seen & set(selected)
    refused = {name for name in decisions.refused if name not in allowed}
    if refuse_unselected:
        refused |= seen - allowed
    return Decisions(allowed=tuple(sorted(allowed)), refused=tuple(sorted(refused)))


def _section(title: str, decisions: Decisions) -> str:
    # Names are resource names, which JSON writes as valid TOML strings.
    return (
        f"[{title}]\n"
        f"allowed = {_list(decisions.allowed)}\n"
        f"refused = {_list(decisions.refused)}\n"
    )


def _list(texts: Sequence[str]) -> str:
    if not texts:
        return "[]"
    # A JSON string without control characters is a valid TOML string. Text outside ASCII is
    # written as it is, because TOML does not accept the surrogate pairs that JSON uses for it.
    return "[\n" + "".join(f"    {json.dumps(text, ensure_ascii=False)},\n" for text in texts) + "]"


class _Invalid(Exception):
    def __init__(self, key: str, problem: str) -> None:
        super().__init__(f"{key}: {problem}")


def _inventory(data: dict[str, object]) -> Inventory:
    _check_keys(data, None, ("kinds", "accounts", "tags", "hidden_accounts"))
    kinds = data.get("kinds", {})
    if not isinstance(kinds, dict):
        raise _Invalid("kinds", "must be a table")
    for name in kinds:
        if KIND_NAME.fullmatch(name) is None:
            raise _Invalid(f"kinds.{name}", "is not a valid kind name")
    inventory = Inventory(
        kinds={name: _decisions(value, f"kinds.{name}") for name, value in kinds.items()},
        accounts=_decisions(data.get("accounts", {}), "accounts"),
        tags=_tags(data.get("tags", {})),
        hidden=_hidden(data.get("hidden_accounts", {})),
    )
    _check_unique(inventory)
    return inventory


def _hidden(value: object) -> dict[str, HiddenNames]:
    if not isinstance(value, dict):
        raise _Invalid("hidden_accounts", "must be a table")
    hidden = {}
    for instance, typed in value.items():
        where = f"hidden_accounts.{instance}"
        if RESOURCE_NAME.fullmatch(instance) is None:
            raise _Invalid(where, "is not a valid resource name")
        if not isinstance(typed, dict):
            raise _Invalid(where, "must be a table")
        _check_keys(typed, where, ("names", "state"))
        names = typed.get("names")
        if (
            not isinstance(names, list)
            or not 1 <= len(names) <= _MAX_HIDDEN
            or not all(isinstance(name, str) and valid_address(name) for name in names)
        ):
            raise _Invalid(f"{where}.names", f"must be a list of 1 to {_MAX_HIDDEN} addresses")
        if len(set(names)) != len(names):
            raise _Invalid(f"{where}.names", "has a name twice")
        state = typed.get("state")
        if not isinstance(state, str) or ACCOUNTS_STATE.fullmatch(state) is None:
            raise _Invalid(f"{where}.state", "must be the state from a discovery")
        hidden[instance] = HiddenNames(tuple(names), state)
    return hidden


def _tags(value: object) -> dict[str, tuple[str, ...]]:
    if not isinstance(value, dict):
        raise _Invalid("tags", "must be a table")
    tags = {}
    for tag, patterns in value.items():
        where = f"tags.{tag}"
        if not valid_tag(tag):
            raise _Invalid(where, TAG_RULE)
        if (
            not isinstance(patterns, list)
            or not 1 <= len(patterns) <= _MAX_PATTERNS
            or not all(isinstance(pattern, str) and valid_pattern(pattern) for pattern in patterns)
        ):
            raise _Invalid(
                where,
                f'must be a list of 1 to {_MAX_PATTERNS} name patterns, such as ["qa_*"], where'
                " * matches any text and ? matches one character",
            )
        tags[tag] = tuple(dict.fromkeys(patterns))
    return tags


def _check_unique(inventory: Inventory) -> None:
    # Each resource has one lease file, so a name belongs to one kind. A refusal counts too:
    # a device that a person refused as one kind must not come back as another.
    owners: dict[str, str] = {}
    for kind in sorted(inventory.kinds):
        decisions = inventory.kinds[kind]
        for name in (*decisions.allowed, *decisions.refused):
            other = owners.setdefault(name, kind)
            if other != kind:
                raise _Invalid(f"kinds.{kind}", f"{name!r} is also listed under kinds.{other}")


def _decisions(value: object, where: str) -> Decisions:
    if not isinstance(value, dict):
        raise _Invalid(where, "must be a table")
    _check_keys(value, where, ("allowed", "refused"))
    allowed = _name_list(value.get("allowed", []), f"{where}.allowed")
    refused = _name_list(value.get("refused", []), f"{where}.refused")
    both = sorted(set(allowed) & set(refused))
    if both:
        raise _Invalid(where, f"{both[0]!r} is both allowed and refused")
    return Decisions(allowed=allowed, refused=refused)


def _name_list(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(name, str) and RESOURCE_NAME.fullmatch(name) for name in value
    ):
        raise _Invalid(where, "must be a list of resource names")
    return tuple(dict.fromkeys(value))


def _check_keys(table: Mapping[str, object], where: str | None, known: tuple[str, ...]) -> None:
    for key in table:
        if key not in known:
            name = key if where is None else f"{where}.{key}"
            raise _Invalid(name, f"unknown key; the keys here are {', '.join(known)}")


def _check_file(path: Path, info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise InventoryError(f"{path} is not a regular file")
    # The inventory decides what agents may use, so a file that another user can change could
    # give an agent that user's choice of devices and accounts.
    if info.st_uid not in (os.geteuid(), 0):
        raise InventoryError(f"{path} belongs to another user")
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise InventoryError(f"group or others can write to {path}")

