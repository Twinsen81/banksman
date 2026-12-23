import os
import pwd
from pathlib import Path

import pytest
from helpers import write_config

from banksman import config
from banksman.config import (
    DEFAULT_AGENTS,
    MAX_COUNT,
    STRICT,
    WARN,
    Android,
    Config,
    ConfigError,
    Kind,
    default_config_path,
    load_config,
    parse_duration,
)
from banksman.lease import HARD_CAP, Holder, Timeouts
from banksman.store import RELEASED

OWNER = "/work/tree-a"


def test_without_a_file_there_are_no_kinds_and_the_default_timeouts():
    assert load_config() == Config()
    assert load_config().defaults == Timeouts(
        boot_timeout=5 * 60, owner_grace=5 * 60, idle_timeout=20 * 60, hard_cap=3 * 60 * 60
    )


def test_an_empty_file_is_the_default_configuration(config_path):
    write_config(config_path, "")
    assert load_config() == Config()


def test_the_path_does_not_depend_on_the_environment(monkeypatch):
    monkeypatch.delenv("BANKSMAN_CONFIG")
    monkeypatch.setenv("HOME", "/somewhere/else")
    monkeypatch.setenv("XDG_CONFIG_HOME", "/somewhere/else/.config")
    home = pwd.getpwuid(os.geteuid()).pw_dir
    assert default_config_path() == Path(home) / ".config" / "banksman" / "config.toml"


def test_the_defaults_apply_to_every_kind_and_a_kind_can_set_its_own(config_path):
    write_config(
        config_path,
        """
        [defaults]
        boot_timeout = "8m"
        hard_cap = "2h"

        [kinds.emulator]

        [kinds.build]
        count = 4
        owner_grace = "0s"
        idle_timeout = "off"
        hard_cap = "90m"
        """,
    )
    config = load_config()
    assert config.defaults == Timeouts(boot_timeout=8 * 60, hard_cap=2 * 60 * 60)
    assert config.kinds["emulator"] == Kind("emulator", timeouts=config.defaults)
    assert config.kinds["build"].timeouts == Timeouts(
        boot_timeout=8 * 60, owner_grace=0, idle_timeout=None, hard_cap=90 * 60
    )


def test_a_counted_kind_has_numbered_instances_and_a_named_kind_has_none(config_path):
    write_config(config_path, "[kinds.build]\ncount = 3\n[kinds.device]\n")
    kinds = load_config().kinds
    assert kinds["build"].instances() == ("build-0", "build-1", "build-2")
    assert kinds["device"].count is None
    assert kinds["device"].instances() == ()


def test_a_kind_can_list_its_instances_by_name(config_path, store):
    write_config(config_path, '[kinds.port]\ninstances = ["9101", "9102", "9103"]\n')
    port = load_config().kinds["port"]
    assert (port.count, port.instances()) == (None, ("9101", "9102", "9103"))
    lease = store.acquire(port.instances()[1], port.name, Holder(OWNER), timeouts=port.timeouts)
    assert (lease.resource, lease.kind) == ("9102", "port")


def test_affinity_is_on_unless_a_kind_turns_it_off(config_path):
    write_config(config_path, "[kinds.emulator]\naffinity = false\n[kinds.device]\n")
    kinds = load_config().kinds
    assert (kinds["emulator"].affinity, kinds["device"].affinity) == (False, True)


def test_stopping_is_off_unless_a_kind_turns_it_on(config_path):
    write_config(config_path, "[kinds.emulator]\nstop = true\n[kinds.device]\n")
    kinds = load_config().kinds
    assert (kinds["emulator"].stop, kinds["device"].stop) == (True, False)


def test_the_drain_timeout_is_a_timeout_like_the_others(config_path, store):
    write_config(
        config_path,
        '[defaults]\ndrain_timeout = "2m"\n'
        '[kinds.device]\n'
        '[kinds.emulator]\ndrain_timeout = "90s"\n',
    )
    kinds = load_config().kinds
    assert kinds["device"].timeouts.drain_timeout == 120
    assert kinds["emulator"].timeouts.drain_timeout == 90
    lease = store.acquire("emu-1", "emulator", Holder(OWNER), timeouts=kinds["emulator"].timeouts)
    assert lease.drain_timeout == 90


def test_on_void_is_a_program_and_its_arguments(config_path):
    write_config(config_path, '[kinds.emulator]\non_void = ["/opt/bin/stop-avd", "--now"]\n')
    assert load_config().kinds["emulator"].on_void == ("/opt/bin/stop-avd", "--now")


def test_on_acquire_resets_an_instance_before_a_run_gets_it(config_path):
    write_config(config_path, '[kinds.emulator]\non_acquire = ["/opt/bin/reset-avd"]\n')
    assert load_config().kinds["emulator"].on_acquire == ("/opt/bin/reset-avd",)
    assert Kind("emulator").on_acquire is None


def test_physical_devices_have_a_higher_rank_unless_the_operator_sets_one(config_path):
    write_config(
        config_path,
        '[kinds.emulator]\npreset = "android-emulator"\n'
        '[kinds.device]\npreset = "android-device"\n'
        '[kinds.bench]\npreset = "android-device"\nrank = 0\n'
        "[kinds.build]\ncount = 2\nrank = 7\n",
    )
    kinds = load_config().kinds
    assert {name: kind.rank for name, kind in kinds.items()} == {
        "emulator": 0,
        "device": 1,
        "bench": 0,
        "build": 7,
    }


def test_a_remote_kind_needs_the_tool_and_a_project_and_is_paid(config_path):
    write_config(
        config_path,
        '[android]\ncli = "/opt/android-cli/android"\ncli_state = "/var/lib/android-cli"\n'
        '[kinds.remote]\npreset = "android-remote"\nproject = "example.com:my-project"\n'
        '[kinds.cheap]\npreset = "android-remote"\nproject = "my-project"\npaid = false\n'
        "[kinds.farm]\ncount = 2\npaid = true\n",
    )
    loaded = load_config()
    assert loaded.android == Android(
        cli=Path("/opt/android-cli/android"), cli_state=Path("/var/lib/android-cli")
    )
    remote = loaded.kinds["remote"]
    assert (remote.project, remote.paid, remote.rank) == ("example.com:my-project", True, 2)
    assert (loaded.kinds["cheap"].paid, loaded.kinds["farm"].paid) == (False, True)


def test_an_emulator_kind_has_the_options_of_its_starts_and_skips_unmanaged_emulators(
    config_path,
):
    write_config(
        config_path,
        '[android]\ncli = "/opt/android-cli/android"\n'
        '[kinds.emulator]\npreset = "android-emulator"\n'
        'start_args = ["-no-window", "-no-snapshot-save"]\n'
        '[kinds.shared]\npreset = "android-emulator"\nunmanaged = "grant"\n'
        '[kinds.remote]\npreset = "android-remote"\nproject = "p"\nunmanaged = "grant"\n',
    )
    kinds = load_config().kinds
    assert kinds["emulator"].start_args == ("-no-window", "-no-snapshot-save")
    assert [kinds[name].unmanaged for name in ("emulator", "shared", "remote")] == [
        "skip",
        "grant",
        "grant",
    ]


def test_an_emulator_kind_can_end_its_free_emulators_after_a_free_timeout(config_path):
    write_config(
        config_path,
        '[kinds.emulator]\npreset = "android-emulator"\nfree_timeout = "30m"\n'
        '[kinds.shared]\npreset = "android-emulator"\nfree_timeout = "off"\n'
        '[kinds.plain]\npreset = "android-emulator"\n',
    )
    kinds = load_config().kinds
    assert [kinds[name].free_timeout for name in ("emulator", "shared", "plain")] == [
        30 * 60,
        None,
        None,
    ]


def test_an_emulator_kind_can_end_its_emulators_without_input_after_an_unused_timeout(
    config_path,
):
    write_config(
        config_path,
        '[kinds.emulator]\npreset = "android-emulator"\nunused_timeout = "3h"\n'
        '[kinds.shared]\npreset = "android-emulator"\nunused_timeout = "off"\n'
        '[kinds.plain]\npreset = "android-emulator"\n',
    )
    kinds = load_config().kinds
    assert [kinds[name].unused_timeout for name in ("emulator", "shared", "plain")] == [
        3 * 60 * 60,
        None,
        None,
    ]


def test_a_remote_kind_without_the_path_of_the_tool_says_how_to_find_it(config_path):
    write_config(config_path, '[kinds.remote]\npreset = "android-remote"\nproject = "p"\n')
    with pytest.raises(ConfigError, match="android.cli: .* Run `command -v android`"):
        load_config()


def test_a_new_counted_kind_needs_only_configuration(config_path, store, system):
    write_config(config_path, '[kinds.port]\ncount = 2\nidle_timeout = "off"\nhard_cap = "1h"\n')
    port = load_config().kinds["port"]
    lease = store.acquire(port.instances()[1], port.name, Holder(OWNER), timeouts=port.timeouts)
    assert (lease.resource, lease.idle_timeout) == ("port-1", None)
    system.advance(60 * 60 - 1)
    assert store.reap() == []
    system.advance(1)
    assert [(item.lease.void_reason, item.outcome) for item in store.reap()] == [
        (HARD_CAP, RELEASED)
    ]


def test_the_holder_rules_have_defaults_and_can_be_changed(config_path):
    assert load_config().holder.agents == DEFAULT_AGENTS == ("claude", "codex")
    assert load_config().holder.issue_pattern.search("xyz-183-paired").group(0) == "xyz-183"
    write_config(
        config_path, '[holder]\nagents = ["claude", "gemini"]\nissue_pattern = "#([0-9]+)"\n'
    )
    holder = load_config().holder
    assert holder.agents == ("claude", "gemini")
    assert holder.issue_pattern.pattern == "#([0-9]+)"


@pytest.mark.parametrize(
    ("value", "mode"), [(None, None), ("false", None), ("true", STRICT), ('"warn"', WARN)]
)
def test_the_adb_guard_is_strict_or_warns_only_when_the_operator_says_so(
    config_path, value, mode
):
    if value is not None:
        write_config(config_path, f"[guard]\nstrict = {value}\n")
    assert load_config().guard.strict == mode


@pytest.mark.parametrize(("value", "on"), [(None, True), ("true", True), ("false", False)])
def test_the_note_on_adb_devices_is_on_unless_the_operator_turns_it_off(config_path, value, on):
    if value is not None:
        write_config(config_path, f'[guard]\nstrict = "warn"\ndevices_note = {value}\n')
    assert load_config().guard.devices_note is on


def test_a_kind_can_get_its_instances_from_discovery(config_path):
    write_config(
        config_path,
        "[kinds.emulator]\n"
        'preset = "android-emulator"\n'
        'preselect = ["qa_*"]\n'
        "[kinds.lab]\n"
        'discover = ["/usr/local/bin/find-lab-devices", "--json"]\n'
        "[accounts]\n"
        'preselect = ["*@example.test"]\n'
        "[android]\n"
        'sdk = "/opt/android-sdk"\n',
    )
    loaded = load_config()
    emulator, lab = loaded.kinds["emulator"], loaded.kinds["lab"]
    assert (emulator.preset, emulator.preselect, emulator.discovered) == (
        "android-emulator",
        ("qa_*",),
        True,
    )
    assert lab.discover == ("/usr/local/bin/find-lab-devices", "--json")
    assert lab.instances() == ()
    assert loaded.account_preselect == ("*@example.test",)
    assert loaded.android == Android(sdk=Path("/opt/android-sdk"))
    assert not Kind("build", count=2).discovered


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("90s", 90), ("20m", 20 * 60), ("3h", 3 * 60 * 60), ("0s", 0), ("1440m", 24 * 60 * 60)],
)
def test_durations(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize(
    "text", ["", "20", "m", "-5m", "1.5h", "20 m", " 20m", "20M", "1h30m", "2d", "12345678s"]
)
def test_text_that_is_not_a_duration_is_refused(text):
    with pytest.raises(ValueError, match="not a duration"):
        parse_duration(text)


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("[timeouts]\nhard_cap = '3h'", "timeouts"),
        ("kinds = 3", "kinds"),
        ("[defaults]\ncount = 4", "defaults.count"),
        ("[defaults]\nhard_cap = 3", "defaults.hard_cap"),
        ("[defaults]\nhard_cap = 'off'", "defaults.hard_cap"),
        ("[defaults]\nboot_timeout = '0m'", "defaults.boot_timeout"),
        ("[defaults]\nidle_timeout = '0s'", "defaults.idle_timeout"),
        ("[defaults]\nidle_timeout = 'never'", "defaults.idle_timeout"),
        ("[kinds.build]\ncuont = 4", "kinds.build.cuont"),
        ("[kinds.Build]", "kinds.Build"),
        ("[kinds.'build slots']", "kinds.build slots"),
        ("[kinds]\nbuild = 4", "kinds.build"),
        ("[kinds.build]\ncount = 0", "kinds.build.count"),
        ("[kinds.build]\ncount = '4'", "kinds.build.count"),
        ("[kinds.build]\ncount = 4.0", "kinds.build.count"),
        ("[kinds.build]\ncount = true", "kinds.build.count"),
        (f"[kinds.build]\ncount = {MAX_COUNT + 1}", "kinds.build.count"),
        ("[kinds.build]\nowner_grace = '-1s'", "kinds.build.owner_grace"),
        ("[kinds.port]\ninstances = []", "kinds.port.instances"),
        ("[kinds.port]\ninstances = '9101'", "kinds.port.instances"),
        ("[kinds.port]\ninstances = [9101]", "kinds.port.instances"),
        ("[kinds.port]\ninstances = ['../9101']", "kinds.port.instances"),
        ("[kinds.port]\ninstances = ['91 01']", "kinds.port.instances"),
        ("[kinds.port]\ninstances = ['9101', '9102', '9101']", "kinds.port.instances"),
        (
            "[kinds.port]\ninstances = [" + ", ".join(f"'{n}'" for n in range(MAX_COUNT + 1)) + "]",
            "kinds.port.instances",
        ),
        ("[kinds.port]\ncount = 2\ninstances = ['9101']", "kinds.port.instances"),
        ("[kinds.build]\ncount = 2\n[kinds.port]\ninstances = ['build-1']", "kinds.port.instances"),
        ("[kinds.port]\ninstances = ['build-1']\n[kinds.build]\ncount = 2", "kinds.build.count"),
        (
            "[kinds.port]\ninstances = ['9101']\n[kinds.web]\ninstances = ['9101']",
            "kinds.web.instances",
        ),
        ("[kinds.emulator]\non_void = 'stop-avd'", "kinds.emulator.on_void"),
        ("[kinds.emulator]\non_void = []", "kinds.emulator.on_void"),
        ("[kinds.emulator]\non_void = ['', 'x']", "kinds.emulator.on_void"),
        ("[kinds.emulator]\non_void = ['stop-avd', 3]", "kinds.emulator.on_void"),
        ('[kinds.emulator]\non_void = ["stop\\u0000avd"]', "kinds.emulator.on_void"),
        ("[kinds.emulator]\non_void = ['stop-avd']", "kinds.emulator.on_void"),
        ("[kinds.emulator]\non_void = ['bin/stop-avd']", "kinds.emulator.on_void"),
        ("[kinds.emulator]\non_void = ['~/bin/stop-avd']", "kinds.emulator.on_void"),
        ("[kinds.emulator]\non_void = ['$HOME/bin/stop-avd']", "kinds.emulator.on_void"),
        ("[kinds.emulator]\non_acquire = ['reset-avd']", "kinds.emulator.on_acquire"),
        ("[kinds.emulator]\non_acquire = []", "kinds.emulator.on_acquire"),
        ("[kinds.emulator]\nrank = -1", "kinds.emulator.rank"),
        ("[kinds.emulator]\nrank = 1001", "kinds.emulator.rank"),
        ("[kinds.emulator]\nrank = '1'", "kinds.emulator.rank"),
        ("[kinds.emulator]\nrank = true", "kinds.emulator.rank"),
        ("[kinds.emulator]\nstop = 'yes'", "kinds.emulator.stop"),
        ("[kinds.emulator]\nstop = 1", "kinds.emulator.stop"),
        ("[kinds.emulator]\naffinity = 'no'", "kinds.emulator.affinity"),
        ("[defaults]\nstop = true", "defaults.stop"),
        ("[defaults]\ndrain_timeout = '0s'", "defaults.drain_timeout"),
        ("[kinds.emulator]\ndrain_timeout = 'off'", "kinds.emulator.drain_timeout"),
        ("[holder]\nagent = ['claude']", "holder.agent"),
        ("[holder]\nagents = 'claude'", "holder.agents"),
        ("[holder]\nagents = ['/usr/bin/claude']", "holder.agents"),
        ("[holder]\nissue_pattern = '('", "holder.issue_pattern"),
        ("[holder]\nissue_pattern = ''", "holder.issue_pattern"),
        ("[kinds.emulator]\npreset = 'ios-simulator'", "kinds.emulator.preset"),
        ("[kinds.emulator]\npreset = 'android-emulator'\ncount = 2", "kinds.emulator.preset"),
        ("[kinds.lab]\ndiscover = ['find-lab-devices']", "kinds.lab.discover"),
        ("[kinds.lab]\ninstances = ['a']\ndiscover = ['/bin/x']", "kinds.lab.discover"),
        ("[kinds.port]\ninstances = ['9101']\npreselect = ['9*']", "kinds.port.preselect"),
        ("[kinds.lab]\ndiscover = ['/bin/x']\npreselect = []", "kinds.lab.preselect"),
        ("[kinds.lab]\ndiscover = ['/bin/x']\npreselect = 'qa_*'", "kinds.lab.preselect"),
        ('[accounts]\npreselect = ["qa\\u001b@example.test"]', "accounts.preselect"),
        ("[accounts]\npattern = ['*']", "accounts.pattern"),
        ("[android]\nsdk = 'Library/Android/sdk'", "android.sdk"),
        ("[android]\ncli = 'android'", "android.cli"),
        ("[android]\ncli_state = '.android/cli'", "android.cli_state"),
        ("[kinds.remote]\npreset = 'android-remote'", "kinds.remote.project"),
        ("[kinds.remote]\npreset = 'android-remote'\nproject = ''", "kinds.remote.project"),
        (
            "[kinds.remote]\npreset = 'android-remote'\nproject = 'my project'",
            "kinds.remote.project",
        ),
        ("[kinds.remote]\npreset = 'android-remote'\nproject = 7", "kinds.remote.project"),
        ("[kinds.remote]\npreset = 'android-remote'\nproject = 'a/b'", "kinds.remote.project"),
        ("[kinds.device]\npreset = 'android-device'\nproject = 'p'", "kinds.device.project"),
        ("[kinds.build]\ncount = 1\npaid = 'yes'", "kinds.build.paid"),
        ("[kinds.device]\npreset = 'android-device'\nstart_args = []", "kinds.device.start_args"),
        ("[kinds.e]\npreset = 'android-emulator'\nstart_args = '-no-window'", "kinds.e.start_args"),
        ("[kinds.e]\npreset = 'android-emulator'\nstart_args = ['']", "kinds.e.start_args"),
        ("[kinds.e]\npreset = 'android-emulator'\nstart_args = ['-port']", "kinds.e.start_args"),
        ("[kinds.e]\npreset = 'android-emulator'\nstart_args = ['-avd']", "kinds.e.start_args"),
        ("[kinds.e]\npreset = 'android-emulator'\nstart_args = ['@x']", "kinds.e.start_args"),
        ("[kinds.e]\npreset = 'android-emulator'\nunmanaged = 'yes'", "kinds.e.unmanaged"),
        ("[kinds.device]\npreset = 'android-device'\nunmanaged = 'skip'", "kinds.device.unmanaged"),
        ("[kinds.build]\ncount = 1\nunmanaged = 'grant'", "kinds.build.unmanaged"),
        ("[kinds.e]\npreset = 'android-emulator'\nfree_timeout = 30", "kinds.e.free_timeout"),
        ("[kinds.e]\npreset = 'android-emulator'\nfree_timeout = '0s'", "kinds.e.free_timeout"),
        ("[kinds.e]\npreset = 'android-emulator'\nfree_timeout = 'never'", "kinds.e.free_timeout"),
        (
            "[kinds.remote]\npreset = 'android-remote'\nproject = 'p'\nfree_timeout = '30m'",
            "kinds.remote.free_timeout",
        ),
        ("[kinds.build]\ncount = 1\nfree_timeout = '30m'", "kinds.build.free_timeout"),
        ("[defaults]\nfree_timeout = '30m'", "defaults.free_timeout"),
        ("[kinds.e]\npreset = 'android-emulator'\nunused_timeout = 3", "kinds.e.unused_timeout"),
        ("[kinds.e]\npreset = 'android-emulator'\nunused_timeout = '0s'", "kinds.e.unused_timeout"),
        (
            "[kinds.device]\npreset = 'android-device'\nunused_timeout = '3h'",
            "kinds.device.unused_timeout",
        ),
        ("[kinds.build]\ncount = 1\nunused_timeout = '3h'", "kinds.build.unused_timeout"),
        ("[defaults]\nunused_timeout = '3h'", "defaults.unused_timeout"),
        ("[android]\nadb = '/opt/adb'", "android.adb"),
        ("[guard]\nstrict = 'yes'", "guard.strict"),
        ("[guard]\nstrict = 'strict'", "guard.strict"),
        ("[guard]\nstrict = 'Warn'", "guard.strict"),
        ("[guard]\nstrict = 1", "guard.strict"),
        ("[guard]\nstrictly = true", "guard.strictly"),
        ("[guard]\ndevices_note = 'no'", "guard.devices_note"),
    ],
)
def test_a_configuration_that_is_not_valid_is_refused(config_path, text, key):
    write_config(config_path, text)
    with pytest.raises(ConfigError) as exc:
        load_config()
    assert str(exc.value).startswith(f"{config_path}: {key}: ")


def test_a_file_that_is_not_toml_is_refused(config_path):
    write_config(config_path, "[kinds.build\ncount = 4\n")
    with pytest.raises(ConfigError, match=r"line 1"):
        load_config()


def test_a_file_that_others_can_write_to_is_refused(config_path):
    write_config(config_path, "").chmod(0o666)
    with pytest.raises(ConfigError, match="can write"):
        load_config()


def test_a_file_of_root_is_accepted(config_path):
    write_config(config_path, "")
    info = os.stat(config_path)
    as_root = os.stat_result((info.st_mode, *info[1:4], 0, *info[5:]))
    assert as_root.st_uid == 0
    config._check_file(config_path, as_root)


def test_a_file_of_another_user_is_refused(config_path, monkeypatch):
    write_config(config_path, "")
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)
    with pytest.raises(ConfigError, match="another user"):
        load_config()


def test_a_path_that_is_not_a_regular_file_is_refused(config_path):
    config_path.mkdir()
    with pytest.raises(ConfigError, match="not a regular file"):
        load_config()


def test_a_fifo_is_refused_without_waiting_for_a_writer(config_path):
    os.mkfifo(config_path, 0o600)
    with pytest.raises(ConfigError, match="not a regular file"):
        load_config()


def test_the_example_configuration_of_the_design_loads(config_path):
    design = (Path(__file__).resolve().parents[1] / "docs" / "DESIGN.md").read_text()
    section = design[design.index("## 15. Using banksman from a project") :]
    example = section[section.index("```toml\n") + len("```toml\n") : section.index("```\n", 1)]
    loaded = load_config(write_config(config_path, example))
    assert sorted(loaded.kinds) == ["device", "emulator", "port", "sdk"]
    assert loaded.kinds["emulator"].preselect == ("e2e_*",)
    assert loaded.kinds["sdk"].instances() == ("sdk-0",)
    assert loaded.account_preselect == ("*@example.test",)


def test_the_operator_can_limit_the_emulators_that_run(config_path):
    write_config(config_path, "[android]\nmax_emulators = 3\n")
    assert load_config().android.max_emulators == 3
    assert Android().max_emulators is None


@pytest.mark.parametrize("value", ["0", "-1", "true", '"3"', "2.5"])
def test_a_limit_of_the_emulators_is_a_whole_number_above_0(config_path, value):
    write_config(config_path, f"[android]\nmax_emulators = {value}\n")
    with pytest.raises(ConfigError, match="android.max_emulators: must be a whole number"):
        load_config()
