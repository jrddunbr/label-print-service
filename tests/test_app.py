from __future__ import annotations

import base64
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from service import create_app
from service.config import ServiceConfig


class LabelPrintServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.binary_path = Path(self.temp_dir.name) / "ptouch-print"
        self.binary_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.binary_path.chmod(0o755)

        self.app = create_app(
            ServiceConfig(
                ptouch_print_bin=str(self.binary_path),
                temp_dir=self.temp_dir.name,
            )
        )
        self.client = self.app.test_client()

    def test_printer_info_returns_parsed_details(self) -> None:
        service = self.app.extensions["printer_service"]

        def fake_run_unlocked(args, *, timeout):
            self.assertEqual(args, ["--timeout", "5", "--info"])
            return subprocess.CompletedProcess(
                [str(self.binary_path), *args],
                0,
                stdout=(
                    "printer has 180 dpi, maximum printing width is 128 px\n"
                    "maximum printing width for this tape is 76px\n"
                    "media width = 12 mm\n"
                ),
                stderr="PT-P700 found on USB bus 1, device 11\n",
            )

        service._run_ptouch_unlocked = fake_run_unlocked

        response = self.client.get("/printer/info")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["model"], "PT-P700")
        self.assertFalse(payload["printer"]["busy"])
        self.assertEqual(payload["printer"]["reason"], "idle")
        self.assertEqual(payload["loaded_tape"]["width_mm"], 12)
        self.assertEqual(payload["loaded_tape"]["width_px"], 76)
        self.assertEqual(payload["loaded_tape"]["length"]["mode"], "continuous")
        self.assertIn({"width_mm": 12, "width_px": 76}, payload["supported_tape_sizes"])
        self.assertNotIn({"width_mm": 36, "width_px": 192}, payload["supported_tape_sizes"])
        self.assertIn("maximum printing width for this tape is 76px", payload["raw"]["stdout"])
        self.assertIn("PT-P700 found on USB bus", payload["raw"]["stderr"])

    def test_printer_info_uses_cache_without_new_printer_commands(self) -> None:
        service = self.app.extensions["printer_service"]
        calls: list[list[str]] = []

        def fake_run_unlocked(args, *, timeout):
            calls.append(args)
            return subprocess.CompletedProcess(
                [str(self.binary_path), *args],
                0,
                stdout=(
                    "printer has 180 dpi, maximum printing width is 128 px\n"
                    "maximum printing width for this tape is 76px\n"
                    "media width = 12 mm\n"
                ),
                stderr="PT-P700 found on USB bus 1, device 11\n",
            )

        service._run_ptouch_unlocked = fake_run_unlocked

        first = self.client.get("/printer/info")
        second = self.client.get("/printer/info")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(calls), 1)

    def test_printer_info_reports_cooldown_busy_state(self) -> None:
        service = self.app.extensions["printer_service"]

        def fake_run_unlocked(args, *, timeout):
            return subprocess.CompletedProcess(
                [str(self.binary_path), *args],
                0,
                stdout=(
                    "printer has 180 dpi, maximum printing width is 128 px\n"
                    "maximum printing width for this tape is 76px\n"
                    "media width = 12 mm\n"
                ),
                stderr="PT-P700 found on USB bus 1, device 11\n",
            )

        service._run_ptouch_unlocked = fake_run_unlocked
        service._next_command_after = 100.0

        with patch("service.printer_service.time.monotonic", return_value=99.0):
            response = self.client.get("/printer/info")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["printer"]["busy"])
        self.assertEqual(payload["printer"]["reason"], "cooldown")

    def test_printer_info_returns_immediate_busy_snapshot_while_printing(self) -> None:
        service = self.app.extensions["printer_service"]
        service._active_print_jobs = 1
        service._cached_printer_info = {
            "model": "PT-P700",
            "loaded_tape": {
                "width_mm": 12,
                "width_px": 76,
                "length": {
                    "mode": "continuous",
                    "length_mm": None,
                    "length_px": None,
                    "note": "Continuous tape: no fixed label length detected by ptouch-print.",
                    "inferred": True,
                },
            },
            "supported_tape_sizes": [{"width_mm": 12, "width_px": 76}],
            "raw": {"stdout": "cached", "stderr": "cached"},
        }

        response = self.client.get("/printer/info")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["printer"]["busy"])
        self.assertEqual(payload["printer"]["reason"], "printing")
        self.assertEqual(payload["model"], "PT-P700")
        self.assertEqual(payload["raw"]["stdout"], "cached")

    def test_print_code128_accepts_valid_request(self) -> None:
        service = self.app.extensions["printer_service"]

        def fake_run_unlocked(args, *, timeout):
            self.assertIn("--image", args)
            return subprocess.CompletedProcess(
                [str(self.binary_path), *args],
                0,
                stdout="printed\n",
                stderr="",
            )

        service._run_ptouch_unlocked = fake_run_unlocked

        response = self.client.post(
            "/print/code128",
            json={"text": "ABC-12345", "caption": "ABC-12345"},
        )
        self.assertEqual(response.status_code, 202)
        payload = response.get_json()
        self.assertEqual(payload["operation"], "print_code128")
        self.assertEqual(payload["label"]["text"], "ABC-12345")

    def test_print_image_accepts_base64_json(self) -> None:
        service = self.app.extensions["printer_service"]

        def fake_run_unlocked(args, *, timeout):
            self.assertIn("--image", args)
            return subprocess.CompletedProcess(
                [str(self.binary_path), *args],
                0,
                stdout="printed\n",
                stderr="",
            )

        service._run_ptouch_unlocked = fake_run_unlocked
        service._get_loaded_tape_info = lambda: {
            "width_mm": 12,
            "width_px": 76,
            "length": {
                "mode": "continuous",
                "length_mm": None,
                "length_px": None,
            },
        }

        image = Image.new("RGB", (32, 16), "white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")

        response = self.client.post("/print/image", json={"image_base64": encoded})
        self.assertEqual(response.status_code, 202)
        payload = response.get_json()
        self.assertEqual(payload["operation"], "print_image")
        self.assertEqual(payload["image"]["width_px"], 32)

    def test_print_image_rejects_image_outside_loaded_tape_dimensions(self) -> None:
        service = self.app.extensions["printer_service"]
        service._get_loaded_tape_info = lambda: {
            "width_mm": 12,
            "width_px": 76,
            "length": {
                "mode": "fixed",
                "length_mm": 20,
                "length_px": 100,
            },
        }

        image = Image.new("RGB", (140, 90), "white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")

        response = self.client.post("/print/image", json={"image_base64": encoded})
        self.assertEqual(response.status_code, 400)
        self.assertIn("do not fit the loaded tape width", response.get_json()["error"])

    def test_print_image_rejects_image_exceeding_loaded_tape_length(self) -> None:
        service = self.app.extensions["printer_service"]
        service._get_loaded_tape_info = lambda: {
            "width_mm": 12,
            "width_px": 76,
            "length": {
                "mode": "fixed",
                "length_mm": 30,
                "length_px": 100,
            },
        }

        image = Image.new("RGB", (140, 60), "white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")

        response = self.client.post("/print/image", json={"image_base64": encoded})
        self.assertEqual(response.status_code, 400)
        self.assertIn("do not fit the loaded tape length", response.get_json()["error"])

    def test_print_image_rejects_empty_request(self) -> None:
        response = self.client.post("/print/image", data={})
        self.assertEqual(response.status_code, 400)
        self.assertIn("provide an image file", response.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
