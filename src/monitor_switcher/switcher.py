from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol

from .config import MonitorConfig, MonitorMatch
from .identity import MonitorIdentity, get_monitors_with_identity

INPUT_SELECT_VCP = 0x60


class SwitchError(Exception):
    pass


class Display(Protocol):
    index: int
    identity: MonitorIdentity
    error: str | None

    @property
    def model(self) -> str: ...

    def read_input(self) -> int: ...

    def set_input(self, code: int) -> None: ...


def _retry(func, attempts: int = 3, delay: float = 0.2):
    last: Exception | None = None
    for i in range(attempts):
        try:
            return func()
        except Exception as e:  # DDC/CI is flaky; any failure is worth a retry
            last = e
            if i < attempts - 1:
                time.sleep(delay)
    assert last is not None
    raise last


class DDCDisplay:
    """Thin wrapper around a monitorcontrol.Monitor plus its EDID identity."""

    def __init__(self, index: int, monitor: Any, identity: MonitorIdentity | None = None):
        self.index = index
        self._monitor = monitor
        self.identity = identity or MonitorIdentity()
        self.error: str | None = None
        self._model: str | None = None

    @property
    def model(self) -> str:
        # Reading the capabilities string over DDC/CI is slow, so only do it on demand.
        if self._model is None:
            self._model = ""
            try:
                caps = _retry(self._read_capabilities)
                self._model = str(caps.get("model") or "").strip()
                if not self._model:
                    self.error = "monitor did not report a model name"
            except Exception as e:
                self.error = f"could not read capabilities: {e}"
        return self._model

    def _read_capabilities(self) -> dict:
        with self._monitor:
            return self._monitor.get_vcp_capabilities()

    def _read_input_once(self) -> int:
        with self._monitor:
            try:
                return int(self._monitor.get_input_source()) & 0xFF
            except ValueError:
                # Older monitorcontrol versions raise for codes outside InputSource
                # (e.g. USB-C); read the raw VCP value instead.
                current, _maximum = self._monitor.vcp.get_vcp_feature(INPUT_SELECT_VCP)
                return int(current) & 0xFF

    def read_input(self) -> int:
        return _retry(self._read_input_once)

    def set_input(self, code: int) -> None:
        def do_set():
            with self._monitor:
                self._monitor.set_input_source(code)

        _retry(do_set)


def detect_displays() -> list[DDCDisplay]:
    try:
        import monitorcontrol
    except ImportError as e:
        raise SwitchError("The 'monitorcontrol' package is not installed (pip install monitorcontrol).") from e
    pairs = get_monitors_with_identity()
    if pairs is None:
        pairs = [(m, MonitorIdentity()) for m in monitorcontrol.get_monitors()]
    return [DDCDisplay(i, m, ident) for i, (m, ident) in enumerate(pairs)]


def display_matches(match: MonitorMatch, display: Display) -> bool:
    ident = display.identity
    if match.name and match.name.casefold() != ident.name.casefold():
        return False
    if match.serial and match.serial.casefold() != ident.serial.casefold():
        return False
    if match.device and match.device.casefold() not in ident.device.casefold():
        return False
    # Checked last because reading the model over DDC/CI is slow.
    if match.model and match.model.casefold() not in display.model.casefold():
        return False
    return True


def match_displays(
    configs: Iterable[MonitorConfig], displays: Iterable[Display]
) -> dict[str, Display | None]:
    """Assign each configured monitor to the first unclaimed display meeting all of its criteria.

    More specific configs are matched first so a generic entry can't claim a monitor
    that a more specific entry (e.g. one with a serial) was meant for.
    """
    available = list(displays)
    configs = list(configs)
    result: dict[str, Display | None] = {cfg.name: None for cfg in configs}
    for cfg in sorted(configs, key=lambda c: -c.match.specificity):
        found = next((d for d in available if display_matches(cfg.match, d)), None)
        if found is not None:
            available.remove(found)
        result[cfg.name] = found
    return result


def next_input(cfg: MonitorConfig, current: int) -> int:
    first, second = cfg.inputs
    if current == first:
        return second
    return first


@dataclass
class ToggleResult:
    name: str
    found: bool
    previous: int | None = None
    new: int | None = None
    error: str | None = field(default=None)

    @property
    def ok(self) -> bool:
        return self.found and self.error is None


def toggle_display(cfg: MonitorConfig, display: Display | None) -> ToggleResult:
    if display is None:
        return ToggleResult(cfg.name, found=False)
    try:
        current = display.read_input()
    except Exception as e:
        return ToggleResult(cfg.name, found=True, error=f"could not read current input: {e}")
    target = next_input(cfg, current)
    try:
        display.set_input(target)
    except Exception as e:
        return ToggleResult(cfg.name, found=True, previous=current, error=f"could not set input: {e}")
    return ToggleResult(cfg.name, found=True, previous=current, new=target)


def set_display(cfg: MonitorConfig, display: Display | None, code: int) -> ToggleResult:
    if display is None:
        return ToggleResult(cfg.name, found=False)
    try:
        display.set_input(code)
    except Exception as e:
        return ToggleResult(cfg.name, found=True, error=f"could not set input: {e}")
    return ToggleResult(cfg.name, found=True, new=code)
