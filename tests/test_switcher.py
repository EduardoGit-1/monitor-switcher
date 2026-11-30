import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from monitor_switcher import cli, switcher  # noqa: E402
from monitor_switcher.config import ConfigError, MonitorConfig, MonitorMatch, parse_config, parse_input  # noqa: E402
from monitor_switcher.identity import MonitorIdentity, edid_pnp_id, find_drm_connector, linux_identity, parse_edid  # noqa: E402

DP, HDMI, VGA, USBC = 0x0F, 0x11, 0x01, 0x1B

CONFIG = """
[monitors.main]
name = "GO27Q24G"
serial = "AAA111"
inputs = ["DP1", "HDMI1"]

[monitors.second]
model = "VG248"
inputs = ["VGA", "HDMI"]
"""


class FakeDisplay:
    def __init__(self, index, model, current, fail_read=False, fail_set=False, name="", serial="", device=""):
        self.index = index
        self._model = model
        self.model_reads = 0
        self.identity = MonitorIdentity(name=name, serial=serial, device=device)
        self.current = current
        self.error = None
        self.fail_read = fail_read
        self.fail_set = fail_set
        self.set_calls = []

    @property
    def model(self):
        self.model_reads += 1
        return self._model

    def read_input(self):
        if self.fail_read:
            raise OSError("ddc read failed")
        return self.current

    def set_input(self, code):
        if self.fail_set:
            raise OSError("ddc write failed")
        self.set_calls.append(code)
        self.current = code


class ConfigTests(unittest.TestCase):
    def test_parse_input_names_aliases_and_codes(self):
        self.assertEqual(parse_input("DP1"), DP)
        self.assertEqual(parse_input("dp"), DP)
        self.assertEqual(parse_input("HDMI 1"), HDMI)
        self.assertEqual(parse_input("VGA"), VGA)
        self.assertEqual(parse_input(0x1B), USBC)
        self.assertEqual(parse_input("0x1b"), USBC)
        self.assertEqual(parse_input("27"), USBC)

    def test_parse_input_rejects_bad_values(self):
        for bad in ("USB-Q", 300, -1, True, 1.5):
            with self.assertRaises(ConfigError):
                parse_input(bad)

    def test_parse_config(self):
        cfgs = parse_config({"monitors": {"main": {"model": "X", "inputs": [0x1B, "DP1"]}}})
        self.assertEqual(cfgs["main"], MonitorConfig("main", MonitorMatch(model="X"), (USBC, DP)))

    def test_parse_config_identity_keys(self):
        cfgs = parse_config(
            {"monitors": {"m": {"name": "GO27Q24G", "serial": 1234, "device": "UID4356", "inputs": ["DP", "HDMI"]}}}
        )
        self.assertEqual(cfgs["m"].match, MonitorMatch(name="GO27Q24G", serial="1234", device="UID4356"))

    def test_parse_config_errors(self):
        bad = [
            {},
            {"monitors": {}},
            {"monitors": {"m": {"inputs": ["DP1", "HDMI1"]}}},
            {"monitors": {"m": {"name": "", "inputs": ["DP1", "HDMI1"]}}},
            {"monitors": {"m": {"model": "X", "inputs": ["DP1"]}}},
            {"monitors": {"m": {"model": "X", "inputs": ["DP1", "DP"]}}},
        ]
        for data in bad:
            with self.assertRaises(ConfigError, msg=data):
                parse_config(data)


class SwitcherTests(unittest.TestCase):
    cfg = MonitorConfig("main", MonitorMatch(model="U2720"), (DP, HDMI))

    def test_next_input_toggles_and_falls_back_to_first(self):
        self.assertEqual(switcher.next_input(self.cfg, DP), HDMI)
        self.assertEqual(switcher.next_input(self.cfg, HDMI), DP)
        self.assertEqual(switcher.next_input(self.cfg, VGA), DP)

    def test_toggle_twice_returns_to_original(self):
        d = FakeDisplay(0, "DELL U2720Q", DP)
        self.assertEqual(switcher.toggle_display(self.cfg, d).new, HDMI)
        self.assertEqual(switcher.toggle_display(self.cfg, d).new, DP)
        self.assertEqual(d.set_calls, [HDMI, DP])

    def test_toggle_does_not_set_when_read_fails(self):
        d = FakeDisplay(0, "DELL U2720Q", DP, fail_read=True)
        r = switcher.toggle_display(self.cfg, d)
        self.assertIn("read", r.error)
        self.assertEqual(d.set_calls, [])

    def test_match_is_case_insensitive_and_exclusive(self):
        a = MonitorConfig("a", MonitorMatch(model="vg248"), (VGA, HDMI))
        b = MonitorConfig("b", MonitorMatch(model="VG248"), (VGA, HDMI))
        d1, d2 = FakeDisplay(0, "ASUS VG248QE", VGA), FakeDisplay(1, "ASUS VG248QE", VGA)
        self.assertEqual(switcher.match_displays([a, b], [d1, d2]), {"a": d1, "b": d2})

    def test_match_skips_displays_without_model(self):
        d = FakeDisplay(0, "", DP)
        self.assertEqual(switcher.match_displays([self.cfg], [d]), {"main": None})

    def test_identical_monitors_distinguished_by_serial(self):
        left = FakeDisplay(0, "GIGABYTE", DP, name="GO27Q24G", serial="AAA111")
        right = FakeDisplay(1, "GIGABYTE", DP, name="GO27Q24G", serial="BBB222")
        a = MonitorConfig("a", MonitorMatch(name="go27q24g", serial="BBB222"), (DP, HDMI))
        b = MonitorConfig("b", MonitorMatch(name="GO27Q24G", serial="aaa111"), (DP, HDMI))
        self.assertEqual(switcher.match_displays([a, b], [left, right]), {"a": right, "b": left})

    def test_identical_monitors_distinguished_by_device(self):
        left = FakeDisplay(0, "", DP, name="GO27Q24G", device=r"DISPLAY\GBT2752\5&1&0&UID4356")
        right = FakeDisplay(1, "", DP, name="GO27Q24G", device=r"DISPLAY\GBT2752\5&1&0&UID4357")
        a = MonitorConfig("a", MonitorMatch(device="uid4357"), (DP, HDMI))
        self.assertEqual(switcher.match_displays([a], [left, right]), {"a": right})

    def test_name_is_exact_not_substring(self):
        d = FakeDisplay(0, "", DP, name="GO27Q24G-X")
        cfg = MonitorConfig("a", MonitorMatch(name="GO27Q24G"), (DP, HDMI))
        self.assertEqual(switcher.match_displays([cfg], [d]), {"a": None})

    def test_more_specific_config_matched_first(self):
        generic = MonitorConfig("generic", MonitorMatch(name="GO27Q24G"), (DP, HDMI))
        specific = MonitorConfig("specific", MonitorMatch(name="GO27Q24G", serial="AAA111"), (DP, HDMI))
        d1 = FakeDisplay(0, "", DP, name="GO27Q24G", serial="AAA111")
        d2 = FakeDisplay(1, "", DP, name="GO27Q24G", serial="BBB222")
        result = switcher.match_displays([generic, specific], [d1, d2])
        self.assertEqual(result, {"generic": d2, "specific": d1})
        self.assertEqual(list(result), ["generic", "specific"])

    def test_model_not_read_when_identity_is_enough(self):
        d = FakeDisplay(0, "GIGABYTE", DP, name="GO27Q24G")
        cfg = MonitorConfig("a", MonitorMatch(name="GO27Q24G"), (DP, HDMI))
        switcher.match_displays([cfg], [d])
        self.assertEqual(d.model_reads, 0)


def make_edid(name=b"GO27Q24G", serial=b"26162F008112", serial32=0x01010101):
    edid = bytearray(128)
    edid[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    edid[8:12] = bytes.fromhex("1c545227")  # GBT, product 0x2752
    edid[12:16] = serial32.to_bytes(4, "little")
    edid[54:72] = bytes([0, 0, 0, 0xFD, 0]) + bytes(13)
    if name is not None:
        edid[72:90] = bytes([0, 0, 0, 0xFC, 0]) + (name + b"\n").ljust(13, b" ")
    if serial is not None:
        edid[90:108] = bytes([0, 0, 0, 0xFF, 0]) + (serial + b"\x00").ljust(13, b" ")
    return bytes(edid)


class EdidTests(unittest.TestCase):
    def test_parse_name_and_serial_descriptors(self):
        self.assertEqual(parse_edid(make_edid()), ("GO27Q24G", "26162F008112"))

    def test_numeric_serial_fallback_ignores_placeholders(self):
        self.assertEqual(parse_edid(make_edid(serial=None, serial32=12345)), ("GO27Q24G", "12345"))
        self.assertEqual(parse_edid(make_edid(serial=None)), ("GO27Q24G", ""))

    def test_invalid_edid(self):
        self.assertEqual(parse_edid(b"garbage"), ("", ""))

    def test_pnp_id(self):
        self.assertEqual(edid_pnp_id(make_edid()), "GBT2752")


class LinuxIdentityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.i2c_calls = []

    def connector(self, name, edid=b"", aux_bus=None):
        conn = self.root / name
        conn.mkdir()
        (conn / "edid").write_bytes(edid)
        if aux_bus is not None:
            (conn / f"i2c-{aux_bus}").mkdir()
        return conn

    def fake_i2c(self, edid=None):
        def read(bus):
            self.i2c_calls.append(bus)
            if edid is None:
                raise OSError("no device")
            return edid

        return read

    def test_dp_connector_found_by_aux_child(self):
        self.connector("card1-HDMI-A-1", aux_bus=3)
        conn = self.connector("card1-DP-2", aux_bus=7)
        self.assertEqual(find_drm_connector(7, self.root), conn)
        self.assertIsNone(find_drm_connector(9, self.root))

    def test_connector_found_by_ddc_symlink(self):
        adapter = self.root / "adapters" / "i2c-5"
        adapter.mkdir(parents=True)
        conn = self.connector("card0-HDMI-A-1")
        try:
            os.symlink(adapter, conn / "ddc", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not permitted")
        self.assertEqual(find_drm_connector(5, self.root), conn)

    def test_identity_from_sysfs(self):
        self.connector("card1-DP-2", edid=make_edid(), aux_bus=7)
        ident = linux_identity(7, self.root, self.fake_i2c())
        self.assertEqual(ident, MonitorIdentity("GO27Q24G", "26162F008112", "GBT2752", "card1-DP-2"))
        self.assertEqual(self.i2c_calls, [])

    def test_falls_back_to_i2c_when_sysfs_edid_empty(self):
        self.connector("card1-DP-2", aux_bus=7)
        ident = linux_identity(7, self.root, self.fake_i2c(make_edid()))
        self.assertEqual((ident.name, ident.device), ("GO27Q24G", "card1-DP-2"))
        self.assertEqual(self.i2c_calls, [7])

    def test_no_connector_uses_bus_as_device(self):
        ident = linux_identity(4, self.root, self.fake_i2c(make_edid(serial=None)))
        self.assertEqual(ident, MonitorIdentity("GO27Q24G", "", "GBT2752", "i2c-4"))

    def test_unreadable_edid_gives_empty_identity(self):
        ident = linux_identity(4, self.root / "missing", self.fake_i2c())
        self.assertEqual(ident, MonitorIdentity(device="i2c-4"))


class FakeMonitorcontrolMonitor:
    """Mimics monitorcontrol.Monitor for DDCDisplay tests."""

    def __init__(self, current, raise_value_error=False):
        self.current = current
        self.raise_value_error = raise_value_error
        self.entered = 0
        self.vcp = self

    def __enter__(self):
        self.entered += 1
        return self

    def __exit__(self, *exc):
        return False

    def get_vcp_capabilities(self):
        return {"model": "DELL U2720Q"}

    def get_input_source(self):
        if self.raise_value_error:
            raise ValueError(f"{self.current} is not a valid InputSource")
        return self.current

    def get_vcp_feature(self, code):
        assert code == 0x60
        return self.current, 0xFF

    def set_input_source(self, value):
        self.current = value


class DDCDisplayTests(unittest.TestCase):
    def test_reads_model_and_input(self):
        m = FakeMonitorcontrolMonitor(DP)
        d = switcher.DDCDisplay(0, m)
        self.assertEqual(d.model, "DELL U2720Q")
        self.assertIsNone(d.error)
        self.assertEqual(d.read_input(), DP)
        d.set_input(USBC)
        self.assertEqual(m.current, USBC)

    def test_falls_back_to_raw_vcp_for_unknown_codes(self):
        d = switcher.DDCDisplay(0, FakeMonitorcontrolMonitor(USBC, raise_value_error=True))
        self.assertEqual(d.read_input(), USBC)

    def test_capabilities_read_lazily(self):
        m = FakeMonitorcontrolMonitor(DP)
        d = switcher.DDCDisplay(0, m, MonitorIdentity(name="GO27Q24G"))
        self.assertEqual(m.entered, 0)
        self.assertEqual(d.model, "DELL U2720Q")
        self.assertEqual(d.model, "DELL U2720Q")
        self.assertEqual(m.entered, 1)


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
        tmp.write(CONFIG)
        tmp.close()
        self.config = tmp.name
        self.addCleanup(os.unlink, tmp.name)

    def run_cli(self, *args, displays):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", self.config, *args], detect=lambda: displays)
        return code, out.getvalue(), err.getvalue()

    def test_toggle_all_desktop(self):
        main, second = FakeDisplay(0, "GIGABYTE", DP, name="GO27Q24G", serial="AAA111"), FakeDisplay(1, "ASUS VG248QE", HDMI)
        code, out, _ = self.run_cli("toggle", displays=[second, main])
        self.assertEqual(code, 0)
        self.assertEqual((main.current, second.current), (HDMI, VGA))
        code, _, _ = self.run_cli("toggle", displays=[second, main])
        self.assertEqual((main.current, second.current), (DP, HDMI))

    def test_toggle_all_laptop_with_only_main(self):
        main = FakeDisplay(0, "GIGABYTE", HDMI, name="GO27Q24G", serial="AAA111")
        code, out, _ = self.run_cli("toggle", displays=[main])
        self.assertEqual(code, 0)
        self.assertEqual(main.current, DP)
        self.assertIn("second: not connected", out)

    def test_toggle_single_monitor(self):
        main, second = FakeDisplay(0, "GIGABYTE", DP, name="GO27Q24G", serial="AAA111"), FakeDisplay(1, "ASUS VG248QE", HDMI)
        code, _, _ = self.run_cli("toggle", "--monitor", "second", displays=[main, second])
        self.assertEqual(code, 0)
        self.assertEqual((main.current, second.current), (DP, VGA))

    def test_toggle_single_missing_monitor_fails(self):
        code, _, _ = self.run_cli("toggle", "-m", "second", displays=[FakeDisplay(0, "GIGABYTE", DP, name="GO27Q24G", serial="AAA111")])
        self.assertEqual(code, 1)

    def test_toggle_unknown_name_is_config_error(self):
        code, _, err = self.run_cli("toggle", "-m", "third", displays=[])
        self.assertEqual(code, 2)
        self.assertIn("third", err)

    def test_toggle_nothing_connected_fails(self):
        code, _, _ = self.run_cli("toggle", displays=[])
        self.assertEqual(code, 1)

    def test_toggle_read_error_fails(self):
        main = FakeDisplay(0, "GIGABYTE", DP, name="GO27Q24G", serial="AAA111", fail_read=True)
        code, _, err = self.run_cli("toggle", displays=[main])
        self.assertEqual(code, 1)
        self.assertIn("ERROR", err)

    def test_set(self):
        main = FakeDisplay(0, "GIGABYTE", DP, name="GO27Q24G", serial="AAA111")
        code, _, _ = self.run_cli("set", "main", "0x1b", displays=[main])
        self.assertEqual(code, 0)
        self.assertEqual(main.current, USBC)

    def test_list(self):
        main = FakeDisplay(0, "GIGABYTE", DP, name="GO27Q24G", serial="AAA111")
        code, out, _ = self.run_cli("list", displays=[main])
        self.assertEqual(code, 0)
        self.assertIn("GO27Q24G", out)
        self.assertIn("DP1 (0x0F)", out)
        self.assertIn("[config: main]", out)


if __name__ == "__main__":
    unittest.main()
