# monitor-switcher

Toggle monitor inputs over DDC/CI using [monitorcontrol](https://pypi.org/project/monitorcontrol/).
Each run reads every monitor's current input and switches it to the *other* input of its configured
pair. Bind it to a key: press it once to switch, press it again to switch back.

Works with one or several monitors: configured monitors that aren't connected are skipped.
Runs on Windows and Linux.

## Requirements

- Python 3.11+
- Monitors with DDC/CI enabled (usually a setting in the monitor's on-screen menu)
- Linux only: see [Linux setup](#linux-setup)

## Install

Choose **one** of the two options. Both install the package in editable mode (`-e`), so changes to
the source take effect immediately.

### Option A: conda

```sh
conda env create -f environment.yml
conda activate monitor-switcher
```

To update the environment after pulling changes: `conda env update -f environment.yml`.

### Option B: plain Python (venv)

Windows (PowerShell):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
```

Linux:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

### Check the install

With the environment activated:

```sh
monitor-switcher list
```

### Linux setup

DDC/CI needs the `i2c-dev` kernel module and read/write access to `/dev/i2c-*`:

```sh
sudo modprobe i2c-dev && echo i2c-dev | sudo tee /etc/modules-load.d/i2c-dev.conf
sudo groupadd -f i2c && sudo usermod -aG i2c "$USER"   # then log out and back in
```

Some distributions don't give the `i2c` group access to `/dev/i2c-*` by default. If you get
permission errors, add a udev rule:

```sh
echo 'KERNEL=="i2c-[0-9]*", GROUP="i2c", MODE="0660"' | sudo tee /etc/udev/rules.d/45-i2c.rules
sudo udevadm control --reload-rules && sudo udevadm trigger
```

## Configure

The config is a local file, `config.toml`, which is gitignored. Create it from the example:

```sh
cp config.example.toml config.toml              # Linux
Copy-Item config.example.toml config.toml       # Windows (PowerShell)
```

Run `list` to see the identifiers and current input codes of your monitors:

```
$ monitor-switcher list
#1: input=HDMI1 (0x11)  [config: main]
    name   = 'GO27Q24G'
    serial = '26162F008112'
    device = 'DISPLAY\GBT2752\5&1323171&0&UID4356'
    model  = 'GIGABYTE'
```

Then edit `config.toml`. Each `[monitors.<name>]` has `inputs` (exactly two inputs to toggle
between) plus one or more identifiers. Every identifier you give must match:

| Key      | Source                                  | Matching                | Notes                                            |
|----------|-----------------------------------------|-------------------------|--------------------------------------------------|
| `name`   | EDID monitor name                       | exact, case-insensitive | Fast. Usually all you need.                      |
| `serial` | EDID serial number                      | exact, case-insensitive | Use it to tell apart two identical monitors.     |
| `device` | Windows device path / Linux DRM connector | substring             | e.g. `'UID4356'` (Windows) or `'DP-2'` (Linux). For identical monitors without a serial. |
| `model`  | DDC/CI capabilities string              | substring               | Slow (~1-2 s per monitor), often only the brand. |

- If several entries could match the same monitor, the entry with more identifiers is matched first.
- The values printed by `list` are TOML literal strings (single quotes), so you can paste them as they are.
- `name` and `serial` are the same on Windows and Linux, so one config works on both. `device` differs between the two.
- On Linux, `device` is the DRM connector (e.g. `card1-DP-2`). If no connector is found, it's `i2c-N`,
  and I2C bus numbers can change between boots, so prefer `name`/`serial` in that case.

```toml
[monitors.main]
name = 'GO27Q24G'
inputs = ["DP1", "HDMI1"]   # later: [0x1b, "DP1"] for USB-C DP alt mode <-> DP

[monitors.second]
name = 'VG248'
inputs = ["VGA", "HDMI1"]

# Two identical monitors:
# [monitors.left]
# name = 'GO27Q24G'
# serial = '26162F008112'
# inputs = ["DP1", "HDMI1"]
```

### Input names

`DP1`, `DP2`, `HDMI1`, `HDMI2`, `ANALOG1`, `ANALOG2`, `DVI1`, `DVI2`, etc.
Aliases: `DP` = `DP1`, `HDMI` = `HDMI1`, `VGA` = `ANALOG1`, `DVI` = `DVI1`.

USB-C has no standard code. Many monitors use `0x1b` (27). To find yours, switch the monitor to
USB-C manually and run `list`.

### Config location

The config file is searched in this order:

1. `--config PATH`
2. the `MONITOR_SWITCHER_CONFIG` environment variable
3. Windows: `%APPDATA%\monitor-switcher\config.toml`
4. `~/.config/monitor-switcher/config.toml`
5. `config.toml` in the project root

You can put `config.toml` in any of these locations (e.g. `~/.config/monitor-switcher/` to keep it
outside the repository). `config.example.toml` is never loaded.

## Use

```sh
monitor-switcher toggle                 # toggle all connected configured monitors
monitor-switcher toggle --monitor main  # toggle only one (repeatable: -m main -m second)
monitor-switcher set main HDMI1         # force a specific input
monitor-switcher list                   # show detected monitors
```

You can also run it as `python -m monitor_switcher ...`.

If a monitor's current input isn't in its pair, `toggle` switches it to the first input.
If the current input can't be read, that monitor is left unchanged and the exit code is 1.

Exit codes: `0` ok, `1` monitor/DDC error or monitor not connected, `2` config error.

## Keybinds

A keybind doesn't activate the environment, so use the full path to the environment's interpreter.
To find it, run this with the environment activated:

```sh
python -c "import sys; print(sys.executable)"
```

### Windows

Use `pythonw.exe` (next to `python.exe`) so no console window opens:

```
# conda
C:\Users\<you>\.conda\envs\monitor-switcher\pythonw.exe -m monitor_switcher toggle
# venv
C:\path\to\monitor-switcher\.venv\Scripts\pythonw.exe -m monitor_switcher toggle
```

Add `-m main` to toggle only one monitor. For example, use it as the target of a desktop
shortcut with a "Shortcut key", or with AutoHotkey / PowerToys.

### Linux

Bind a custom shortcut (e.g. GNOME Settings → Keyboard → Custom Shortcuts, or KDE Shortcuts) to:

```sh
# conda
~/.conda/envs/monitor-switcher/bin/python -m monitor_switcher toggle
# (or ~/miniforge3/envs/monitor-switcher/bin/python, depending on your conda install)
# venv
/path/to/monitor-switcher/.venv/bin/python -m monitor_switcher toggle
```

## Tests

With the environment activated:

```sh
python -m unittest discover -s tests
```

The tests use simulated monitors, so they don't need real hardware or `monitorcontrol`.
