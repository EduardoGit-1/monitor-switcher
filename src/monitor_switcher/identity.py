"""Identify physical monitors via their EDID without slow DDC/CI capability reads.

Windows: EDID from the registry, matched via the HMONITOR's device interface path.
Linux:   EDID from /sys/class/drm (connector owning the monitor's I2C bus),
         falling back to reading it over the I2C bus itself (address 0x50).
"""

from __future__ import annotations

import ctypes
import functools
import os
import sys
from dataclasses import dataclass
from pathlib import Path

EDD_GET_DEVICE_INTERFACE_NAME = 0x1
DISPLAY_DEVICE_ACTIVE = 0x1
_PLACEHOLDER_SERIALS = {0, 0x01010101, 0xFFFFFFFF}
I2C_SLAVE = 0x0703
EDID_I2C_ADDR = 0x50
DRM_ROOT = Path("/sys/class/drm")


@dataclass(frozen=True)
class MonitorIdentity:
    name: str = ""  # EDID monitor name, e.g. "GO27Q24G"
    serial: str = ""  # EDID serial, e.g. "26162F008112"
    pnp_id: str = ""  # manufacturer + product code, e.g. "GBT2752"
    # Connection identifier. Windows: "DISPLAY\GBT2752\5&1323171&0&UID4356";
    # Linux: DRM connector "card1-DP-2" (or "i2c-5" if no connector was found).
    device: str = ""


def _descriptor_text(block: bytes) -> str:
    text = block[5:18].split(b"\n")[0]
    return text.replace(b"\x00", b"").decode("ascii", "replace").strip()


def parse_edid(edid: bytes) -> tuple[str, str]:
    """Return (monitor name, serial) from a raw EDID blob."""
    if len(edid) < 128 or edid[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return "", ""
    name = serial = ""
    for offset in (54, 72, 90, 108):
        block = edid[offset : offset + 18]
        if block[:3] != b"\x00\x00\x00":
            continue
        if block[3] == 0xFC and not name:
            name = _descriptor_text(block)
        elif block[3] == 0xFF and not serial:
            serial = _descriptor_text(block)
    if not serial:
        number = int.from_bytes(edid[12:16], "little")
        if number not in _PLACEHOLDER_SERIALS:
            serial = str(number)
    return name, serial


def edid_pnp_id(edid: bytes) -> str:
    """Manufacturer + product code, e.g. "GBT2752" (same format Windows uses)."""
    if len(edid) < 12:
        return ""
    raw = int.from_bytes(edid[8:10], "big")
    letters = [(raw >> shift) & 0x1F for shift in (10, 5, 0)]
    if not all(1 <= x <= 26 for x in letters):
        return ""
    product = int.from_bytes(edid[10:12], "little")
    return "".join(chr(ord("A") + x - 1) for x in letters) + f"{product:04X}"


def get_monitors_with_identity():
    """Like monitorcontrol.get_monitors(), but pairs each Monitor with its EDID identity.

    Returns None when identification isn't supported on this platform.
    """
    if sys.platform == "win32":
        return _windows_monitors_with_identity()
    if sys.platform.startswith("linux"):
        return _linux_monitors_with_identity()
    return None


# --------------------------------------------------------------------------- Linux


def find_drm_connector(bus: int, drm_root: Path = DRM_ROOT) -> Path | None:
    """Return the DRM connector directory (e.g. /sys/class/drm/card1-DP-2) driving I2C bus `bus`."""
    target = f"i2c-{bus}"
    try:
        connectors = sorted(drm_root.glob("card*-*"))
    except OSError:
        return None
    for conn in connectors:
        try:
            # HDMI/DVI/VGA: "ddc" symlink to the adapter. DP: the AUX adapter is a child "i2c-N".
            ddc = conn / "ddc"
            if ddc.is_symlink() and Path(os.path.realpath(ddc)).name == target:
                return conn
            if (conn / target).is_dir():
                return conn
        except OSError:
            continue
    return None


def _read_edid_i2c(bus: int) -> bytes:
    import fcntl

    fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)
    try:
        fcntl.ioctl(fd, I2C_SLAVE, EDID_I2C_ADDR)
        os.write(fd, b"\x00")
        return os.read(fd, 128)
    finally:
        os.close(fd)


def linux_identity(bus: int, drm_root: Path = DRM_ROOT, read_i2c=_read_edid_i2c) -> MonitorIdentity:
    conn = find_drm_connector(bus, drm_root)
    edid = b""
    if conn is not None:
        try:
            edid = (conn / "edid").read_bytes()
        except OSError:
            pass
    # Some drivers (e.g. NVIDIA proprietary) don't expose EDID in sysfs.
    if not any(parse_edid(edid)):
        try:
            edid = read_i2c(bus)
        except OSError:
            pass
    name, serial = parse_edid(edid)
    device = conn.name if conn is not None else f"i2c-{bus}"
    return MonitorIdentity(name=name, serial=serial, pnp_id=edid_pnp_id(edid), device=device)


def _linux_monitors_with_identity():
    try:
        from monitorcontrol import get_monitors
    except ImportError:
        return None
    pairs = []
    for monitor in get_monitors():
        bus = getattr(monitor.vcp, "bus_number", None)
        identity = linux_identity(bus) if isinstance(bus, int) else MonitorIdentity()
        pairs.append((monitor, identity))
    return pairs


# --------------------------------------------------------------------------- Windows


def _read_edid(pnp_id: str, instance: str) -> bytes:
    import winreg

    path = rf"SYSTEM\CurrentControlSet\Enum\DISPLAY\{pnp_id}\{instance}\Device Parameters"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
        value, _ = winreg.QueryValueEx(key, "EDID")
    return bytes(value)


def identity_from_interface(interface_name: str) -> MonitorIdentity:
    """Build an identity from a device interface path like \\\\?\\DISPLAY#GBT2752#5&...&UID4356#{guid}."""
    parts = interface_name.split("#")
    if len(parts) < 3:
        return MonitorIdentity()
    pnp_id, instance = parts[1], parts[2]
    try:
        name, serial = parse_edid(_read_edid(pnp_id, instance))
    except OSError:
        name, serial = "", ""
    return MonitorIdentity(name=name, serial=serial, pnp_id=pnp_id, device=rf"DISPLAY\{pnp_id}\{instance}")


@functools.cache
def _structs():
    from ctypes import wintypes

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("DeviceName", wintypes.WCHAR * 32),
            ("DeviceString", wintypes.WCHAR * 128),
            ("StateFlags", wintypes.DWORD),
            ("DeviceID", wintypes.WCHAR * 128),
            ("DeviceKey", wintypes.WCHAR * 128),
        ]

    return MONITORINFOEXW, DISPLAY_DEVICEW


def identities_for_hmonitor(hmonitor) -> list[MonitorIdentity]:
    """Identities of the active monitors attached to an HMONITOR, in enumeration order."""
    monitor_info_cls, display_device_cls = _structs()
    user32 = ctypes.windll.user32
    info = monitor_info_cls()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
        return []
    result = []
    i = 0
    while True:
        dev = display_device_cls()
        dev.cb = ctypes.sizeof(dev)
        if not user32.EnumDisplayDevicesW(info.szDevice, i, ctypes.byref(dev), EDD_GET_DEVICE_INTERFACE_NAME):
            break
        if dev.StateFlags & DISPLAY_DEVICE_ACTIVE:
            result.append(identity_from_interface(dev.DeviceID))
        i += 1
    return result


def _windows_monitors_with_identity():
    # Enumerate like monitorcontrol does, but keep the HMONITOR so each Monitor can be
    # paired with its device path / EDID.
    try:
        from monitorcontrol import Monitor
        from monitorcontrol.vcp.vcp_windows import WindowsVCP

        hmonitors = WindowsVCP._get_hmonitors()
        physical_for = WindowsVCP._physical_monitors_from_hmonitor
    except (ImportError, AttributeError):
        return None

    pairs = []
    for hmonitor in hmonitors:
        physical = list(physical_for(hmonitor))
        try:
            identities = identities_for_hmonitor(hmonitor)
        except OSError:
            identities = []
        for j, (handle, description) in enumerate(physical):
            identity = identities[j] if j < len(identities) else MonitorIdentity()
            pairs.append((Monitor(WindowsVCP(handle, description)), identity))
    return pairs
