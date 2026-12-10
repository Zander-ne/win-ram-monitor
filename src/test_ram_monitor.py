"""Unit tests for ram_monitor.pyw pure helpers, persistence, and Win32 reads."""

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import tempfile
import unittest


_SCRIPT_PATH = Path(__file__).resolve().parent / "ram_monitor.pyw"
_LOADER = SourceFileLoader("ram_monitor", str(_SCRIPT_PATH))
_SPEC = spec_from_loader(_LOADER.name, _LOADER)
ram_monitor = module_from_spec(_SPEC)
_LOADER.exec_module(ram_monitor)


class FormattingAndThresholdTests(unittest.TestCase):
    def test_format_rate_scales(self):
        self.assertEqual(ram_monitor.format_rate(-10), "0B")
        self.assertEqual(ram_monitor.format_rate(512), "512B")
        self.assertEqual(ram_monitor.format_rate(1536), "1.5K")
        self.assertEqual(ram_monitor.format_rate(25 * 1024), "25K")
        self.assertEqual(ram_monitor.format_rate(8.4 * 1024 * 1024), "8.4M")
        self.assertEqual(ram_monitor.format_rate(1.25 * 1024 ** 3), "1.25G")

    def test_classify_memory_level(self):
        self.assertEqual(ram_monitor.classify_memory_level(0.0), "normal")
        self.assertEqual(ram_monitor.classify_memory_level(74.9), "normal")
        self.assertEqual(ram_monitor.classify_memory_level(75.0), "warn")
        self.assertEqual(ram_monitor.classify_memory_level(84.9), "warn")
        self.assertEqual(ram_monitor.classify_memory_level(85.0), "critical")
        self.assertEqual(ram_monitor.classify_memory_level(92.0), "critical")

    def test_clamp_alpha(self):
        self.assertEqual(ram_monitor.clamp_alpha(0.05), 0.25)
        self.assertEqual(ram_monitor.clamp_alpha(0.753), 0.75)
        self.assertEqual(ram_monitor.clamp_alpha(1.5), 1.0)

    def test_choose_morphology(self):
        self.assertEqual(ram_monitor.choose_morphology(42, 1.0), "slim")
        self.assertEqual(ram_monitor.choose_morphology(74, 1.0), "standard")
        self.assertEqual(ram_monitor.choose_morphology(140, 1.0), "card")
        # 4K 150% DPI scaling keeps logical thresholds consistent
        self.assertEqual(ram_monitor.choose_morphology(66, 1.5), "slim")
        self.assertEqual(ram_monitor.choose_morphology(111, 1.5), "standard")
        self.assertEqual(ram_monitor.choose_morphology(200, 1.5), "card")

    def test_compute_slope_gb_per_min(self):
        self.assertIsNone(ram_monitor.compute_slope_gb_per_min([(0.0, 1024 ** 3)]))
        samples = [
            (0.0, 30 * 1024 ** 3),
            (5.0, 30 * 1024 ** 3),
            (10.0, 30 * 1024 ** 3),
            (30.0, int(30.5 * 1024 ** 3)),
            (35.0, int(30.5 * 1024 ** 3)),
            (40.0, int(30.5 * 1024 ** 3)),
        ]
        self.assertEqual(ram_monitor.compute_slope_gb_per_min(samples), 1.0)

    def test_clamp_and_snap_geometry(self):
        self.assertEqual(
            ram_monitor.clamp_position(-100, -50, 264, 60, (0, 0, 1920, 1080)),
            (4, 4),
        )
        self.assertEqual(
            ram_monitor.clamp_position(3000, 2000, 264, 60, (0, 0, 1920, 1080)),
            (1652, 1016),
        )
        self.assertEqual(
            ram_monitor.clamp_position(-900, 300, 264, 60, (-1920, 0, 3840, 2160)),
            (-900, 300),
        )
        self.assertEqual(
            ram_monitor.snap_to_edges(10, 100, 300, 80, (0, 0, 1920, 1040), threshold=14),
            (0, 100),
        )
        self.assertEqual(
            ram_monitor.snap_to_edges(1612, 952, 300, 80, (0, 0, 1920, 1040), threshold=14),
            (1620, 960),
        )

    def test_resize_edge_detection_and_clamping(self):
        self.assertEqual(ram_monitor.detect_resize_edge(295, 75, 300, 80), "se")
        self.assertEqual(ram_monitor.detect_resize_edge(2, 2, 300, 80), "nw")
        self.assertEqual(ram_monitor.detect_resize_edge(150, 40, 300, 80), None)

        self.assertEqual(
            ram_monitor.compute_resized_geometry(
                "nw", 500, 500, (100, 100, 300, 120), 210, 34, 540, 260
            ),
            (190, 186, 210, 34),
        )

    def test_select_network_octets_filters_ndis_and_loopback(self):
        rows = [
            {"oper_status": 1, "if_type": 71, "flags": 0x05, "in_octets": 2000, "out_octets": 800},
            {"oper_status": 1, "if_type": 71, "flags": 0x02, "in_octets": 2000, "out_octets": 800},
            {"oper_status": 1, "if_type": 24, "flags": 0x00, "in_octets": 99999, "out_octets": 99999},
            {"oper_status": 2, "if_type": 6, "flags": 0x05, "in_octets": 5000, "out_octets": 5000},
        ]
        self.assertEqual(ram_monitor.select_network_octets(rows), (2000, 800))


class PersistenceTests(unittest.TestCase):
    def test_config_roundtrip_and_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "cfg.json"
            default_cfg = ram_monitor.load_config(cfg_path)
            self.assertEqual(default_cfg["mode"], "ram")
            self.assertEqual(default_cfg["alpha"], 0.94)

            ram_monitor.save_config(
                cfg_path,
                {"x": 120, "y": 340, "w": 320, "h": 140, "mode": "cpu_net", "topmost": False, "alpha": 0.75},
            )
            loaded = ram_monitor.load_config(cfg_path)
            self.assertEqual(loaded["w"], 320)
            self.assertEqual(loaded["h"], 140)
            self.assertEqual(loaded["alpha"], 0.75)

            cfg_path.write_text('{"mode": "bad", "alpha": 0.01}', encoding="utf-8")
            sanitized = ram_monitor.load_config(cfg_path)
            self.assertEqual(sanitized["mode"], "ram")
            self.assertEqual(sanitized["alpha"], 0.25)

    def test_alert_log_appends_and_rotates(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "ram_alerts.log"
            ram_monitor.append_alert_log(log_path, "first-line")
            self.assertIn("first-line", log_path.read_text(encoding="utf-8"))

            orig_limit = ram_monitor.ALERT_LOG_MAX_BYTES
            try:
                ram_monitor.ALERT_LOG_MAX_BYTES = 5
                ram_monitor.append_alert_log(log_path, "second-line")
            finally:
                ram_monitor.ALERT_LOG_MAX_BYTES = orig_limit

            self.assertTrue((Path(tmp) / "ram_alerts.log.old").exists())
            self.assertEqual(log_path.read_text(encoding="utf-8").strip(), "second-line")


@unittest.skipUnless(os.name == "nt", "Win32 API checks require Windows")
class Win32TelemetryTests(unittest.TestCase):
    def test_memory_cpu_net_and_top_processes(self):
        tel = ram_monitor.SystemTelemetry()
        mem = tel.read_memory()
        self.assertGreater(mem["total_bytes"], 0)
        self.assertGreaterEqual(mem["percent"], 0.0)
        self.assertLessEqual(mem["percent"], 100.0)

        cpu = tel.read_cpu_percent()
        self.assertGreaterEqual(cpu, 0.0)
        self.assertLessEqual(cpu, 100.0)

        up, down = tel.read_network_rates()
        self.assertGreaterEqual(up, 0.0)
        self.assertGreaterEqual(down, 0.0)

        procs = tel.read_top_processes(limit=3)
        self.assertGreater(len(procs), 0)
        self.assertLessEqual(len(procs), 3)

    def test_selftest_entrypoint(self):
        self.assertEqual(ram_monitor.run_selftest(), 0)


if __name__ == "__main__":
    unittest.main()
