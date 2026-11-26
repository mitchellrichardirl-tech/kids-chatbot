"""Installation settings: the schema of config.yaml, its defaults and its validation.

ARCHITECTURE.md 4.4 ("Settings"): installation settings live in one plain configuration
file in the project folder, read at start. This module is the only reader of that file.
It turns the file into a frozen `Config` or refuses it with a `ConfigError` that names every
field that is wrong, so that the parent can mend them all in one go.

Nothing in the file is a secret (7.7). Settings the parent changes in use (the active model,
age bands, "unlock at start", the retention period) live in the database, not here (4.4).

Validation happens in `parse_config` and `load_config`. The dataclasses themselves do not
check their values; code that builds one by hand (a test, for instance) is trusted.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import NamedTuple

import yaml

# --------------------------------------------------------------------------------------
# The settings
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class HostConfig:
    """Where the family finds the host PC on the home network (ARCHITECTURE.md 3.2)."""

    address: str
    """The host PC's fixed IPv4 address on the home network. Required: it has no default.

    It must lie in one of the ranges home networks use: 10.x.x.x, 172.16.x.x to 172.31.x.x,
    or 192.168.x.x.
    """
    local_name: str | None = None
    """A local name ending in ".home.arpa", if the router serves one; otherwise None."""


@dataclass(frozen=True)
class PortsConfig:
    """The three ports the front door publishes on the host PC (ARCHITECTURE.md 4.3, C1)."""

    family: int = 443
    """Family entrance (HTTPS), open to the home network."""
    setup: int = 80
    """Certificate set-up page (plain HTTP), open to the home network."""
    parent: int = 8443
    """Parent entrance, published on 127.0.0.1 only."""


@dataclass(frozen=True)
class AppConfig:
    """The two internal ports the app itself listens on (ARCHITECTURE.md 4.3, C2).

    Which of the two a request arrived on is the sole basis for treating it as a family or a
    parent request.
    """

    family_port: int = 8000
    parent_port: int = 8001


@dataclass(frozen=True)
class ModelServerConfig:
    """How the app reaches the model server, and where model files are kept (4.3 C3, 3.1)."""

    address: str = "http://ollama:11434"
    """Plain-HTTP address of the model server, with nothing after the port."""
    model_location: str = "volume"
    """The word "volume" (a Docker volume on the internal drive) or an absolute folder path."""


@dataclass(frozen=True)
class GenerationConfig:
    """Generation settings, the same for tests and for the children (9.1 item 3, decision 74)."""

    temperature: float = 0.3
    top_p: float | None = None
    """None leaves the model server's own default in place."""
    seed: int | None = None
    """From 0 to 4294967295. None leaves the model server's own default in place."""


@dataclass(frozen=True)
class TimeLimitsConfig:
    """Time limits enforced by the model gateway (ARCHITECTURE.md 4.4, 4.8).

    Whole seconds, from 1 to 3600. Both defaults are placeholders until the host PC has
    been measured (9.5).
    """

    answer_seconds: int = 60
    safety_check_seconds: int = 10


@dataclass(frozen=True)
class BackupConfig:
    """The backup schedule (ARCHITECTURE.md 4.4, "Backup")."""

    daily_at: str = "03:15"
    """Time of the daily snapshot, "HH:MM" on the 24-hour clock, in the household's time zone."""


@dataclass(frozen=True)
class EmailAlertConfig:
    """The e-mail alert's switch and address (6.8, decision 46). Read by the notifier too."""

    enabled: bool = False
    address: str | None = None
    """The parent's e-mail address. Required when enabled is true."""


@dataclass(frozen=True)
class Config:
    """Every installation setting (ARCHITECTURE.md 4.4). One field per group in the file."""

    host: HostConfig
    ports: PortsConfig = field(default_factory=PortsConfig)
    app: AppConfig = field(default_factory=AppConfig)
    model_server: ModelServerConfig = field(default_factory=ModelServerConfig)
    generation: GenerationConfig = field(default_factory=GenerationConfig)
    time_limits: TimeLimitsConfig = field(default_factory=TimeLimitsConfig)
    backup: BackupConfig = field(default_factory=BackupConfig)
    email_alert: EmailAlertConfig = field(default_factory=EmailAlertConfig)


# --------------------------------------------------------------------------------------
# Refusing a configuration
# --------------------------------------------------------------------------------------

WHOLE_FILE = ""
"""The field path used for a problem with the file as a whole rather than one setting."""


class ConfigProblem(NamedTuple):
    """One thing wrong with the configuration: which field, and what is wrong with it."""

    field: str
    """Dotted path such as "generation.temperature"; WHOLE_FILE for the file itself."""
    message: str


class ConfigError(Exception):
    """The configuration was refused. Carries every problem found, not only the first."""

    def __init__(
        self, problems: Sequence[tuple[str, str]], source: str | Path | None = None
    ) -> None:
        self.problems: tuple[ConfigProblem, ...] = tuple(
            ConfigProblem(path, message) for path, message in problems
        )
        self.source: str | None = None if source is None else str(source)
        super().__init__(str(self))

    def __str__(self) -> str:
        """A heading, then one problem per line, worded for a parent reading a terminal."""
        name = self.source or "The configuration"
        count = len(self.problems)
        heading = f"{name} cannot be used ({count} problem{'' if count == 1 else 's'}):"
        lines = [
            f"  {problem.field}: {problem.message}" if problem.field else f"  {problem.message}"
            for problem in self.problems
        ]
        return "\n".join([heading, *lines])


# --------------------------------------------------------------------------------------
# Reading the file
# --------------------------------------------------------------------------------------


def load_config(path: str | Path) -> Config:
    """Read and check the configuration file at `path` (ARCHITECTURE.md 4.4).

    Raises ConfigError when the file is missing, cannot be read, is not YAML, or holds any
    setting that is wrong.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        message = "the file was not found; copy config.example.yaml to config.yaml and edit it"
        raise ConfigError([(WHOLE_FILE, message)], path) from None
    except UnicodeDecodeError:
        message = "the file is not plain text (it must be saved as UTF-8)"
        raise ConfigError([(WHOLE_FILE, message)], path) from None
    except OSError as error:
        message = f"the file could not be opened ({error.strerror})"
        raise ConfigError([(WHOLE_FILE, message)], path) from None

    try:
        raw = _load_yaml(text)
    except yaml.YAMLError as error:
        raise ConfigError([(WHOLE_FILE, _yaml_error_message(error))], path) from None
    except ValueError:
        # PyYAML lets these through as they are: a number of thousands of digits, or a date
        # that does not exist. What was written is not repeated in the message (7.7).
        message = (
            "the file is not valid YAML: it holds a value that cannot be read, such as a "
            "number that is far too long or a date that does not exist"
        )
        raise ConfigError([(WHOLE_FILE, message)], path) from None
    except RecursionError:
        message = "the file is not valid YAML: its brackets or groups are nested too deeply"
        raise ConfigError([(WHOLE_FILE, message)], path) from None
    return _parse(raw, source=path)


def parse_config(raw: Mapping[str, object]) -> Config:
    """Check settings that have already been read into a mapping, and apply the defaults.

    Raises ConfigError listing every problem found.
    """
    return _parse(raw, source=None)


class _StrictYamlLoader(yaml.SafeLoader):
    """PyYAML's safe loader, except that a setting written twice in one group is an error.

    PyYAML on its own silently keeps the last of the two, which hides a forgotten line.
    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        seen: set[str] = set()
        for key_node, _value_node in node.value:
            if isinstance(key_node, yaml.ScalarNode):
                if key_node.value in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, f'"{key_node.value}" is written twice', key_node.start_mark
                    )
                seen.add(key_node.value)
        return super().construct_mapping(node, deep)


def _load_yaml(text: str) -> object:
    """Parse YAML text with the strict safe loader. Raises yaml.YAMLError."""
    loader = _StrictYamlLoader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _yaml_error_message(error: yaml.YAMLError) -> str:
    """Say where the YAML went wrong, when PyYAML knows the place."""
    mark = getattr(error, "problem_mark", None)
    what = getattr(error, "problem", None) or "it could not be understood"
    if mark is None:
        return f"the file is not valid YAML: {what}"
    return f"the file is not valid YAML at line {mark.line + 1}, column {mark.column + 1}: {what}"


# --------------------------------------------------------------------------------------
# Checking the settings
# --------------------------------------------------------------------------------------

_GROUPS = (
    "host",
    "ports",
    "app",
    "model_server",
    "generation",
    "time_limits",
    "backup",
    "email_alert",
)

_SECRET_WORDS = ("password", "secret", "token", "key")
_CONFIDENTIAL_MESSAGE = (
    "looks like a secret; secrets do not belong in this file — remove it (ARCHITECTURE.md 7.7)"
)
_UNKNOWN_MESSAGE = "is not a setting (check the spelling against config.example.yaml)"

_HIGHEST_PORT = 65535
_LONGEST_TIME_LIMIT_SECONDS = 3600
_HIGHEST_SEED = 2**32 - 1
# The three ranges set aside for private networks; a home network uses one of them.
_HOME_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
_LOCAL_NAME = re.compile(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+home\.arpa")
_MODEL_SERVER_ADDRESS = re.compile(
    r"http://[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:(?P<port>[0-9]{1,5}))?"
)
_TIME_OF_DAY = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
_EMAIL_ADDRESS = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")


def _parse(raw: object, source: Path | None) -> Config:
    """Check everything, collect every problem, and build the Config only if there are none."""
    if raw is None:
        raise ConfigError([(WHOLE_FILE, "the file is empty")], source)
    if not isinstance(raw, Mapping):
        message = (
            'the file must be groups of settings, such as "host:" with indented lines '
            "beneath it (see config.example.yaml)"
        )
        raise ConfigError([(WHOLE_FILE, message)], source)

    problems: list[ConfigProblem] = []
    _note_secret_names(raw, "", problems, seen=set())
    for name in raw:
        if name not in _GROUPS and not _looks_secret(name):
            problems.append(ConfigProblem(str(name), _UNKNOWN_MESSAGE))

    config = Config(
        host=_read_host(_Group("host", raw, problems)),
        ports=_read_ports(_Group("ports", raw, problems)),
        app=_read_app(_Group("app", raw, problems)),
        model_server=_read_model_server(_Group("model_server", raw, problems)),
        generation=_read_generation(_Group("generation", raw, problems)),
        time_limits=_read_time_limits(_Group("time_limits", raw, problems)),
        backup=_read_backup(_Group("backup", raw, problems)),
        email_alert=_read_email_alert(_Group("email_alert", raw, problems)),
    )
    if problems:
        raise ConfigError(problems, source)
    return config


def _looks_secret(name: object) -> bool:
    """True for a setting name that suggests a secret, such as "smtp_password" (7.7)."""
    lowered = str(name).lower()
    return any(word in lowered for word in _SECRET_WORDS)


def _note_secret_names(
    value: object, path: str, problems: list[ConfigProblem], seen: set[int]
) -> None:
    """Note every setting name, at any depth, that looks like a secret (ARCHITECTURE.md 7.7).

    The value is never repeated in the message (see _kind_of). `seen` guards against a YAML
    file whose groups refer to themselves.
    """
    if not isinstance(value, Mapping | list) or id(value) in seen:
        return
    seen.add(id(value))
    if isinstance(value, list):
        for item in value:
            _note_secret_names(item, path, problems, seen)
        return
    for name, inner in value.items():
        inner_path = f"{path}.{name}" if path else str(name)
        if _looks_secret(name):
            problems.append(ConfigProblem(inner_path, _CONFIDENTIAL_MESSAGE))
        _note_secret_names(inner, inner_path, problems, seen)


def _kind_of(value: object) -> str:
    """Name the kind of thing that was written where something else was expected.

    Only the kind is named, never the value itself: the message may end up in a log, and a
    secret typed on the wrong line must not follow it there (ARCHITECTURE.md 7.7).
    """
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, str):
        return "text"
    if isinstance(value, int | float):
        return "a number"
    if isinstance(value, Mapping):
        return "a group of settings"
    if isinstance(value, list):
        return "a list"
    return f"a {type(value).__name__}"


class _Group:
    """One group of settings while it is being read, for example everything under "ports:".

    Each reader returns the setting when it is present and of the right type. Otherwise it
    returns the default (or None where there is none) and, unless the setting was simply left
    out, notes a problem. Nothing stops at the first problem, so the parent sees them all.
    """

    def __init__(
        self, name: str, whole_file: Mapping[object, object], problems: list[ConfigProblem]
    ) -> None:
        self._name = name
        self._problems = problems
        self._read: set[str] = set()
        self._settings: Mapping[object, object] = {}
        self.malformed = False
        """True when the group is not a group at all; its settings are then not looked at."""
        self.has_problems = False
        """True once any problem has been noted for this group or one of its settings."""

        raw = whole_file.get(name)
        if isinstance(raw, Mapping):
            self._settings = raw
        elif raw is not None:  # a group left empty is the same as a group left out
            self.malformed = True
            self._note(name, f"must be a group of settings, not {_kind_of(raw)}")

    def _note(self, path: str, message: str) -> None:
        self._problems.append(ConfigProblem(path, message))
        self.has_problems = True

    def problem(self, setting: str, message: str) -> None:
        """Note a problem with one setting of this group."""
        self._note(f"{self._name}.{setting}", message)

    def _value(self, setting: str, *, may_be_empty: bool) -> object:
        """What was written for a setting; None when it was left out or left empty.

        An empty value ("temperature:" with nothing after it) is a problem unless the setting
        is one that may be left unset.
        """
        self._read.add(setting)
        if setting not in self._settings:
            return None
        value = self._settings[setting]
        if value is None and not may_be_empty:
            self.problem(setting, "has no value; give one, or remove the line for the default")
        return value

    def integer(self, setting: str, *, default: int, low: int, high: int) -> int:
        """A whole number within a range; the default when the setting is left out."""
        value = self._integer(setting, low, high, may_be_empty=False)
        return default if value is None else value

    def optional_integer(self, setting: str, *, low: int, high: int) -> int | None:
        """A whole number within a range, or None when the setting is left out or left empty."""
        return self._integer(setting, low, high, may_be_empty=True)

    def _integer(self, setting: str, low: int, high: int, *, may_be_empty: bool) -> int | None:
        value = self._value(setting, may_be_empty=may_be_empty)
        if value is None:
            return None
        expected = f"must be a whole number from {low} to {high}"
        # The text "443" is not a number. Nor is true: YAML keeps the two apart, although
        # Python counts bool as a kind of int, which is why bool is turned away by name.
        if isinstance(value, bool) or not isinstance(value, int):
            self.problem(setting, f"{expected}, not {_kind_of(value)}")
            return None
        if not low <= value <= high:
            self.problem(setting, expected)
            return None
        return value

    def number(self, setting: str, *, default: float, low: float, high: float) -> float:
        """A number within a range; the default when the setting is left out."""
        value = self._number(setting, low, high, may_be_empty=False)
        return default if value is None else value

    def optional_number(self, setting: str, *, low: float, high: float) -> float | None:
        """A number within a range, or None when the setting is left out or left empty."""
        return self._number(setting, low, high, may_be_empty=True)

    def _number(self, setting: str, low: float, high: float, *, may_be_empty: bool) -> float | None:
        value = self._value(setting, may_be_empty=may_be_empty)
        if value is None:
            return None
        expected = f"must be a number from {low} to {high}"
        if isinstance(value, bool) or not isinstance(value, int | float):
            self.problem(setting, f"{expected}, not {_kind_of(value)}")
            return None
        if not low <= value <= high:  # written this way round so that "not a number" fails
            self.problem(setting, expected)
            return None
        return float(value)  # a whole number such as 1 is accepted for 1.0

    def boolean(self, setting: str, *, default: bool) -> bool:
        """True or false, as YAML reads them; the default when the setting is left out.

        Accepted: the words true and false without quotes, and the other words YAML 1.1
        reads as the same two values (yes, no, on, off). Not accepted: a number such as
        1 or 0, or any of those words in quotes, which is text.
        """
        value = self._value(setting, may_be_empty=False)
        if value is None:
            return default
        if not isinstance(value, bool):
            self.problem(setting, f"must be true or false, not {_kind_of(value)}")
            return default
        return value

    def text(self, setting: str, *, default: str, expected: str) -> str:
        """Text; the default when the setting is left out.

        "expected" finishes the sentence "must be ..." for when something else is found.
        """
        value = self._text(setting, expected, may_be_empty=False)
        return default if value is None else value

    def optional_text(self, setting: str, *, expected: str) -> str | None:
        """Text, or None when the setting is left out or left empty."""
        return self._text(setting, expected, may_be_empty=True)

    def _text(self, setting: str, expected: str, *, may_be_empty: bool) -> str | None:
        value = self._value(setting, may_be_empty=may_be_empty)
        if value is None:
            return None
        if not isinstance(value, str):
            self.problem(setting, f"must be {expected}, not {_kind_of(value)}")
            return None
        return value

    def was_given(self, setting: str) -> bool:
        """True when the setting is present with a value of any kind."""
        return self._settings.get(setting) is not None

    def finish(self) -> None:
        """Note every setting in the group that no reader asked for: usually a typing slip."""
        for setting in self._settings:
            if setting not in self._read and not _looks_secret(setting):
                self.problem(str(setting), _UNKNOWN_MESSAGE)

    def no_two_alike(self, ports: dict[str, int]) -> None:
        """Note each port setting that repeats the number of one listed before it.

        Skipped when a problem has already been noted for the group, because a port that was
        refused has been replaced by its default and would be compared in error.
        """
        if self.has_problems:
            return
        first_use: dict[int, str] = {}
        for setting, port in ports.items():
            if port in first_use:
                other = f"{self._name}.{first_use[port]}"
                self.problem(setting, f"must differ from {other}; both are {port}")
            else:
                first_use[port] = setting


def _read_host(group: _Group) -> HostConfig:
    """host: the address families bookmark, and the optional local name (3.2)."""
    address = group.optional_text("address", expected="an address such as 192.168.1.50")
    if address is not None and not _is_home_network_address(address):
        group.problem(
            "address",
            "must be the host PC's address on the home network, such as 192.168.1.50: four "
            "numbers beginning 10., 172.16. to 172.31., or 192.168.",
        )
    if not group.was_given("address") and not group.malformed:
        group.problem(
            "address",
            "is needed: the host PC's address on the home network, such as 192.168.1.50",
        )

    local_name = group.optional_text("local_name", expected="a name such as chat.home.arpa")
    if local_name is not None and _LOCAL_NAME.fullmatch(local_name) is None:
        group.problem(
            "local_name",
            "must be a name ending in .home.arpa, in small letters, digits and hyphens, "
            "such as chat.home.arpa",
        )
    group.finish()
    # An address that is missing has been noted above, so the empty text is never handed out.
    return HostConfig(address=address or "", local_name=local_name)


def _is_home_network_address(text: str) -> bool:
    """True for an IPv4 address in one of the three ranges set aside for private networks.

    Everything else is refused: the PC's address for talking to itself (127.0.0.1), 0.0.0.0,
    multicast addresses and every public address. None of them is where the family's devices
    would find the host PC.
    """
    try:
        address = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    return any(address in network for network in _HOME_NETWORKS)


def _read_ports(group: _Group) -> PortsConfig:
    """ports: the three the front door publishes; no two may be the same (4.3, C1)."""
    defaults = PortsConfig()
    ports = {
        "family": group.integer("family", default=defaults.family, low=1, high=_HIGHEST_PORT),
        "setup": group.integer("setup", default=defaults.setup, low=1, high=_HIGHEST_PORT),
        "parent": group.integer("parent", default=defaults.parent, low=1, high=_HIGHEST_PORT),
    }
    group.no_two_alike(ports)
    group.finish()
    return PortsConfig(**ports)


def _read_app(group: _Group) -> AppConfig:
    """app: the two internal ports; they must differ, being how the sides are told apart."""
    defaults = AppConfig()
    ports = {
        "family_port": group.integer(
            "family_port", default=defaults.family_port, low=1, high=_HIGHEST_PORT
        ),
        "parent_port": group.integer(
            "parent_port", default=defaults.parent_port, low=1, high=_HIGHEST_PORT
        ),
    }
    group.no_two_alike(ports)
    group.finish()
    return AppConfig(**ports)


def _read_model_server(group: _Group) -> ModelServerConfig:
    """model_server: its address (4.3, C3) and where the model files are kept (3.1)."""
    defaults = ModelServerConfig()
    address = group.text(
        "address", default=defaults.address, expected="an address such as http://ollama:11434"
    )
    problem = _model_server_address_problem(address)
    if problem is not None:
        group.problem("address", problem)

    location = group.text(
        "model_location", default=defaults.model_location, expected='"volume" or a folder path'
    )
    if location != "volume" and not PurePosixPath(location).is_absolute():
        group.problem(
            "model_location",
            'must be "volume" or a full folder path as seen inside WSL, such as '
            "/mnt/e/kids-chatbot/models",
        )
    group.finish()
    return ModelServerConfig(address=address, model_location=location)


def _model_server_address_problem(address: str) -> str | None:
    """What is wrong with the model server's address; None if nothing."""
    if "@" in address:
        # A user name and password in the address would be a secret (7.7).
        return (
            "must not contain a user name or password; secrets do not belong in this file "
            "(ARCHITECTURE.md 7.7)"
        )
    match = _MODEL_SERVER_ADDRESS.fullmatch(address)
    if match is None or not _is_port_or_absent(match.group("port")):
        return (
            "must be an address such as http://ollama:11434, beginning http:// and with "
            "nothing after the port"
        )
    return None


def _is_port_or_absent(digits: str | None) -> bool:
    return digits is None or 1 <= int(digits) <= _HIGHEST_PORT


def _read_generation(group: _Group) -> GenerationConfig:
    """generation: temperature and related values (9.1 item 3, decision 74)."""
    defaults = GenerationConfig()
    generation = GenerationConfig(
        temperature=group.number("temperature", default=defaults.temperature, low=0.0, high=2.0),
        top_p=group.optional_number("top_p", low=0.0, high=1.0),
        seed=group.optional_integer("seed", low=0, high=_HIGHEST_SEED),
    )
    group.finish()
    return generation


def _read_time_limits(group: _Group) -> TimeLimitsConfig:
    """time_limits: how long the gateway waits for an answer and for a safety check (4.4)."""
    defaults = TimeLimitsConfig()
    limits = TimeLimitsConfig(
        answer_seconds=group.integer(
            "answer_seconds",
            default=defaults.answer_seconds,
            low=1,
            high=_LONGEST_TIME_LIMIT_SECONDS,
        ),
        safety_check_seconds=group.integer(
            "safety_check_seconds",
            default=defaults.safety_check_seconds,
            low=1,
            high=_LONGEST_TIME_LIMIT_SECONDS,
        ),
    )
    group.finish()
    return limits


def _read_backup(group: _Group) -> BackupConfig:
    """backup: the time of the daily snapshot (4.4)."""
    defaults = BackupConfig()
    # Without quotes YAML reads a time such as 13:15 as a number, so say so in the message.
    daily_at = group.text(
        "daily_at", default=defaults.daily_at, expected='a time in quotes, such as "03:15"'
    )
    if _TIME_OF_DAY.fullmatch(daily_at) is None:
        group.problem(
            "daily_at",
            'must be a time on the 24-hour clock in quotes, such as "03:15"',
        )
    group.finish()
    return BackupConfig(daily_at=daily_at)


def _read_email_alert(group: _Group) -> EmailAlertConfig:
    """email_alert: the on/off switch and the parent's address (6.8, decision 46)."""
    enabled = group.boolean("enabled", default=EmailAlertConfig().enabled)
    address = group.optional_text("address", expected="an e-mail address")
    if address is not None and _EMAIL_ADDRESS.fullmatch(address) is None:
        group.problem("address", "must be an e-mail address, such as parent@example.org")
    if enabled and not group.was_given("address"):
        group.problem("address", "is needed when enabled is true: the parent's e-mail address")
    group.finish()
    return EmailAlertConfig(enabled=enabled, address=address)
