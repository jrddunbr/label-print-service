from __future__ import annotations

from flask import Flask, jsonify, request

from .config import ServiceConfig
from .printer_service import (
    InvalidRequestError,
    PrinterCommandError,
    PrinterService,
)


def create_app(config: ServiceConfig | None = None) -> Flask:
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False

    service_config = config or ServiceConfig.from_env()
    printer_service = PrinterService(service_config)
    app.extensions["printer_service"] = printer_service

    @app.get("/printer/info")
    def printer_info():
        return jsonify(printer_service.get_printer_info())

    @app.post("/print/code128")
    def print_code128():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise InvalidRequestError("request body must be a JSON object")
        result = printer_service.print_code128(payload)
        return jsonify(result), 202

    @app.post("/print/image")
    def print_image():
        result = printer_service.print_image(request)
        return jsonify(result), 202

    @app.errorhandler(InvalidRequestError)
    def handle_invalid_request(exc: InvalidRequestError):
        return jsonify({"error": str(exc)}), 400

    @app.errorhandler(FileNotFoundError)
    def handle_missing_binary(exc: FileNotFoundError):
        return jsonify({"error": str(exc)}), 500

    @app.errorhandler(PrinterCommandError)
    def handle_printer_error(exc: PrinterCommandError):
        return (
            jsonify(
                {
                    "error": str(exc),
                    "command": exc.command,
                    "stdout": exc.stdout,
                    "stderr": exc.stderr,
                    "returncode": exc.returncode,
                }
            ),
            502,
        )

    return app
