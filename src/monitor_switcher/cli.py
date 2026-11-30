from __future__ import annotations

import argparse
import sys
from typing import Callable, Sequence

from . import __version__
from .config import ConfigError, MonitorConfig, format_input, load_config, parse_input
from .switcher import Display, SwitchError, ToggleResult, detect_displays, match_displays, set_display, toggle_display

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CONFIG = 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="monitor-switcher",
        description="Toggle monitor inputs over DDC/CI.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-c", "--config", help="path to config.toml")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="show detected monitors, their model names and current inputs")

    p_toggle = sub.add_parser("toggle", help="switch monitors to their other configured input")
    p_toggle.add_argument(
        "-m",
        "--monitor",
        action="append",
        metavar="NAME",
        help="only toggle this configured monitor (repeatable); default: all",
    )

    p_set = sub.add_parser("set", help="switch a configured monitor to a specific input")
    p_set.add_argument("monitor", metavar="NAME", help="configured monitor name, e.g. main")
    p_set.add_argument("input", help="input name (DP1, HDMI1, VGA, ...) or integer code (e.g. 0x1b)")
    return parser


def _print_result(r: ToggleResult) -> None:
    if not r.found:
        print(f"{r.name}: not connected, skipped")
    elif r.error:
        print(f"{r.name}: ERROR {r.error}", file=sys.stderr)
    elif r.previous is not None:
        print(f"{r.name}: {format_input(r.previous)} -> {format_input(r.new)}")
    else:
        print(f"{r.name}: -> {format_input(r.new)}")


def _cmd_list(config_path: str | None, detect: Callable[[], Sequence[Display]]) -> int:
    try:
        configs = load_config(config_path)
    except ConfigError:
        configs = {}
    displays = list(detect())
    if not displays:
        print("No DDC/CI capable monitors detected.")
        return EXIT_FAILURE

    matched = match_displays(configs.values(), displays)
    names = {id(d): name for name, d in matched.items() if d is not None}
    for d in displays:
        try:
            current = format_input(d.read_input())
        except Exception as e:
            current = f"unreadable ({e})"
        label = f"  [config: {names[id(d)]}]" if id(d) in names else ""
        ident = d.identity
        print(f"#{d.index}: input={current}{label}")
        # Printed as TOML literal strings so they can be pasted into config.toml.
        print(f"    name   = '{ident.name}'")
        print(f"    serial = '{ident.serial}'")
        print(f"    device = '{ident.device}'")
        print(f"    model  = '{d.model}'")
        if d.error:
            print(f"    warning: {d.error}")
    return EXIT_OK


def _select(configs: dict[str, MonitorConfig], names: Sequence[str] | None) -> list[MonitorConfig]:
    if not names:
        return list(configs.values())
    unknown = [n for n in names if n not in configs]
    if unknown:
        raise ConfigError(f"Unknown monitor name(s): {', '.join(unknown)}. Configured: {', '.join(configs)}")
    return [configs[n] for n in dict.fromkeys(names)]


def _cmd_toggle(configs, names, detect) -> int:
    selected = _select(configs, names)
    # Match against all configured monitors so a selected monitor can't steal another's display.
    matched = match_displays(configs.values(), detect())
    results = [toggle_display(cfg, matched[cfg.name]) for cfg in selected]
    for r in results:
        _print_result(r)
    if any(r.error for r in results):
        return EXIT_FAILURE
    if not any(r.found for r in results):
        print("None of the selected monitors are connected.", file=sys.stderr)
        return EXIT_FAILURE
    if names and not all(r.found for r in results):
        return EXIT_FAILURE
    return EXIT_OK


def _cmd_set(configs, name, input_value, detect) -> int:
    (cfg,) = _select(configs, [name])
    code = parse_input(input_value)
    matched = match_displays(configs.values(), detect())
    r = set_display(cfg, matched[cfg.name], code)
    _print_result(r)
    return EXIT_OK if r.ok else EXIT_FAILURE


def main(argv: Sequence[str] | None = None, detect: Callable[[], Sequence[Display]] = detect_displays) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "list":
            return _cmd_list(args.config, detect)
        configs = load_config(args.config)
        if args.command == "toggle":
            return _cmd_toggle(configs, args.monitor, detect)
        if args.command == "set":
            return _cmd_set(configs, args.monitor, args.input, detect)
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return EXIT_CONFIG
    except SwitchError as e:
        print(f"Error: {e}", file=sys.stderr)
        return EXIT_FAILURE
    return EXIT_FAILURE


if __name__ == "__main__":
    sys.exit(main())
