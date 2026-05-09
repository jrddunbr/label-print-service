from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _load_generator_module():
    module_path = (
        Path(__file__).resolve().parent.parent
        / "ptouch-print"
        / "labels"
        / "generate_code128.py"
    )
    spec = importlib.util.spec_from_file_location("ptouch_generate_code128", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"unable to load barcode generator from {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render_code128_png(
    output_path: Path,
    data: str,
    caption: str | None = None,
    module_width: int = 2,
    height: int = 76,
    quiet_zone: int = 10,
    text_scale: int = 1,
    vertical_padding: int = 3,
) -> tuple[int, int]:
    generator = _load_generator_module()
    width, png_height, rows = generator.render_label_bits(
        data,
        caption=caption,
        module_width=module_width,
        tape_height=height,
        quiet_zone_modules=quiet_zone,
        text_scale=text_scale,
        vertical_padding=vertical_padding,
    )
    generator.write_png(output_path, width, png_height, rows)
    return width, png_height
