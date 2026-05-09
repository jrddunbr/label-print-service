from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ServiceConfig:
    ptouch_print_bin: str
    printer_command_timeout_sec: int = 30
    printer_wait_timeout_sec: int = 5
    printer_info_timeout_sec: int = 10
    printer_post_command_delay_sec: float = 2.0
    printer_info_cache_ttl_sec: float = 15.0
    max_upload_bytes: int = 1_500_000
    max_image_dimension_px: int = 4096
    temp_dir: str | None = None

    @classmethod
    def from_env(cls) -> "ServiceConfig":
        repo_root = Path(__file__).resolve().parent.parent
        build_local_bin = repo_root / "ptouch-print" / "build-local" / "ptouch-print"
        build_bin = repo_root / "ptouch-print" / "build" / "ptouch-print"
        default_bin = build_local_bin if build_local_bin.is_file() else build_bin
        return cls(
            ptouch_print_bin=os.getenv("PTOUCH_PRINT_BIN", str(default_bin)),
            printer_command_timeout_sec=int(os.getenv("PRINTER_COMMAND_TIMEOUT_SEC", "30")),
            printer_wait_timeout_sec=int(os.getenv("PRINTER_WAIT_TIMEOUT_SEC", "5")),
            printer_info_timeout_sec=int(os.getenv("PRINTER_INFO_TIMEOUT_SEC", "10")),
            printer_post_command_delay_sec=float(os.getenv("PRINTER_POST_COMMAND_DELAY_SEC", "2.0")),
            printer_info_cache_ttl_sec=float(os.getenv("PRINTER_INFO_CACHE_TTL_SEC", "15.0")),
            max_upload_bytes=int(os.getenv("MAX_UPLOAD_BYTES", "1500000")),
            max_image_dimension_px=int(os.getenv("MAX_IMAGE_DIMENSION_PX", "4096")),
            temp_dir=os.getenv("LABELPRINT_TEMP_DIR"),
        )
