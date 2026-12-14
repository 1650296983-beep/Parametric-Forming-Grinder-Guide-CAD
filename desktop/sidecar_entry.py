"""PyInstaller/Tauri entry point for the localhost-only FastAPI sidecar."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import sys
import traceback

from desktop.runtime_paths import (
    append_bounded_log,
    atomic_write_text,
    clear_runtime_temp,
    get_runtime_paths,
)
from desktop.version import APP_VERSION


def _serve(port: int, status_file: Path | None) -> int:
    os.environ.setdefault("CAD_DESKTOP_MODE", "1")
    runtime = get_runtime_paths()
    try:
        clear_runtime_temp(runtime)
    except OSError:
        pass
    os.environ["CAD_APP_DATA_ROOT"] = str(runtime.app_data_root)
    os.environ["MPLCONFIGDIR"] = str(runtime.temp / "matplotlib")
    Path(os.environ["MPLCONFIGDIR"]).mkdir(parents=True, exist_ok=True)

    import uvicorn
    from src.web_api import app

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(128)
        selected_port = int(listener.getsockname()[1])
        payload = {
            "event": "sidecar_listening",
            "host": "127.0.0.1",
            "port": selected_port,
            "version": APP_VERSION,
        }
        if status_file is not None:
            atomic_write_text(status_file, json.dumps(payload, ensure_ascii=True))
        if sys.stdout is not None:
            print(json.dumps(payload, ensure_ascii=True), flush=True)
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=selected_port,
            loop="asyncio",
            http="h11",
            ws="none",
            lifespan="on",
            log_level="warning",
            access_log=False,
            server_header=False,
        )
        server = uvicorn.Server(config)
        app.state.request_desktop_shutdown = lambda: setattr(server, "should_exit", True)
        server.run(sockets=[listener])
    finally:
        try:
            listener.close()
        except OSError:
            pass
        if status_file is not None:
            try:
                status_file.unlink(missing_ok=True)
            except OSError:
                pass
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "generate-machine":
        # Captured streams on English Windows default to cp1252 even in a
        # windowed executable. Chinese task paths must not crash a completed job.
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        # Frozen child-process dispatch for the existing isolated generator.
        from src.generate_machine import ReleaseValidationError, main as generate_machine_main
        from src.block_geometry import BlockReliefGeometryError

        sys.argv = [sys.argv[0], *sys.argv[2:]]
        try:
            return generate_machine_main()
        except (ReleaseValidationError, BlockReliefGeometryError) as error:
            if sys.stderr is not None:
                print(str(error), file=sys.stderr)
            return 1
        except Exception as error:
            # Never re-raise into the windowed PyInstaller bootloader, which
            # would block the worker behind a modal Win32 MessageBoxW dialog.
            timestamp = datetime.now(tz=timezone.utc).isoformat()
            details = f"[{timestamp}] {traceback.format_exc()}\n"
            try:
                error_log = get_runtime_paths().logs / "generator_error.log"
                append_bounded_log(error_log, details)
            except OSError:
                pass
            if sys.stderr is not None:
                print(
                    f"生成进程发生未预期异常（{type(error).__name__}）：{error}",
                    file=sys.stderr,
                )
            return 1

    parser = argparse.ArgumentParser(description="Forming Grinder CAD localhost sidecar")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--status-file", type=Path)
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args()
    if args.version:
        print(APP_VERSION)
        return 0
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    return _serve(args.port, args.status_file)


if __name__ == "__main__":
    raise SystemExit(main())
