# labelprintservice

Flask microservice for a locally attached Brother P-Touch printer. The service exposes a small HTTP API, keeps USB and process management behind the local `ptouch-print` binary, and renders Code 128 labels in Python before printing.

## API

- `GET /printer/info`
- `POST /print/code128`
- `POST /print/image`

## What It Does

- Returns detected printer and tape information from `ptouch-print --info`
- Renders Code 128-B labels to temporary PNG files, then prints them
- Accepts uploaded or base64-encoded images, normalizes them to a 2-color PNG, then prints them
- Serializes printer access with a process-local lock and exposes basic busy-state information

## Repository Layout

- `app.py`: Flask entrypoint
- `service/`: application code for configuration, barcode rendering, and printer interaction
- `tests/`: API and service tests
- `ptouch-print/`: vendored printer CLI source plus label-generation helpers used by this service

The `ptouch-print/README` and `ptouch-print/labels/README.md` files are still relevant, but only for that bundled component:

- `ptouch-print/README`: upstream build and project notes for the native printer CLI
- `ptouch-print/labels/README.md`: helper usage for generating barcode PNGs directly from the bundled scripts

They should stay component-local rather than duplicating that material at the repo root.

## Requirements

1. Python 3.10+
2. A built `ptouch-print` binary
3. USB permissions that allow the service user to access the printer

Build `ptouch-print` first:

```bash
cd ptouch-print
./compile.sh
```

Install Python dependencies:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
```

Run the service:

```bash
flask --app app run --host 0.0.0.0 --port 18763
```

Or with Gunicorn:

```bash
gunicorn --config gunicorn.conf.py app:app
```

Override the listen address or port with environment variables:

```bash
HOST=127.0.0.1 PORT=18763 gunicorn --config gunicorn.conf.py app:app
```

## Configuration

- `PTOUCH_PRINT_BIN`: defaults to `ptouch-print/build-local/ptouch-print` if present, otherwise `ptouch-print/build/ptouch-print`
- `HOST`: defaults to `0.0.0.0`
- `PORT`: defaults to `18763`
- `PRINTER_COMMAND_TIMEOUT_SEC`: defaults to `30`
- `PRINTER_WAIT_TIMEOUT_SEC`: defaults to `5`
- `PRINTER_INFO_TIMEOUT_SEC`: defaults to `10`
- `PRINTER_POST_COMMAND_DELAY_SEC`: defaults to `2.0`
- `PRINTER_INFO_CACHE_TTL_SEC`: defaults to `15.0`
- `MAX_UPLOAD_BYTES`: defaults to `1500000`
- `MAX_IMAGE_DIMENSION_PX`: defaults to `4096`
- `LABELPRINT_TEMP_DIR`: optional temp directory for generated PNG files

## API Details

### `GET /printer/info`

```bash
curl http://127.0.0.1:18763/printer/info
```

Example response:

```json
{
  "model": "PT-P700",
  "loaded_tape": {
    "width_mm": 12,
    "width_px": 76,
    "length": {
      "mode": "continuous",
      "length_mm": null,
      "length_px": null,
      "note": "Continuous tape: no fixed label length detected by ptouch-print.",
      "inferred": true
    }
  },
  "supported_tape_sizes": [
    {"width_mm": 4, "width_px": 24},
    {"width_mm": 6, "width_px": 32},
    {"width_mm": 9, "width_px": 52},
    {"width_mm": 12, "width_px": 76},
    {"width_mm": 18, "width_px": 120},
    {"width_mm": 21, "width_px": 124},
    {"width_mm": 24, "width_px": 128}
  ],
  "raw": {
    "stdout": "printer has 180 dpi, maximum printing width is 128 px\nmaximum printing width for this tape is 76px\nmedia width = 12 mm\n...",
    "stderr": "PT-P700 found on USB bus 1, device 11"
  }
}
```

Notes:

- `supported_tape_sizes` is filtered to the widths that fit the detected printer
- `loaded_tape.width_mm` is the currently detected tape width
- `loaded_tape.width_px` is the printable width in pixels for the loaded tape
- `loaded_tape.length.mode = "continuous"` means no fixed label length was detected

### `POST /print/code128`

```bash
curl -X POST http://127.0.0.1:18763/print/code128 \
  -H 'Content-Type: application/json' \
  -d '{
    "text": "ABC-12345",
    "caption": "ABC-12345 - BIN A3",
    "module_width": 2,
    "height": 76
  }'
```

Notes:

- `text` is required and must fit Code 128-B ASCII range `32-126`
- `caption` is optional and defaults to `text`
- Supported tuning fields are `module_width`, `height`, `quiet_zone`, `text_scale`, and `vertical_padding`
- Caption rendering is limited by the bundled generator to `A-Z`, `0-9`, space, and `+ & - . / : _`

### `POST /print/image`

Multipart upload:

```bash
curl -X POST http://127.0.0.1:18763/print/image \
  -F 'image=@/path/to/label.png'
```

JSON base64 upload:

```bash
curl -X POST http://127.0.0.1:18763/print/image \
  -H 'Content-Type: application/json' \
  -d '{"image_base64":"<base64-png-or-jpeg>"}'
```

The service converts the uploaded image to a 2-color palette PNG before printing. It validates the image against the detected tape width and, when available, fixed tape length.

## Testing

```bash
python3 -m unittest discover -s tests
```

## Docker

Build the image:

```bash
docker build -t labelprintservice:latest .
```

Run it with USB device access so `libusb` inside the container can reach the printer:

```bash
docker run --rm \
  -e HOST=0.0.0.0 \
  -p 18763:18763 \
  --device /dev/bus/usb \
  labelprintservice:latest
```

If your host enforces stricter device or cgroup rules, add equivalent USB permissions or broader device access. The container serves the app with Gunicorn on port `18763`.

## Integration Notes

This service is intended to be the local boundary on the printer host. A separate InvenTree machine-driver shim can issue HTTP requests to these endpoints and stay decoupled from USB access and `ptouch-print` process management.
