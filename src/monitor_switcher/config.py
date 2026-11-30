from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

# Standard MCCS input source codes (VCP 0x60), same values as monitorcontrol.InputSource.
INPUT_CODES: dict[str, int] = {
    "OFF": 0x00,
    "ANALOG1": 0x01,
    "ANALOG2": 0x02,
    "DVI1": 0x03,
    "DVI2": 0x04,
    "COMPOSITE1": 0x05,
    "COMPOSITE2": 0x06,
    "SVIDEO1": 0x07,
    "SVIDEO2": 0x08,
    "TUNER1": 0x09,
    "TUNER2": 0x0A,
    "TUNER3": 0x0B,
    "CMPONENT1": 0x0C,
    "CMPONENT2": 0x0D,
    "CMPONENT3": 0x0E,
    "DP1": 0x0F,
    "DP2": 0x10,
    "HDMI1": 0x11,
    "HDMI2": 0x12,
}

ALIASES: dict[str, str] = {
    "VGA": "ANALOG1",
    "VGA1": "ANALOG1",
    "VGA2": "ANALOG2",
    "DVI": "DVI1",
    "DP": "DP1",
    "DISPLAYPORT": "DP1",
    "HDMI": "HDMI1",
}


class ConfigError(Exception):
    pass


MATCH_KEYS = ("name", "serial", "device", "model")


@dataclass(frozen=True)
class MonitorMatch:
    """Criteria to recognise a physical monitor. Every non-empty field must match."""

    name: str = ""  # EDID monitor name, exact (case-insensitive)
    serial: str = ""  # EDID serial number, exact (case-insensitive)
    device: str = ""  # substring of the Windows device instance path
    model: str = ""  # substring of the DDC/CI capabilities model (slow to read)

    @property
    def specificity(self) -> int:
        return sum(bool(getattr(self, k)) for k in MATCH_KEYS)


@dataclass(frozen=True)
class MonitorConfig:
    name: str
    match: MonitorMatch
    inputs: tuple[int, int]


def parse_input(value: object) -> int:
    """Convert an input name or raw VCP code to an integer code."""
    if isinstance(value, bool):
        raise ConfigError(f"Invalid input: {value!r}")
    if isinstance(value, int):
        code = value
    elif isinstance(value, str):
        text = value.strip().upper().replace("-", "").replace("_", "").replace(" ", "")
        text = ALIASES.get(text, text)
        if text in INPUT_CODES:
            return INPUT_CODES[text]
        try:
            code = int(text, 0)
        except ValueError:
            names = ", ".join(sorted([*INPUT_CODES, *ALIASES]))
            raise ConfigError(f"Unknown input {value!r}. Use one of: {names}, or an integer code.") from None
    else:
        raise ConfigError(f"Invalid input: {value!r}")
    if not 0 <= code <= 0xFF:
        raise ConfigError(f"Input code out of range (0-255): {value!r}")
    return code


def input_name(code: int) -> str:
    for name, value in INPUT_CODES.items():
        if value == code:
            return name
    return "UNKNOWN"


def format_input(code: int) -> str:
    return f"{input_name(code)} (0x{code:02X})"


def default_config_paths() -> list[Path]:
    paths = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        paths.append(Path(appdata) / "monitor-switcher" / "config.toml")
    paths.append(Path.home() / ".config" / "monitor-switcher" / "config.toml")
    # Project root when running from a source checkout / editable install.
    paths.append(Path(__file__).resolve().parents[2] / "config.toml")
    return paths


def find_config(explicit: str | os.PathLike | None = None) -> Path:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise ConfigError(f"Config file not found: {path}")
        return path
    env = os.environ.get("MONITOR_SWITCHER_CONFIG")
    if env:
        return find_config(env)
    candidates = default_config_paths()
    for path in candidates:
        if path.is_file():
            return path
    searched = "\n  ".join(str(p) for p in candidates)
    raise ConfigError(
        f"No config file found. Searched:\n  {searched}\n"
        "Copy config.example.toml to config.toml and edit it (see README)."
    )


def parse_config(data: dict) -> dict[str, MonitorConfig]:
    monitors = data.get("monitors")
    if not isinstance(monitors, dict) or not monitors:
        raise ConfigError("Config must define at least one [monitors.<name>] table.")

    result: dict[str, MonitorConfig] = {}
    for name, entry in monitors.items():
        if not isinstance(entry, dict):
            raise ConfigError(f"[monitors.{name}] must be a table.")
        criteria = {}
        for key in MATCH_KEYS:
            if key not in entry:
                continue
            value = entry[key]
            if isinstance(value, int) and not isinstance(value, bool) and key == "serial":
                value = str(value)
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(f"[monitors.{name}] '{key}' must be a non-empty string.")
            criteria[key] = value.strip()
        if not criteria:
            raise ConfigError(
                f"[monitors.{name}] needs at least one of: {', '.join(MATCH_KEYS)} "
                "(run `monitor-switcher list` to see the values)."
            )
        inputs = entry.get("inputs")
        if not isinstance(inputs, list) or len(inputs) != 2:
            raise ConfigError(f"[monitors.{name}] 'inputs' must be a list of exactly two inputs.")
        codes = (parse_input(inputs[0]), parse_input(inputs[1]))
        if codes[0] == codes[1]:
            raise ConfigError(f"[monitors.{name}] the two inputs must be different.")
        result[name] = MonitorConfig(name=name, match=MonitorMatch(**criteria), inputs=codes)
    return result


def load_config(path: str | os.PathLike | None = None) -> dict[str, MonitorConfig]:
    config_path = find_config(path)
    try:
        with open(config_path, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Invalid TOML in {config_path}: {e}") from None
    return parse_config(data)
