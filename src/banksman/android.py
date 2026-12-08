"""The Android presets: discovery of Android emulators and Android devices; and adb for the guard.

This is the only module that runs `adb`. Discovery only reads: it lists the devices, reads
system properties and the accounts of a device, asks a running emulator for its AVD name, and
reads the AVD files. Each preset returns the same document that a discover hook prints. The adb
guard, the start of an emulator, and the preset for remote devices use adb through this module
too.
"""

from __future__ import annotations

import hashlib
import os
import pwd
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from banksman.config import Android
from banksman.errors import BanksmanError
from banksman.lease import RESOURCE_NAME

ADB_TIMEOUT_SECONDS = 15.0
DISCOVER_SCHEMA = 1
GOOGLE_ACCOUNT_TYPE = "com.google"
# The facts that the presets give.
FACTS = (
    "avd",
    "display_name",
    "manufacturer",
    "model",
    "codename",
    "api",
    "image",
    "abi",
    "form",
    "serial",
    "running",
    "input_age",
)
FOLDABLE = "foldable"
# The whole seconds since the last input on a running emulator, in the awake time of the
# emulator: the time of its own clock, which stops while the machine sleeps.
INPUT_AGE = "input_age"
_MAX_OUTPUT = 1024 * 1024
_MAX_INI_FILE = 64 * 1024
_EMULATOR_PREFIX = "emulator-"
# The serial of a device that a program forwards to the adb server from a port on this machine,
# such as a remote device of Android Device Streaming.
FORWARDED_PREFIX = "localhost:"
# The serial of a device that adb found by mDNS: the name that the adb daemon gives its service,
# and the type of the service. After `adb pair` for wireless debugging, the name is
# adb-<serial number>-<6 random characters>, which the daemon keeps until wireless debugging is
# reset. After `adb tcpip`, it is adb-<serial number>.
_MDNS = re.compile(
    r"adb-(?:(?P<paired>.+)-[A-Za-z0-9]{6}\._adb-tls-connect|(?P<tcpip>.+)\._adb)\._tcp\.?"
)
_PROPERTY = re.compile(r"^\[([^\]]+)\]: \[(.*)\]$")
_ACCOUNTS_HEADER = re.compile(r"^\s*Accounts: [0-9]+\s*$")
_ACCOUNT = re.compile(r"^\s*Account \{name=(?P<name>.*), type=(?P<type>[^,}]*)\}\s*$")
# The history of the accounts that the account manager prints after them. Each row has the id of
# an account, an action such as action_account_add, a time, a uid, a table, and a key, and no
# name.
_HISTORY_HEADER = re.compile(r"^\s*Accounts History\s*$")
_HISTORY_ROW = re.compile(r"^\s*-?[0-9]+,[A-Za-z_]+,[^,]*,-?[0-9]+,[A-Za-z_]*,-?[0-9]+\s*$")
_API = re.compile(r"android-([0-9]+)(?![0-9])")
# The time of the last input in the uptime of the device, in milliseconds, as the power manager
# prints it. Newer versions add "(excludingAttention)" to the name, and many add how long ago it
# was, in the same clock.
_LAST_INPUT = re.compile(
    r"^\s*mLastUserActivityTime(?:\(excludingAttention\))?=(?P<at>[0-9]{1,15})"
    r"(?:\s+\((?:(?P<ago>[0-9]{1,15}) ms ago|(?P<now>now|in [0-9]{1,15} ms))\))?"
)
_UPTIME = re.compile(r"^\s*(?P<seconds>[0-9]{1,12}(?:\.[0-9]+)?)\s+[0-9]{1,12}(?:\.[0-9]+)?\s*$")
# Prints the uptime first, so that an input during the call makes the age smaller, never larger.
_INPUT_AGE_COMMAND = "cat /proc/uptime; dumpsys power"

# Runs a program with a timeout and returns what it printed, or raises AndroidError.
Run = Callable[[Sequence[str], float], str]
Document = dict[str, Any]


class AndroidError(BanksmanError):
    """A program of the Android SDK did not give an answer."""


@dataclass(frozen=True)
class Transport:
    """A device or an emulator as `adb devices -l` lists it."""

    serial: str
    state: str
    # The address of a USB device, such as usb:1-1. An emulator, and a device that adb reaches
    # over TCP/IP, have none.
    devpath: str = ""
    product: str = ""
    model: str = ""
    device: str = ""
    transport_id: str = ""


def emulators(
    settings: Android,
    run: Run | None = None,
    *,
    accounts: bool = True,
    input_age: bool | None = None,
) -> Document:
    """Find the AVDs, with the serial and the accounts of each one that runs, and how long ago
    its last input was. `input_age` is as `accounts` when it is not given."""
    run = run_program if run is None else run
    adb = adb_path(settings)
    notes: list[str] = []
    home = avd_home(settings)
    avds = _avds(home, notes)
    # The serial of each AVD that runs, or None when it runs as several emulators.
    running: dict[str, str | None] = {}
    booting: set[str] = set()
    listed = True
    try:
        for serial, state in _devices(run, adb):
            if not serial.startswith(_EMULATOR_PREFIX) or state not in ("device", "offline"):
                continue
            # adb lists an emulator as offline until the adb daemon in it starts, for example
            # while it boots. Its console answers already, so its AVD and its serial are known
            # from the start.
            name = _avd_name(run, adb, serial, shell=state == "device")
            if name is None:
                notes.append(f"cannot read the AVD name of the running {serial}")
            elif name in running:
                # A second emulator of one AVD, with -read-only. banksman cannot tell which of
                # them a lease has, so neither serial is used.
                notes.append(f"{name} runs as several emulators, so it has no serial")
                running[name] = None
            else:
                running[name] = serial
                if state != "device":
                    booting.add(serial)
    except AndroidError as exc:
        listed = False
        notes.append(f"cannot list the running emulators, so none is shown as running: {exc}")
    instances = []
    for name, config, target in avds:
        instance: Document = {"name": name, "facts": _avd_facts(name, config, target)}
        serial = running.get(name)
        # An emulator that does not run must be started before use. Without the list of running
        # emulators, that is not known, so the fact is left out.
        if listed:
            instance["facts"]["running"] = name in running
        if serial is not None:
            instance["facts"]["serial"] = serial
            # The accounts of an emulator that boots cannot be read yet, so they are not known.
            if accounts and serial not in booting:
                instance.update(_accounts(run, adb, serial))
            age = None
            if (accounts if input_age is None else input_age) and serial not in booting:
                age = _input_age(run, adb, serial)
            if age is not None:
                instance["facts"][INPUT_AGE] = age
        instances.append(instance)
    return {"schema": DISCOVER_SCHEMA, "instances": instances, "notes": notes}


def avd_name(settings: Android, serial: str, run: Run | None = None) -> str | None:
    """Return the name of the AVD that runs as the emulator with this serial, or None."""
    if not serial.startswith(_EMULATOR_PREFIX):
        return None
    run = run_program if run is None else run
    return _avd_name(run, adb_path(settings), serial)


def booted(settings: Android, serial: str, run: Run | None = None) -> bool:
    """Whether the Android system on a device or an emulator has completed its boot. A device
    that adb cannot reach yet has not."""
    run = run_program if run is None else run
    try:
        output = run(
            _adb(adb_path(settings), serial, "shell", "getprop", "sys.boot_completed"),
            ADB_TIMEOUT_SECONDS,
        )
    except AndroidError:
        return False
    return output.strip() == "1"


def version(settings: Android, run: Run | None = None) -> str:
    """Return what `adb version` says about the adb of the configuration, in one line.

    It does not start the adb server.
    """
    run = run_program if run is None else run
    shown = []
    for line in run([adb_path(settings), "version"], ADB_TIMEOUT_SECONDS).splitlines():
        # The path of adb and the system come next, and the caller knows them already.
        if line.startswith("Installed as"):
            break
        if line.strip():
            shown.append(line.strip())
    return ", ".join(shown) or "adb version printed nothing"


def devices(settings: Android, run: Run | None = None, *, accounts: bool = True) -> Document:
    """Find the attached physical devices, with their facts and their accounts.

    A device is named by its serial number, so a device that adb reaches over USB and over Wi-Fi
    is one instance. Its serial is the one over USB while it has one.
    """
    run = run_program if run is None else run
    adb = adb_path(settings)
    notes: list[str] = []
    try:
        listed = _devices(run, adb)
    except AndroidError as exc:
        notes.append(f"cannot list the devices: {exc}")
        return {"schema": DISCOVER_SCHEMA, "instances": [], "notes": notes}
    # The serial and the properties of each connection to each device, or why they cannot be read.
    connections: dict[str, list[tuple[str, str | None, str | None]]] = {}
    for serial, state in listed:
        if serial.startswith(_EMULATOR_PREFIX):
            continue
        # Such a device has no USB address, and it gets another port on every connection, so
        # it would come back under another name each time.
        if serial.startswith(FORWARDED_PREFIX):
            notes.append(
                f"{serial} is a port forward, so it is not offered as a device; a kind with the"
                " android-remote preset offers it"
            )
            continue
        if state != "device":
            notes.append(f"{serial} is {state}, so it is not offered")
            continue
        getprop: str | None = None
        failure: str | None = None
        try:
            getprop = run(_adb(adb, serial, "shell", "getprop"), ADB_TIMEOUT_SECONDS)
        except AndroidError as exc:
            failure = f"cannot read the properties: {exc}"
        name = _device_name(serial, getprop)
        if name is None:
            # It could be a second connection to a device that is listed already, and two
            # instances of one device would let two holders lease it.
            notes.append(
                f"{serial} is a connection over the network without a serial number that banksman"
                " can read, so it is not offered"
            )
            continue
        connections.setdefault(name, []).append((serial, getprop, failure))
    instances = []
    for name, reached in connections.items():
        # USB first: it is faster than Wi-Fi, and it stays while the network changes.
        serial, getprop, failure = min(reached, key=lambda connection: network(connection[0]))
        instance: Document = {"name": name, "facts": {"serial": serial, "running": True}}
        if getprop is None:
            instance["note"] = failure
        else:
            instance["facts"].update(_device_facts(getprop))
        if accounts:
            found = _accounts(run, adb, serial)
            if "note" in instance and "note" in found:
                found["note"] = f"{instance['note']}; {found['note']}"
            instance.update(found)
        instances.append(instance)
    return {"schema": DISCOVER_SCHEMA, "instances": instances, "notes": notes}


def network(serial: str) -> bool:
    """Whether adb reaches the device with this serial over the network: a host and a port, or
    a service that adb found by mDNS."""
    return ":" in serial or _MDNS.fullmatch(serial) is not None


def mdns_serial_number(serial: str) -> str | None:
    """Return the serial number of the device in a serial that adb found by mDNS, or None."""
    match = _MDNS.fullmatch(serial)
    return None if match is None else match["paired"] or match["tcpip"]


def describe(
    settings: Android, serial: str, *, form: str | None = "phone", run: Run | None = None
) -> Document:
    """Return the facts that the system properties of a connected device give.

    `form` is the form when the properties do not name one.
    """
    run = run_program if run is None else run
    getprop = run(_adb(adb_path(settings), serial, "shell", "getprop"), ADB_TIMEOUT_SECONDS)
    return _device_facts(getprop, form)


def signed_in(settings: Android, serial: str, run: Run | None = None) -> Document:
    """Return the accounts of a connected device as a discover document gives them: the list,
    or None and a note."""
    run = run_program if run is None else run
    return _accounts(run, adb_path(settings), serial)


def transports(
    settings: Android, server: Sequence[str] = (), run: Run | None = None
) -> list[Transport]:
    """List the devices and emulators that an adb server knows.

    `server` holds the options of adb that name the server, such as `-P 5038`.
    """
    run = run_program if run is None else run
    return parse_transports(
        run([adb_path(settings), *server, "devices", "-l"], ADB_TIMEOUT_SECONDS)
    )


def parse_transports(text: str) -> list[Transport]:
    """Return the devices in the output of `adb devices -l`."""
    found = []
    for line in text.splitlines():
        fields = line.split()
        # Skip the title line and the lines about starting the adb server.
        if len(fields) < 2 or line.startswith(("List of devices", "*")):
            continue
        serial, state, *rest = fields
        values = {}
        for field in rest:
            key, _, value = field.partition(":")
            if key in ("product", "model", "device", "transport_id"):
                values[key] = value
            elif key == "usb":
                values["devpath"] = field
        found.append(Transport(serial, state, **values))
    return found


def adb_path(settings: Android) -> str:
    return str(sdk(settings) / "platform-tools" / "adb")


def sdk(settings: Android) -> Path:
    # Not $ANDROID_HOME: the agents and scheduled jobs of one user can each have a different
    # environment, and every caller must find the same devices.
    if settings.sdk is not None:
        return settings.sdk
    if sys.platform == "darwin":
        return _home() / "Library" / "Android" / "sdk"
    return _home() / "Android" / "Sdk"


def avd_home(settings: Android) -> Path:
    # Not $ANDROID_AVD_HOME, for the same reason as the SDK.
    return _home() / ".android" / "avd" if settings.avd_home is None else settings.avd_home


def parse_accounts(text: str) -> Document:
    """Return the Google accounts in the output of `dumpsys account`, as a discover document
    gives them.

    The output is not a stable interface. When it has no list of accounts, the accounts are
    unknown, never an empty list, so the device is not offered for work that needs an account.
    Some devices print a mask instead of each name, such as XXXXXXXXX. Such an account is
    counted in `hidden_accounts` and never listed, because two devices that print one mask do
    not share an account. `accounts_state` then changes whenever the history of the accounts
    on the device changes, so that the names that the operator typed for them stop counting
    when an account is added, removed, or changed.
    """
    names: list[str] = []
    hidden = 0
    found_list = False
    in_list = False
    for line in text.splitlines():
        if _ACCOUNTS_HEADER.match(line):
            found_list = in_list = True
            continue
        match = _ACCOUNT.match(line) if in_list else None
        if match is None:
            in_list = False
            continue
        if match["type"].strip() != GOOGLE_ACCOUNT_TYPE:
            continue
        if _masked(match["name"]):
            hidden += 1
        elif match["name"] not in names:
            names.append(match["name"])
    if not found_list:
        return {
            "accounts": None,
            "note": "cannot read the accounts: dumpsys account printed no list of accounts",
        }
    document: Document = {"accounts": names}
    if hidden:
        document["hidden_accounts"] = hidden
        state = _accounts_state(text)
        if state is None:
            document["note"] = (
                "the device hides the names of its accounts and prints no history of them, so"
                " banksman cannot tell when they change"
            )
        else:
            document["accounts_state"] = state
    return document


def _masked(name: str) -> bool:
    # The name of a Google account is an address. Android replaces each letter and digit with x
    # where a name must not show, and some devices print one fixed text instead of every name.
    return "@" not in name or not any(c.isalnum() and c not in "xX" for c in name)


def _accounts_state(text: str) -> str | None:
    """Return a value that changes whenever a row is added to the history of the accounts, or
    None when the output has no row of it.

    The account manager adds a row when an account is added, removed, or renamed, and keeps
    the last 64 rows. A device without rows cannot show a change, so it has no state.
    """
    rows: list[str] = []
    in_history = False
    for line in text.splitlines():
        if _HISTORY_HEADER.match(line):
            in_history = True
        elif in_history and _HISTORY_ROW.match(line):
            rows.append(line.strip())
        else:
            in_history = False
    if not rows:
        return None
    # Sorted, because the order of two rows with the same time can change between two outputs.
    return hashlib.sha256("\n".join(sorted(rows)).encode()).hexdigest()[:32]


def parse_input_age(text: str) -> int | None:
    """Return the whole seconds since the last input in the output of `cat /proc/uptime;
    dumpsys power`, or None.

    The output is not a stable interface, so an output without a value that this knows gives
    None, never a guess: an emulator whose input age is not known is never idle. When the power
    manager says how long ago the last input was, that counts, because it uses the clock of the
    input. Otherwise the age is the uptime minus the time of the input; the uptime also counts
    the time in which the device slept, so the age can then be too large.
    """
    lines = text.splitlines()
    uptime = _UPTIME.match(lines[0]) if lines else None
    ages = []
    for line in lines[1:]:
        match = _LAST_INPUT.match(line)
        if match is None:
            continue
        if match["ago"] is not None:
            ages.append(int(match["ago"]) // 1000)
        elif match["now"] is not None:
            ages.append(0)
        elif uptime is not None:
            ages.append(max(0, int(float(uptime["seconds"]) - int(match["at"]) / 1000)))
    # The power manager of a device with several displays can print a time for each of them.
    # The latest input counts.
    return min(ages) if ages else None


def parse_properties(text: str) -> dict[str, str]:
    properties = {}
    for line in text.splitlines():
        match = _PROPERTY.match(line.strip())
        if match is not None:
            properties[match.group(1)] = match.group(2)
    return properties


def run_program(command: Sequence[str], timeout: float) -> str:
    # Not at the top: the adb guard imports this module for every adb call, and needs these
    # only for some.
    import subprocess
    import tempfile

    # The output goes to a file, not a pipe: the adb server that `adb devices` can start keeps
    # running, and a pipe that it inherits would keep this command waiting.
    with tempfile.TemporaryFile() as output:
        try:
            status = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            ).returncode
        except FileNotFoundError:
            raise AndroidError(f"{command[0]} does not exist; set sdk in [android]") from None
        except OSError as exc:
            raise AndroidError(f"cannot run {command[0]}: {exc.strerror}") from exc
        except subprocess.TimeoutExpired:
            raise AndroidError(f"{_shown(command)} did not end within {timeout:g} s") from None
        if status != 0:
            raise AndroidError(f"{_shown(command)} failed with exit status {status}")
        output.seek(0)
        return output.read(_MAX_OUTPUT).decode(errors="replace")


def _devices(run: Run, adb: str) -> list[tuple[str, str]]:
    listed = []
    for line in run([adb, "devices"], ADB_TIMEOUT_SECONDS).splitlines():
        fields = line.split()
        # Skip the title line and the lines about starting the adb server.
        if len(fields) >= 2 and not line.startswith(("List of devices", "*")):
            listed.append((fields[0], fields[1]))
    return listed


def _avd_name(run: Run, adb: str, serial: str, *, shell: bool = True) -> str | None:
    try:
        # The emulator console prints the name, then "OK".
        lines = run(_adb(adb, serial, "emu", "avd", "name"), ADB_TIMEOUT_SECONDS).splitlines()
        if lines and lines[0].strip() and lines[0].strip() != "OK":
            return lines[0].strip()
    except AndroidError:
        pass
    # The properties need the adb daemon in the emulator.
    if not shell:
        return None
    try:
        properties = parse_properties(
            run(_adb(adb, serial, "shell", "getprop"), ADB_TIMEOUT_SECONDS)
        )
    except AndroidError:
        return None
    return properties.get("ro.boot.qemu.avd_name") or properties.get("ro.kernel.qemu.avd_name")


def _accounts(run: Run, adb: str, serial: str) -> Document:
    try:
        output = run(_adb(adb, serial, "shell", "dumpsys", "account"), ADB_TIMEOUT_SECONDS)
    except AndroidError as exc:
        return {"accounts": None, "note": f"cannot read the accounts: {exc}"}
    return parse_accounts(output)


def _input_age(run: Run, adb: str, serial: str) -> int | None:
    try:
        output = run(_adb(adb, serial, "shell", _INPUT_AGE_COMMAND), ADB_TIMEOUT_SECONDS)
    except AndroidError:
        return None
    return parse_input_age(output)


def _device_name(serial: str, getprop: str | None) -> str | None:
    """Return the name of a device: its serial number, or None when a device that adb reaches over
    the network has none that is a valid resource name.

    Over USB, adb uses the serial number as the serial, so a device over USB keeps its serial as
    its name when its properties cannot be read.
    """
    number = "" if getprop is None else parse_properties(getprop).get("ro.serialno", "")
    if RESOURCE_NAME.fullmatch(number):
        return number
    return None if network(serial) else serial


def _device_facts(getprop: str, form: str | None = "phone") -> Document:
    properties = parse_properties(getprop)
    facts: Document = {}
    # The manufacturer as the device gives it, for example "samsung" or "Google". A marketing
    # name such as "Galaxy S24+" is not a property on every device, so it is not a fact.
    manufacturer = properties.get("ro.product.manufacturer") or properties.get(
        "ro.product.vendor.manufacturer"
    )
    if manufacturer:
        facts["manufacturer"] = manufacturer
    if properties.get("ro.product.model"):
        facts["model"] = properties["ro.product.model"]
    if properties.get("ro.product.device"):
        facts["codename"] = properties["ro.product.device"]
    if properties.get("ro.build.version.sdk", "").isdigit():
        facts["api"] = int(properties["ro.build.version.sdk"])
    if properties.get("ro.product.cpu.abi"):
        facts["abi"] = properties["ro.product.cpu.abi"]
    characteristics = properties.get("ro.build.characteristics", "")
    for word, named in (("watch", "watch"), ("tablet", "tablet"), ("tv", "tv")):
        if word in characteristics.split(","):
            facts["form"] = named
            break
    else:
        if form is not None:
            facts["form"] = form
    return facts


def _avds(home: Path, notes: list[str]) -> list[tuple[str, dict[str, str], str | None]]:
    try:
        names = sorted(path.name for path in home.iterdir() if path.suffix == ".ini")
    except FileNotFoundError:
        notes.append(f"{home} does not exist, so there are no AVDs")
        return []
    except OSError as exc:
        notes.append(f"cannot read {home}: {exc.strerror}")
        return []
    avds = []
    for file_name in names:
        name = file_name[: -len(".ini")]
        try:
            entry = _ini(home / file_name)
            directory = _avd_directory(home, name, entry)
            config = _ini(directory / "config.ini")
        except (OSError, UnicodeDecodeError):
            notes.append(f"cannot read the files of the AVD {name}")
            continue
        avds.append((name, config, entry.get("target")))
    return avds


def _avd_directory(home: Path, name: str, entry: dict[str, str]) -> Path:
    if entry.get("path") and os.path.isabs(entry["path"]):
        path = Path(entry["path"])
        if path.is_dir():
            return path
    if entry.get("path.rel"):
        # Relative to the directory that holds the AVD home, usually ~/.android.
        path = home.parent / entry["path.rel"]
        if path.is_dir():
            return path
    return home / f"{name}.avd"


def _avd_facts(name: str, config: dict[str, str], target: str | None) -> Document:
    facts: Document = {"avd": name}
    # The name that the AVD manager shows, for example "Pixel 6 Pro API 33".
    if config.get("avd.ini.displayname"):
        facts["display_name"] = config["avd.ini.displayname"]
    if config.get("hw.device.manufacturer"):
        facts["manufacturer"] = config["hw.device.manufacturer"]
    for text in (config.get("image.sysdir.1"), target):
        match = _API.search(text or "")
        if match is not None:
            facts["api"] = int(match.group(1))
            break
    if config.get("tag.id"):
        facts["image"] = config["tag.id"]
    if config.get("abi.type"):
        facts["abi"] = config["abi.type"]
    form = _avd_form(config)
    if form is not None:
        facts["form"] = form
    return facts


def _avd_form(config: dict[str, str]) -> str | None:
    tags = f"{config.get('tag.id', '')},{config.get('tag.ids', '')}"
    if "wear" in tags:
        return "watch"
    if "tv" in tags:
        return "tv"
    # Unfolded, a foldable is as wide as a tablet, and folded as narrow as a phone. Each test
    # that gets one must expect both, so it is neither.
    if config.get("hw.sensor.hinge") == "yes":
        return FOLDABLE
    try:
        width, height, density = (
            int(config[key]) for key in ("hw.lcd.width", "hw.lcd.height", "hw.lcd.density")
        )
    except (KeyError, ValueError):
        return None
    if density <= 0:
        return None
    # The smallest width in density-independent pixels: 600 and more is a tablet, as for the
    # layouts of Android itself.
    return "tablet" if min(width, height) * 160 / density >= 600 else "phone"


def _ini(path: Path) -> dict[str, str]:
    with open(path, "rb") as file:
        text = file.read(_MAX_INI_FILE).decode()
    values = {}
    for line in text.splitlines():
        key, equals, value = line.partition("=")
        if equals:
            values[key.strip()] = value.strip()
    return values


def _adb(adb: str, serial: str, *arguments: str) -> list[str]:
    return [adb, "-s", serial, *arguments]


def _shown(command: Sequence[str]) -> str:
    return " ".join([os.path.basename(command[0]), *command[1:]])


def _home() -> Path:
    try:
        return Path(pwd.getpwuid(os.geteuid()).pw_dir)
    except KeyError as exc:
        raise AndroidError(
            f"cannot find the home directory of user {os.geteuid()}; set sdk and avd_home in"
            " [android]"
        ) from exc

