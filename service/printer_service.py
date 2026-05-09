from __future__ import annotations

import base64
import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

from PIL import Image
from werkzeug.datastructures import FileStorage
from werkzeug.wrappers import Request

from .barcode_renderer import render_code128_png
from .config import ServiceConfig

SUPPORTED_TAPE_SIZES = (
    {"width_mm": 4, "width_px": 24},
    {"width_mm": 6, "width_px": 32},
    {"width_mm": 9, "width_px": 52},
    {"width_mm": 12, "width_px": 76},
    {"width_mm": 18, "width_px": 120},
    {"width_mm": 21, "width_px": 124},
    {"width_mm": 24, "width_px": 128},
    {"width_mm": 36, "width_px": 192},
)


class InvalidRequestError(ValueError):
    pass


class PrinterCommandError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        command: list[str],
        returncode: int,
        stdout: str,
        stderr: str,
    ) -> None:
        super().__init__(message)
        self.command = command
        self.returncode = returncode
        self.stdout = self._coerce_output(stdout)
        self.stderr = self._coerce_output(stderr)

    @staticmethod
    def _coerce_output(value: str | bytes | None) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value


class PrinterService:
    def __init__(self, config: ServiceConfig) -> None:
        self.config = config
        self._printer_lock = threading.RLock()
        self._active_print_jobs = 0
        self._next_command_after = 0.0
        self._printer_command_generation = 0
        self._cached_printer_info: dict | None = None
        self._cached_printer_info_at = 0.0
        self._cached_printer_info_generation = -1

    def get_printer_info(self) -> dict:
        immediate_state = self._busy_state_unlocked()
        if immediate_state["reason"] == "printing":
            return self._cached_or_placeholder_info(immediate_state)

        with self._printer_lock:
            now = time.monotonic()
            busy_info = self._busy_state_unlocked(now)
            if (
                self._cached_printer_info is not None
                and self._cached_printer_info_generation == self._printer_command_generation
                and now - self._cached_printer_info_at <= self.config.printer_info_cache_ttl_sec
            ):
                return self._with_busy_state(self._cached_printer_info, busy_info)

            try:
                completed = self._run_ptouch_unlocked(
                    ["--timeout", str(self.config.printer_wait_timeout_sec), "--info"],
                    timeout=self.config.printer_info_timeout_sec,
                )
            except PrinterCommandError:
                if self._cached_printer_info is not None:
                    return self._with_busy_state(
                        self._cached_printer_info,
                        self._degraded_busy_state_unlocked(now),
                    )
                raise

            parsed = self._parse_printer_info(completed.stdout, completed.stderr)
            self._cached_printer_info = parsed
            self._cached_printer_info_at = time.monotonic()
            self._cached_printer_info_generation = self._printer_command_generation
            return self._with_busy_state(parsed, self._busy_state_unlocked())

    def print_code128(self, payload: dict) -> dict:
        text = self._require_string(payload, "text", max_length=128)
        caption = self._require_string(payload, "caption", optional=True, max_length=128)
        if caption is None:
            caption = text

        module_width = self._positive_int(payload.get("module_width", 2), "module_width", max_value=16)
        height = self._positive_int(payload.get("height", 76), "height", max_value=512)
        quiet_zone = self._non_negative_int(payload.get("quiet_zone", 10), "quiet_zone", max_value=64)
        text_scale = self._positive_int(payload.get("text_scale", 1), "text_scale", max_value=8)
        vertical_padding = self._non_negative_int(
            payload.get("vertical_padding", 3),
            "vertical_padding",
            max_value=64,
        )

        with self._temp_png_path() as png_path:
            try:
                width, image_height = render_code128_png(
                    png_path,
                    data=text,
                    caption=caption,
                    module_width=module_width,
                    height=height,
                    quiet_zone=quiet_zone,
                    text_scale=text_scale,
                    vertical_padding=vertical_padding,
                )
            except ValueError as exc:
                raise InvalidRequestError(str(exc)) from exc

            completed = self._print_png(png_path)

        return {
            "status": "accepted",
            "operation": "print_code128",
            "label": {
                "text": text,
                "caption": caption,
                "width_px": width,
                "height_px": image_height,
            },
            "printer": self._completed_summary(completed),
        }

    def print_image(self, request: Request) -> dict:
        image_bytes = self._extract_image_bytes(request)
        with self._temp_png_path() as png_path:
            tape_info = self._get_loaded_tape_info()
            image_info = self._normalize_image_to_ptouch_png(image_bytes, png_path, tape_info)
            completed = self._print_png(png_path)

        return {
            "status": "accepted",
            "operation": "print_image",
            "image": image_info,
            "printer": self._completed_summary(completed),
        }

    def _extract_image_bytes(self, request: Request) -> bytes:
        if request.mimetype == "application/json":
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                raise InvalidRequestError("request body must be a JSON object")
            encoded = payload.get("image_base64")
            if not isinstance(encoded, str) or not encoded.strip():
                raise InvalidRequestError("image_base64 must be a non-empty base64 string")
            try:
                image_bytes = base64.b64decode(encoded, validate=True)
            except (base64.binascii.Error, ValueError) as exc:
                raise InvalidRequestError("image_base64 is not valid base64 data") from exc
            return self._validate_upload_size(image_bytes)

        uploaded = request.files.get("image")
        if not isinstance(uploaded, FileStorage) or not uploaded.filename:
            raise InvalidRequestError(
                "provide an image file as multipart field 'image' or JSON field 'image_base64'"
            )
        image_bytes = uploaded.read()
        return self._validate_upload_size(image_bytes)

    def _validate_upload_size(self, image_bytes: bytes) -> bytes:
        if not image_bytes:
            raise InvalidRequestError("image payload is empty")
        if len(image_bytes) > self.config.max_upload_bytes:
            raise InvalidRequestError(
                f"image payload exceeds MAX_UPLOAD_BYTES ({self.config.max_upload_bytes})"
            )
        return image_bytes

    def _normalize_image_to_ptouch_png(
        self,
        image_bytes: bytes,
        output_path: Path,
        tape_info: dict,
    ) -> dict:
        try:
            image = Image.open(BytesIO(image_bytes))
            image.load()
        except Exception as exc:
            raise InvalidRequestError("unable to decode image payload") from exc

        width, height = image.size
        if width <= 0 or height <= 0:
            raise InvalidRequestError("image dimensions must be positive")
        if width > self.config.max_image_dimension_px or height > self.config.max_image_dimension_px:
            raise InvalidRequestError(
                f"image dimensions exceed MAX_IMAGE_DIMENSION_PX ({self.config.max_image_dimension_px})"
            )
        self._validate_image_dimensions_for_loaded_tape(width, height, tape_info)

        grayscale = image.convert("L")
        bw_image = grayscale.point(lambda pixel: 0 if pixel < 128 else 255, mode="1")
        palette_image = bw_image.convert("P")
        palette_image.putpalette([255, 255, 255, 0, 0, 0] + [0, 0, 0] * 254)
        palette_image.save(output_path, format="PNG", optimize=True)

        return {
            "width_px": width,
            "height_px": height,
            "mode": "1-bit palette PNG",
        }

    def _get_loaded_tape_info(self) -> dict:
        info = self.get_printer_info()
        loaded_tape = info.get("loaded_tape")
        if not isinstance(loaded_tape, dict):
            raise InvalidRequestError("unable to determine loaded tape dimensions")
        return loaded_tape

    @staticmethod
    def _validate_image_dimensions_for_loaded_tape(
        width_px: int,
        height_px: int,
        tape_info: dict,
    ) -> None:
        tape_width_px = tape_info.get("width_px")
        if not isinstance(tape_width_px, int) or tape_width_px <= 0:
            raise InvalidRequestError("loaded tape width is unavailable")

        length_info = tape_info.get("length")
        length_mode = length_info.get("mode") if isinstance(length_info, dict) else None
        length_px = length_info.get("length_px") if isinstance(length_info, dict) else None

        width_matches = height_px <= tape_width_px
        rotated_width_matches = width_px <= tape_width_px
        if not width_matches and not rotated_width_matches:
            raise InvalidRequestError(
                "image dimensions do not fit the loaded tape width: "
                f"loaded tape allows {tape_width_px}px across the tape, "
                f"got image {width_px}px x {height_px}px"
            )

        if length_mode == "continuous":
            return

        if not isinstance(length_px, int) or length_px <= 0:
            raise InvalidRequestError("loaded tape length is unavailable")

        candidate_lengths = []
        if width_matches:
            candidate_lengths.append(width_px)
        if rotated_width_matches:
            candidate_lengths.append(height_px)
        if not any(length <= length_px for length in candidate_lengths):
            raise InvalidRequestError(
                "image dimensions do not fit the loaded tape length: "
                f"loaded tape allows up to {length_px}px along the tape, "
                f"got image {width_px}px x {height_px}px"
            )

    def _print_png(self, png_path: Path) -> subprocess.CompletedProcess[str]:
        with self._printer_lock:
            self._active_print_jobs += 1
            try:
                completed = self._run_ptouch_unlocked(
                    ["--timeout", str(self.config.printer_wait_timeout_sec), "--image", str(png_path)],
                    timeout=self.config.printer_command_timeout_sec,
                )
            finally:
                self._active_print_jobs -= 1

            self._printer_command_generation += 1
            self._next_command_after = time.monotonic() + self.config.printer_post_command_delay_sec
            return completed

    def _run_ptouch(
        self,
        args: list[str],
        *,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        with self._printer_lock:
            return self._run_ptouch_unlocked(args, timeout=timeout)

    def _run_ptouch_unlocked(
        self,
        args: list[str],
        *,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        binary = self._resolve_ptouch_binary()
        command = [binary, *args]
        delay_remaining = self._next_command_after - time.monotonic()
        if delay_remaining > 0:
            time.sleep(delay_remaining)
        try:
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise PrinterCommandError(
                f"ptouch-print timed out after {timeout} seconds",
                command=command,
                returncode=-1,
                stdout=exc.stdout or "",
                stderr=exc.stderr or "",
            ) from exc

        if completed.returncode != 0:
            raise PrinterCommandError(
                "ptouch-print returned a non-zero exit code",
                command=command,
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
            )
        return completed

    def _resolve_ptouch_binary(self) -> str:
        configured = Path(self.config.ptouch_print_bin)
        if configured.is_file():
            return str(configured)
        found = shutil.which(self.config.ptouch_print_bin)
        if found:
            return found
        raise FileNotFoundError(
            f"ptouch-print binary not found at {self.config.ptouch_print_bin}; build it or set PTOUCH_PRINT_BIN"
        )

    @contextmanager
    def _temp_png_path(self):
        with tempfile.NamedTemporaryFile(
            suffix=".png",
            prefix="labelprintservice-",
            dir=self.config.temp_dir,
            delete=True,
        ) as handle:
            yield Path(handle.name)

    @staticmethod
    def _parse_printer_info(stdout: str, stderr: str) -> dict:
        model_match = re.search(r"(?P<model>[A-Z0-9-]+)\s+found on USB bus", stderr)
        printer_max_width_px_match = re.search(
            r"maximum printing width is (?P<width>\d+)\s*px",
            stdout,
        )
        tape_width_mm_match = re.search(r"media width = (?P<width>\d+)\s*mm", stdout)
        tape_width_px_match = re.search(
            r"maximum printing width for this tape is (?P<width>\d+)px",
            stdout,
        )

        model = model_match.group("model") if model_match else None
        printer_max_width_px = (
            int(printer_max_width_px_match.group("width")) if printer_max_width_px_match else None
        )
        tape_width_mm = int(tape_width_mm_match.group("width")) if tape_width_mm_match else None
        tape_width_px = int(tape_width_px_match.group("width")) if tape_width_px_match else None
        supported_tape_sizes = [
            tape_size
            for tape_size in SUPPORTED_TAPE_SIZES
            if printer_max_width_px is None or tape_size["width_px"] <= printer_max_width_px
        ]
        return {
            "model": model,
            "loaded_tape": {
                "width_mm": tape_width_mm,
                "width_px": tape_width_px,
                "length": {
                    "mode": "continuous",
                    "length_mm": None,
                    "length_px": None,
                    "note": "Continuous tape: no fixed label length detected by ptouch-print.",
                    "inferred": True,
                },
            },
            "supported_tape_sizes": supported_tape_sizes,
            "raw": {
                "stdout": stdout.strip(),
                "stderr": stderr.strip(),
            },
        }

    def _busy_state_unlocked(self, now: float | None = None) -> dict[str, str | bool]:
        current = time.monotonic() if now is None else now
        if self._active_print_jobs > 0:
            return {"busy": True, "reason": "printing"}
        if current < self._next_command_after:
            return {"busy": True, "reason": "cooldown"}
        return {"busy": False, "reason": "idle"}

    def _degraded_busy_state_unlocked(self, now: float | None = None) -> dict[str, str | bool]:
        state = self._busy_state_unlocked(now)
        if state["busy"]:
            return state
        return {"busy": False, "reason": "status_unavailable"}

    def _cached_or_placeholder_info(self, busy_state: dict[str, str | bool]) -> dict:
        payload = self._cached_printer_info or self._empty_printer_info()
        return self._with_busy_state(payload, busy_state)

    @staticmethod
    def _empty_printer_info() -> dict:
        return {
            "model": None,
            "loaded_tape": {
                "width_mm": None,
                "width_px": None,
                "length": {
                    "mode": "unknown",
                    "length_mm": None,
                    "length_px": None,
                    "note": "Printer status is not yet available.",
                    "inferred": True,
                },
            },
            "supported_tape_sizes": [],
            "raw": {
                "stdout": "",
                "stderr": "",
            },
        }

    @staticmethod
    def _with_busy_state(payload: dict, busy_state: dict[str, str | bool]) -> dict:
        return {
            **payload,
            "printer": busy_state,
        }

    @staticmethod
    def _require_string(
        payload: dict,
        key: str,
        *,
        optional: bool = False,
        max_length: int,
    ) -> str | None:
        value = payload.get(key)
        if value is None and optional:
            return None
        if not isinstance(value, str):
            raise InvalidRequestError(f"{key} must be a string")
        value = value.strip()
        if not value:
            raise InvalidRequestError(f"{key} must not be empty")
        if len(value) > max_length:
            raise InvalidRequestError(f"{key} must be at most {max_length} characters")
        return value

    @staticmethod
    def _positive_int(value, key: str, *, max_value: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise InvalidRequestError(f"{key} must be an integer") from exc
        if parsed <= 0:
            raise InvalidRequestError(f"{key} must be greater than zero")
        if parsed > max_value:
            raise InvalidRequestError(f"{key} must be at most {max_value}")
        return parsed

    @staticmethod
    def _non_negative_int(value, key: str, *, max_value: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise InvalidRequestError(f"{key} must be an integer") from exc
        if parsed < 0:
            raise InvalidRequestError(f"{key} must be zero or greater")
        if parsed > max_value:
            raise InvalidRequestError(f"{key} must be at most {max_value}")
        return parsed

    @staticmethod
    def _completed_summary(completed: subprocess.CompletedProcess[str]) -> dict:
        return {
            "returncode": completed.returncode,
            "stdout": completed.stdout.strip(),
            "stderr": completed.stderr.strip(),
        }
