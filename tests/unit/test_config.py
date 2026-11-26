"""Level A: the configuration loader (ARCHITECTURE.md 4.4 "Settings"; backlog M0-05).

Every value here is made up for the test; none is a real address or a secret.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
import yaml

from kidschat.config import (
    WHOLE_FILE,
    AppConfig,
    BackupConfig,
    Config,
    ConfigError,
    ConfigProblem,
    EmailAlertConfig,
    GenerationConfig,
    HostConfig,
    ModelServerConfig,
    PortsConfig,
    TimeLimitsConfig,
    load_config,
    parse_config,
)

pytestmark = pytest.mark.unit

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_FILE = REPOSITORY_ROOT / "config.example.yaml"

HOST_ADDRESS = "192.168.1.50"


def settings(**groups: Any) -> dict[str, Any]:
    """The smallest valid configuration, with the given groups added or replaced."""
    return {"host": {"address": HOST_ADDRESS}, **groups}


def refused(raw: Any) -> ConfigError:
    """Parse settings that must be refused, and hand back the refusal."""
    with pytest.raises(ConfigError) as caught:
        parse_config(raw)
    return caught.value


def refused_fields(raw: Any) -> list[str]:
    return [problem.field for problem in refused(raw).problems]


def write_config(folder: Path, text: str) -> Path:
    path = folder / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


# --- Defaults ---------------------------------------------------------------------------


DEFAULTS = [
    # (group, setting, the value used when the setting is left out)
    ("host", "local_name", None),
    ("ports", "family", 443),
    ("ports", "setup", 80),
    ("ports", "parent", 8443),
    ("app", "family_port", 8000),
    ("app", "parent_port", 8001),
    ("model_server", "address", "http://ollama:11434"),
    ("model_server", "model_location", "volume"),
    ("generation", "temperature", 0.3),
    ("generation", "top_p", None),
    ("generation", "seed", None),
    ("time_limits", "answer_seconds", 60),
    ("time_limits", "safety_check_seconds", 10),
    ("backup", "daily_at", "03:15"),
    ("email_alert", "enabled", False),
    ("email_alert", "address", None),
]


def every_setting_in_the_schema() -> set[tuple[str, str]]:
    """(group, setting) for each setting there is, read from the dataclasses themselves."""
    config = Config(host=HostConfig(address=HOST_ADDRESS))
    return {
        (group.name, setting.name)
        for group in dataclasses.fields(config)
        for setting in dataclasses.fields(getattr(config, group.name))
    }


@pytest.mark.parametrize(("group", "setting", "expected"), DEFAULTS)
def test_default_applies_when_the_setting_is_left_out(
    group: str, setting: str, expected: object
) -> None:
    config = parse_config(settings())
    assert getattr(getattr(config, group), setting) == expected


def test_defaults_table_above_covers_every_setting_but_the_required_one() -> None:
    """If a setting is added to the schema, this fails until the tests know about it."""
    covered = {(group, setting) for group, setting, _expected in DEFAULTS}
    assert every_setting_in_the_schema() - covered == {("host", "address")}


def test_host_address_is_the_one_required_setting() -> None:
    error = refused({})
    assert error.problems == (
        ConfigProblem(
            "host.address",
            "is needed: the host PC's address on the home network, such as 192.168.1.50",
        ),
    )


@pytest.mark.parametrize(
    "group",
    ["ports", "app", "model_server", "generation", "time_limits", "backup", "email_alert"],
)
def test_group_left_empty_is_the_same_as_group_left_out(group: str) -> None:
    assert parse_config(settings(**{group: None})) == parse_config(settings())


def test_defaults_are_the_same_for_a_config_built_by_hand() -> None:
    assert parse_config(settings()) == Config(host=HostConfig(address=HOST_ADDRESS))


# --- Valid values are kept as written ------------------------------------------------------


@pytest.mark.parametrize(
    ("group", "setting", "value"),
    [
        ("host", "address", "10.0.0.7"),
        ("host", "address", "10.255.255.254"),
        ("host", "address", "172.16.0.1"),
        ("host", "address", "172.31.255.254"),
        ("host", "address", "192.168.0.10"),
        ("host", "local_name", "chat.home.arpa"),
        ("host", "local_name", "kids-chat.den.home.arpa"),
        ("host", "local_name", None),
        ("ports", "family", 1),
        ("ports", "setup", 8080),
        ("ports", "parent", 65535),
        ("app", "family_port", 9000),
        ("app", "parent_port", 9001),
        ("model_server", "address", "http://host.docker.internal:11434"),
        ("model_server", "address", "http://172.17.0.1:11434"),
        ("model_server", "address", "http://ollama"),
        ("model_server", "model_location", "/mnt/e/kids-chatbot/models"),
        ("generation", "temperature", 0.0),
        ("generation", "temperature", 2.0),
        ("generation", "top_p", 0.0),
        ("generation", "top_p", 0.9),
        ("generation", "top_p", 1.0),
        ("generation", "top_p", None),
        ("generation", "seed", 0),
        ("generation", "seed", 20261122),
        ("generation", "seed", 2**32 - 1),
        ("generation", "seed", None),
        ("time_limits", "answer_seconds", 1),
        ("time_limits", "answer_seconds", 120),
        ("time_limits", "answer_seconds", 3600),
        ("time_limits", "safety_check_seconds", 4),
        ("time_limits", "safety_check_seconds", 3600),
        ("backup", "daily_at", "00:00"),
        ("backup", "daily_at", "23:59"),
        ("email_alert", "enabled", False),
        ("email_alert", "address", "parent@example.org"),
        ("email_alert", "address", None),
    ],
)
def test_valid_value_is_kept(group: str, setting: str, value: object) -> None:
    raw = settings()
    raw.setdefault(group, {})
    raw[group] = {**raw[group], setting: value}
    config = parse_config(raw)
    assert getattr(getattr(config, group), setting) == value


def test_whole_number_is_accepted_for_temperature_and_becomes_a_float() -> None:
    temperature = parse_config(settings(generation={"temperature": 1})).generation.temperature
    assert temperature == 1.0
    assert isinstance(temperature, float)


def test_email_alert_enabled_with_an_address() -> None:
    config = parse_config(settings(email_alert={"enabled": True, "address": "parent@example.org"}))
    assert config.email_alert == EmailAlertConfig(enabled=True, address="parent@example.org")


# --- Invalid values: at least one test per setting, the setting named each time -----------

A_LIST = [1, 2]
A_GROUP = {"a": 1}


INVALID_VALUES = [
    # (group, setting, a value that must be refused)
    #
    # host.address: an IPv4 address as text, in one of the ranges home networks use
    ("host", "address", "127.0.0.1"),  # the PC talking to itself
    ("host", "address", "0.0.0.0"),  # every address at once
    ("host", "address", "224.0.0.1"),  # multicast
    ("host", "address", "255.255.255.255"),  # broadcast
    ("host", "address", "169.254.10.10"),  # what a PC gives itself when the router gives none
    ("host", "address", "8.8.8.8"),  # public
    ("host", "address", "172.15.255.255"),  # just below 172.16.0.0/12
    ("host", "address", "172.32.0.1"),  # just above it
    ("host", "address", "192.169.1.50"),
    ("host", "address", "11.0.0.7"),
    ("host", "address", "192.168.1"),
    ("host", "address", "192.168.1.256"),
    ("host", "address", "chat.home.arpa"),
    ("host", "address", "https://192.168.1.50"),
    ("host", "address", "fe80::1"),
    ("host", "address", ""),
    ("host", "address", 19216801),
    ("host", "address", None),
    # host.local_name: ends in .home.arpa
    ("host", "local_name", "chat.local"),
    ("host", "local_name", "chat.example.com"),
    ("host", "local_name", "home.arpa"),
    ("host", "local_name", ".home.arpa"),
    ("host", "local_name", "Chat.home.arpa"),
    ("host", "local_name", "my chat.home.arpa"),
    ("host", "local_name", "https://chat.home.arpa"),
    ("host", "local_name", "chat.home.arpa."),
    ("host", "local_name", 5),
    ("host", "local_name", True),
    # ports.*: whole numbers from 1 to 65535
    ("ports", "family", 0),
    ("ports", "family", 65536),
    ("ports", "family", -443),
    ("ports", "family", "443"),
    ("ports", "family", True),
    ("ports", "family", 443.0),
    ("ports", "family", None),
    ("ports", "setup", 0),
    ("ports", "setup", "80"),
    ("ports", "setup", False),
    ("ports", "setup", A_LIST),
    ("ports", "parent", 70000),
    ("ports", "parent", "8443"),
    ("ports", "parent", True),
    ("ports", "parent", A_GROUP),
    # app.*: the same rule
    ("app", "family_port", 0),
    ("app", "family_port", "8000"),
    ("app", "family_port", True),
    ("app", "parent_port", 65536),
    ("app", "parent_port", "8001"),
    ("app", "parent_port", None),
    # model_server.address: plain http, host, optional port, nothing after
    ("model_server", "address", "ollama:11434"),
    ("model_server", "address", "https://ollama:11434"),
    ("model_server", "address", "ftp://ollama:11434"),
    ("model_server", "address", "http://"),
    ("model_server", "address", "http://ollama:port"),
    ("model_server", "address", "http://ollama:0"),
    ("model_server", "address", "http://ollama:70000"),
    ("model_server", "address", "http://ollama:11434/"),
    ("model_server", "address", "http://ollama:11434/api"),
    ("model_server", "address", "http://ollama:11434?x=1"),
    ("model_server", "address", "http://olla ma:11434"),
    ("model_server", "address", "http://someone:made-up@ollama:11434"),
    ("model_server", "address", ""),
    ("model_server", "address", 11434),
    ("model_server", "address", None),
    # model_server.model_location: "volume" or an absolute path
    ("model_server", "model_location", "models"),
    ("model_server", "model_location", "./models"),
    ("model_server", "model_location", "Volume"),
    ("model_server", "model_location", "E:\\models"),
    ("model_server", "model_location", ""),
    ("model_server", "model_location", 3),
    ("model_server", "model_location", None),
    # generation.temperature: a number from 0.0 to 2.0
    ("generation", "temperature", -0.1),
    ("generation", "temperature", 2.1),
    ("generation", "temperature", "0.3"),
    ("generation", "temperature", True),
    ("generation", "temperature", float("nan")),
    ("generation", "temperature", float("inf")),
    ("generation", "temperature", None),
    # generation.top_p: a number from 0.0 to 1.0, or unset
    ("generation", "top_p", -0.01),
    ("generation", "top_p", 1.01),
    ("generation", "top_p", "0.9"),
    ("generation", "top_p", False),
    ("generation", "top_p", float("nan")),
    # generation.seed: a whole number from 0 to 2**32 - 1, or unset
    ("generation", "seed", -1),
    ("generation", "seed", 2**32),
    ("generation", "seed", 10**30),
    ("generation", "seed", 1.5),
    ("generation", "seed", "7"),
    ("generation", "seed", True),
    ("generation", "seed", A_LIST),
    # time_limits.*: whole seconds, from 1 to 3600
    ("time_limits", "answer_seconds", 0),
    ("time_limits", "answer_seconds", -60),
    ("time_limits", "answer_seconds", 3601),
    ("time_limits", "answer_seconds", 10**30),
    ("time_limits", "answer_seconds", 60.5),
    ("time_limits", "answer_seconds", "60"),
    ("time_limits", "answer_seconds", True),
    ("time_limits", "answer_seconds", None),
    ("time_limits", "safety_check_seconds", 0),
    ("time_limits", "safety_check_seconds", -1),
    ("time_limits", "safety_check_seconds", 3601),
    ("time_limits", "safety_check_seconds", 4.0),
    ("time_limits", "safety_check_seconds", "4"),
    ("time_limits", "safety_check_seconds", True),
    # backup.daily_at: "HH:MM" on the 24-hour clock
    ("backup", "daily_at", "24:00"),
    ("backup", "daily_at", "12:60"),
    ("backup", "daily_at", "3:15"),
    ("backup", "daily_at", "03:15:00"),
    ("backup", "daily_at", "3.15pm"),
    ("backup", "daily_at", "03:15 "),
    ("backup", "daily_at", ""),
    ("backup", "daily_at", 795),
    ("backup", "daily_at", None),
    # email_alert.enabled: true or false
    ("email_alert", "enabled", "true"),
    ("email_alert", "enabled", "yes"),
    ("email_alert", "enabled", 1),
    ("email_alert", "enabled", 0),
    ("email_alert", "enabled", None),
    # email_alert.address: shaped like an e-mail address (checked even while disabled)
    ("email_alert", "address", "parent"),
    ("email_alert", "address", "parent@"),
    ("email_alert", "address", "@example.org"),
    ("email_alert", "address", "parent@example"),
    ("email_alert", "address", "parent@@example.org"),
    ("email_alert", "address", "parent @example.org"),
    ("email_alert", "address", "parent@example..org"),
    ("email_alert", "address", ""),
    ("email_alert", "address", 5),
]


@pytest.mark.parametrize(("group", "setting", "bad_value"), INVALID_VALUES)
def test_invalid_value_is_refused_with_the_setting_named(
    group: str, setting: str, bad_value: object
) -> None:
    raw = settings()
    raw[group] = {**raw.get(group, {}), setting: bad_value}
    error = refused(raw)
    assert [problem.field for problem in error.problems] == [f"{group}.{setting}"]
    assert f"{group}.{setting}: " in str(error)


def test_invalid_table_above_covers_every_setting() -> None:
    covered = {(group, setting) for group, setting, _bad_value in INVALID_VALUES}
    assert covered == every_setting_in_the_schema()


@pytest.mark.parametrize(
    ("raw", "expected_message"),
    [
        (
            settings(ports={"family": "443"}),
            "must be a whole number from 1 to 65535, not text",
        ),
        (
            settings(ports={"family": True}),
            "must be a whole number from 1 to 65535, not true or false",
        ),
        (
            settings(generation={"temperature": 2.5}),
            "must be a number from 0.0 to 2.0",
        ),
        (
            settings(time_limits={"answer_seconds": 0}),
            "must be a whole number from 1 to 3600",
        ),
        (
            settings(time_limits={"safety_check_seconds": 3601}),
            "must be a whole number from 1 to 3600",
        ),
        (
            settings(generation={"seed": -1}),
            "must be a whole number from 0 to 4294967295",
        ),
        (
            settings(generation={"seed": "7"}),
            "must be a whole number from 0 to 4294967295, not text",
        ),
        (
            settings(host={"address": "127.0.0.1"}),
            "must be the host PC's address on the home network, such as 192.168.1.50: four "
            "numbers beginning 10., 172.16. to 172.31., or 192.168.",
        ),
        (
            settings(host={"address": "chat.home.arpa"}),
            "must be the host PC's address on the home network, such as 192.168.1.50: four "
            "numbers beginning 10., 172.16. to 172.31., or 192.168.",
        ),
        (
            settings(generation={"temperature": None}),
            "has no value; give one, or remove the line for the default",
        ),
        (
            settings(email_alert={"enabled": 1}),
            "must be true or false, not a number",
        ),
    ],
)
def test_messages_say_what_is_wanted_and_what_kind_of_thing_was_found(
    raw: dict[str, Any], expected_message: str
) -> None:
    (problem,) = refused(raw).problems
    assert problem.message == expected_message


@pytest.mark.parametrize(
    ("group", "setting"),
    [
        ("host", "address"),
        ("host", "local_name"),
        ("ports", "family"),
        ("model_server", "address"),
        ("model_server", "model_location"),
        ("generation", "temperature"),
        ("generation", "seed"),
        ("time_limits", "answer_seconds"),
        ("backup", "daily_at"),
        ("email_alert", "enabled"),
        ("email_alert", "address"),
    ],
)
def test_messages_never_repeat_what_was_written(group: str, setting: str) -> None:
    """A secret typed on the wrong line must not be copied into an error or a log (7.7)."""
    raw = settings()
    raw[group] = {**raw.get(group, {}), setting: "made-up-value"}
    error = refused(raw)
    assert [problem.field for problem in error.problems] == [f"{group}.{setting}"]
    assert "made-up-value" not in str(error)


def test_model_server_address_with_a_password_is_refused_without_repeating_it() -> None:
    error = refused(settings(model_server={"address": "http://someone:made-up@ollama:11434"}))
    assert [problem.field for problem in error.problems] == ["model_server.address"]
    assert "secrets do not belong in this file" in str(error)
    assert "made-up" not in str(error)


# --- Rules that involve more than one setting ------------------------------------------------


@pytest.mark.parametrize(
    ("ports", "field"),
    [
        ({"family": 443, "setup": 443}, "ports.setup"),
        ({"family": 8443}, "ports.parent"),
        ({"setup": 9000, "parent": 9000}, "ports.parent"),
        ({"family": 80}, "ports.setup"),
    ],
)
def test_front_door_ports_must_all_differ(ports: dict[str, int], field: str) -> None:
    assert refused_fields(settings(ports=ports)) == [field]


def test_app_ports_must_differ() -> None:
    error = refused(settings(app={"family_port": 8001}))
    assert error.problems == (
        ConfigProblem("app.parent_port", "must differ from app.family_port; both are 8001"),
    )


def test_refused_port_is_not_then_compared_with_the_others() -> None:
    """A port that is wrong is reported once, not again as a clash with a default."""
    assert refused_fields(settings(ports={"setup": "80", "parent": 80})) == ["ports.setup"]


def test_app_ports_may_repeat_front_door_ports() -> None:
    """The two sets live in different places (container and host PC), so they may overlap."""
    config = parse_config(settings(ports={"parent": 8000}, app={"family_port": 8000}))
    assert config.ports.parent == config.app.family_port == 8000


@pytest.mark.parametrize("email_alert", [{"enabled": True}, {"enabled": True, "address": None}])
def test_email_address_is_required_when_the_alert_is_enabled(
    email_alert: dict[str, Any],
) -> None:
    error = refused(settings(email_alert=email_alert))
    assert error.problems == (
        ConfigProblem(
            "email_alert.address", "is needed when enabled is true: the parent's e-mail address"
        ),
    )


def test_email_address_may_be_kept_while_the_alert_is_disabled() -> None:
    config = parse_config(settings(email_alert={"address": "parent@example.org"}))
    assert config.email_alert == EmailAlertConfig(enabled=False, address="parent@example.org")


# --- Unknown settings -----------------------------------------------------------------------


def test_unknown_group_is_refused() -> None:
    error = refused(settings(generaton={"temperature": 0.3}))
    assert error.problems == (
        ConfigProblem(
            "generaton", "is not a setting (check the spelling against config.example.yaml)"
        ),
    )


def test_the_time_zone_is_not_a_setting() -> None:
    """The household's time zone is fixed as Europe/Dublin (5.1); 4.4 lists no setting for it."""
    assert "display" not in [group.name for group in dataclasses.fields(Config)]
    error = refused(settings(display={"timezone": "Europe/London"}))
    assert error.problems == (
        ConfigProblem(
            "display", "is not a setting (check the spelling against config.example.yaml)"
        ),
    )


@pytest.mark.parametrize(
    "group",
    [
        "host",
        "ports",
        "app",
        "model_server",
        "generation",
        "time_limits",
        "backup",
        "email_alert",
    ],
)
def test_unknown_setting_in_a_group_is_refused(group: str) -> None:
    raw = settings()
    raw[group] = {**raw.get(group, {}), "colour": "green"}
    assert refused_fields(raw) == [f"{group}.colour"]


def test_setting_name_that_is_not_text_is_refused() -> None:
    assert refused_fields(settings(ports={443: "family"})) == ["ports.443"]


@pytest.mark.parametrize("not_a_group", ["text", 5, True, A_LIST])
def test_group_that_is_not_a_group_is_refused(not_a_group: object) -> None:
    assert refused_fields(settings(generation=not_a_group)) == ["generation"]


def test_host_that_is_not_a_group_is_reported_once() -> None:
    assert refused_fields({"host": HOST_ADDRESS}) == ["host"]


# --- No secrets in this file (7.7) ---------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "password",
        "smtp_password",
        "Password",
        "secret",
        "unlock_secret",
        "token",
        "api_token",
        "key",
        "backup_key",
        "API_KEY",
    ],
)
@pytest.mark.parametrize("place", ["top level", "known group", "unknown group", "list"])
def test_setting_named_like_a_secret_is_refused(name: str, place: str) -> None:
    value = "made-up-value"
    raw, field = {
        "top level": (settings(**{name: value}), name),
        "known group": (settings(email_alert={name: value}), f"email_alert.{name}"),
        "unknown group": (settings(mail={"server": {name: value}}), f"mail.server.{name}"),
        "list": (settings(email_alert={"address": [{name: value}]}), f"email_alert.address.{name}"),
    }[place]
    error = refused(raw)
    assert (
        ConfigProblem(
            field,
            "looks like a secret; secrets do not belong in this file — remove it "
            "(ARCHITECTURE.md 7.7)",
        )
        in error.problems
    )
    # Said once for that name, not a second time as an unknown setting; the value never shown.
    assert [problem.field for problem in error.problems].count(field) == 1
    assert value not in str(error)


def test_schema_has_no_setting_named_like_a_secret() -> None:
    """The refusal must never catch one of our own settings."""
    names = [group.name for group in dataclasses.fields(Config)]
    names += [
        setting.name
        for group_type in (
            HostConfig,
            PortsConfig,
            AppConfig,
            ModelServerConfig,
            GenerationConfig,
            TimeLimitsConfig,
            BackupConfig,
            EmailAlertConfig,
        )
        for setting in dataclasses.fields(group_type)
    ]
    for name in names:
        assert not any(word in name for word in ("password", "secret", "token", "key")), name


def test_settings_that_refer_to_themselves_do_not_hang_the_check() -> None:
    loop: dict[str, Any] = {}
    loop["again"] = loop
    assert refused_fields(settings(loop=loop)) == ["loop"]


# --- Every problem is reported, not only the first ---------------------------------------------


def test_several_problems_are_reported_together() -> None:
    error = refused(
        {
            "host": {"address": "not-an-address", "local_name": "chat.local"},
            "ports": {"family": "443"},
            "generation": {"temperature": 9, "top_p": 2, "warmth": 1},
            "time_limits": {"answer_seconds": 0},
            "backup": {"daily_at": "25:00"},
            "email_alert": {"enabled": True},
            "extras": {},
            "smtp_password": "made-up-value",
        }
    )
    assert sorted(problem.field for problem in error.problems) == [
        "backup.daily_at",
        "email_alert.address",
        "extras",
        "generation.temperature",
        "generation.top_p",
        "generation.warmth",
        "host.address",
        "host.local_name",
        "ports.family",
        "smtp_password",
        "time_limits.answer_seconds",
    ]


def test_error_text_has_a_heading_and_one_problem_per_line() -> None:
    error = refused(settings(ports={"family": 0}, generation={"temperature": 3.5}))
    assert str(error).splitlines() == [
        "The configuration cannot be used (2 problems):",
        "  ports.family: must be a whole number from 1 to 65535",
        "  generation.temperature: must be a number from 0.0 to 2.0",
    ]


def test_error_carries_field_and_message_pairs() -> None:
    error = refused(settings(generation={"temperature": 3.5}))
    assert error.problems == (("generation.temperature", "must be a number from 0.0 to 2.0"),)
    (problem,) = error.problems
    assert problem.field == "generation.temperature"
    assert problem.message == "must be a number from 0.0 to 2.0"


def test_error_can_be_built_from_plain_pairs() -> None:
    error = ConfigError([("ports.family", "is wrong")], source="config.yaml")
    assert error.problems == (ConfigProblem("ports.family", "is wrong"),)
    assert str(error) == "config.yaml cannot be used (1 problem):\n  ports.family: is wrong"


@pytest.mark.parametrize("not_settings", [A_LIST, "host", 5, None])
def test_parse_config_refuses_what_is_not_a_mapping(not_settings: object) -> None:
    assert refused_fields(not_settings) == [WHOLE_FILE]


# --- The result cannot be changed ----------------------------------------------------------


def test_config_is_frozen() -> None:
    config = parse_config(settings())
    with pytest.raises(dataclasses.FrozenInstanceError):
        config.generation = GenerationConfig(temperature=1.0)  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        config.generation.temperature = 1.0  # type: ignore[misc]


def test_parsing_leaves_the_given_mapping_alone() -> None:
    raw = settings(ports={"family": 444})
    parse_config(raw)
    assert raw == {"host": {"address": HOST_ADDRESS}, "ports": {"family": 444}}


# --- Reading the file ----------------------------------------------------------------------


def test_load_config_reads_a_file(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        "host:\n"
        "  address: 10.0.0.7\n"
        "  local_name: chat.home.arpa\n"
        "generation:\n"
        "  temperature: 0.5\n"
        "  seed: 7\n"
        "backup:\n"
        '  daily_at: "13:15"\n'
        "email_alert:\n"
        "  enabled: true\n"
        "  address: parent@example.org\n",
    )
    config = load_config(path)
    assert config.host == HostConfig(address="10.0.0.7", local_name="chat.home.arpa")
    assert config.generation == GenerationConfig(temperature=0.5, top_p=None, seed=7)
    assert config.backup == BackupConfig(daily_at="13:15")
    assert config.email_alert == EmailAlertConfig(enabled=True, address="parent@example.org")
    assert config.ports == PortsConfig()
    assert config.app == AppConfig()
    assert config.model_server == ModelServerConfig()
    assert config.time_limits == TimeLimitsConfig()


def test_load_config_accepts_the_path_as_text(tmp_path: Path) -> None:
    path = write_config(tmp_path, f"host:\n  address: {HOST_ADDRESS}\n")
    assert load_config(str(path)) == load_config(path)


def test_missing_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert caught.value.problems == (
        ConfigProblem(
            WHOLE_FILE,
            "the file was not found; copy config.example.yaml to config.yaml and edit it",
        ),
    )
    assert str(caught.value).splitlines() == [
        f"{path} cannot be used (1 problem):",
        "  the file was not found; copy config.example.yaml to config.yaml and edit it",
    ]


def test_folder_in_place_of_the_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(tmp_path)
    (problem,) = caught.value.problems
    assert problem.field == WHOLE_FILE
    assert problem.message.startswith("the file could not be opened")


def test_file_that_is_not_text_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_bytes(b"\xff\xfe\x00host")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert caught.value.problems == (
        ConfigProblem(WHOLE_FILE, "the file is not plain text (it must be saved as UTF-8)"),
    )


def test_unreadable_yaml_is_refused_with_the_line(tmp_path: Path) -> None:
    path = write_config(tmp_path, "host:\n  address: 10.0.0.7\n ports: [unfinished\n")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    (problem,) = caught.value.problems
    assert problem.field == WHOLE_FILE
    assert problem.message.startswith("the file is not valid YAML at line 3, column ")


@pytest.mark.parametrize(
    ("text", "expected_start"),
    [
        ("- host\n- ports\n", "the file must be groups of settings"),
        ("just some words\n", "the file must be groups of settings"),
        ("42\n", "the file must be groups of settings"),
        ("", "the file is empty"),
        ("# only a comment\n", "the file is empty"),
    ],
)
def test_top_level_that_is_not_a_mapping_is_refused(
    tmp_path: Path, text: str, expected_start: str
) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(write_config(tmp_path, text))
    (problem,) = caught.value.problems
    assert problem.field == WHOLE_FILE
    assert problem.message.startswith(expected_start)


def test_setting_written_twice_is_refused_with_the_line(tmp_path: Path) -> None:
    path = write_config(
        tmp_path, f"host:\n  address: {HOST_ADDRESS}\nports:\n  family: 443\n  family: 444\n"
    )
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert caught.value.problems == (
        ConfigProblem(
            WHOLE_FILE, 'the file is not valid YAML at line 5, column 3: "family" is written twice'
        ),
    )


def test_yaml_the_loader_cannot_place_is_still_refused(tmp_path: Path) -> None:
    """A stray control character: PyYAML gives no line for it, so none is promised."""
    path = write_config(tmp_path, "host:\n  address: 10.0.0.7\x07\n")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert caught.value.problems == (
        ConfigProblem(WHOLE_FILE, "the file is not valid YAML: it could not be understood"),
    )


def test_setting_name_that_is_a_list_is_refused(tmp_path: Path) -> None:
    path = write_config(tmp_path, "? [host, ports]\n: 1\n")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert [problem.field for problem in caught.value.problems] == [WHOLE_FILE]


def test_date_where_text_is_wanted_is_named_as_a_date(tmp_path: Path) -> None:
    """YAML reads 2026-11-22 without quotes as a date, a kind the messages must cope with."""
    path = write_config(tmp_path, f"host:\n  address: {HOST_ADDRESS}\n  local_name: 2026-11-22\n")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert caught.value.problems == (
        ConfigProblem("host.local_name", "must be a name such as chat.home.arpa, not a date"),
    )


@pytest.mark.parametrize(
    ("line", "expected_message"),
    [
        (
            "generation:\n  seed: " + "9" * 5000 + "\n",
            "the file is not valid YAML: it holds a value that cannot be read, such as a "
            "number that is far too long or a date that does not exist",
        ),
        (
            "  local_name: 2026-13-45\n",
            "the file is not valid YAML: it holds a value that cannot be read, such as a "
            "number that is far too long or a date that does not exist",
        ),
        (
            "generation: " + "[" * 5000 + "\n",
            "the file is not valid YAML: its brackets or groups are nested too deeply",
        ),
        (
            "generation: " + "{a: " * 5000 + "\n",
            "the file is not valid YAML: its brackets or groups are nested too deeply",
        ),
    ],
    ids=[
        "a number of 5000 digits",
        "a date that does not exist",
        "5000 nested brackets",
        "5000 nested groups",
    ],
)
def test_yaml_that_breaks_the_reader_is_still_refused_as_a_configuration_error(
    tmp_path: Path, line: str, expected_message: str
) -> None:
    """Whatever is in the file, the only error load_config raises is ConfigError."""
    path = write_config(tmp_path, f"host:\n  address: {HOST_ADDRESS}\n{line}")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert caught.value.problems == (ConfigProblem(WHOLE_FILE, expected_message),)
    assert "999" not in str(caught.value)
    assert "2026-13-45" not in str(caught.value)


@pytest.mark.parametrize(
    ("word", "expected"),
    [("true", True), ("yes", True), ("on", True), ("false", False), ("no", False), ("off", False)],
)
def test_true_and_false_and_the_other_words_yaml_reads_as_them(
    tmp_path: Path, word: str, expected: bool
) -> None:
    """YAML 1.1 reads yes, no, on and off without quotes as true and false; so do we."""
    path = write_config(
        tmp_path,
        f"host:\n  address: {HOST_ADDRESS}\n"
        f"email_alert:\n  enabled: {word}\n  address: parent@example.org\n",
    )
    assert load_config(path).email_alert.enabled is expected


def test_known_limit_a_port_written_with_a_zero_in_front_is_read_as_octal(tmp_path: Path) -> None:
    """YAML 1.1 reads 0700 as octal, which is 448. The example file says to write plain decimal."""
    path = write_config(tmp_path, f"host:\n  address: {HOST_ADDRESS}\nports:\n  family: 0700\n")
    assert load_config(path).ports.family == 448
    assert "plain decimal" in EXAMPLE_FILE.read_text(encoding="utf-8")


def test_same_setting_name_in_two_groups_is_not_a_repeat(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        f"host:\n  address: {HOST_ADDRESS}\n"
        "email_alert:\n  enabled: true\n  address: parent@example.org\n",
    )
    assert load_config(path).email_alert.address == "parent@example.org"


def test_yaml_that_would_run_code_is_refused(tmp_path: Path) -> None:
    """The file is read with PyYAML's safe loader: tags that build Python objects are errors."""
    path = write_config(tmp_path, "host: !!python/object/apply:os.getcwd []\n")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert [problem.field for problem in caught.value.problems] == [WHOLE_FILE]


def test_time_without_quotes_is_refused_with_advice(tmp_path: Path) -> None:
    """YAML reads 13:15 without quotes as the number 795; the message must say what to do."""
    path = write_config(tmp_path, f"host:\n  address: {HOST_ADDRESS}\nbackup:\n  daily_at: 13:15\n")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert caught.value.problems == (
        ConfigProblem("backup.daily_at", 'must be a time in quotes, such as "03:15", not a number'),
    )


@pytest.mark.parametrize(
    ("line", "field"),
    [
        ("ports:\n  family: true\n", "ports.family"),
        ('ports:\n  family: "443"\n', "ports.family"),
        ("time_limits:\n  answer_seconds: yes\n", "time_limits.answer_seconds"),
        ("generation:\n  temperature: warm\n", "generation.temperature"),
        ("generation:\n  seed: 1.5\n", "generation.seed"),
        ('email_alert:\n  enabled: "false"\n', "email_alert.enabled"),
        ("model_server:\n  model_location: 1\n", "model_server.model_location"),
    ],
)
def test_wrong_kind_of_value_in_a_file_is_refused(tmp_path: Path, line: str, field: str) -> None:
    path = write_config(tmp_path, f"host:\n  address: {HOST_ADDRESS}\n{line}")
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert [problem.field for problem in caught.value.problems] == [field]
    assert str(caught.value).startswith(f"{path} cannot be used (1 problem):\n  {field}: ")


# --- The example file in the repository root -------------------------------------------------


def test_example_file_loads() -> None:
    assert isinstance(load_config(EXAMPLE_FILE), Config)


def test_example_file_shows_every_setting_and_nothing_else() -> None:
    example = yaml.safe_load(EXAMPLE_FILE.read_text(encoding="utf-8"))
    config = load_config(EXAMPLE_FILE)
    assert list(example) == [group.name for group in dataclasses.fields(Config)]
    for group in dataclasses.fields(Config):
        settings_in_schema = [
            setting.name for setting in dataclasses.fields(getattr(config, group.name))
        ]
        assert list(example[group.name]) == settings_in_schema, group.name


def test_example_file_shows_the_defaults() -> None:
    """The example says each line shows the value used when the line is left out."""
    example_address = load_config(EXAMPLE_FILE).host.address
    assert load_config(EXAMPLE_FILE) == Config(host=HostConfig(address=example_address))
