from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
HLS = APP / "downloaders" / "hls_fallbacks.py"
BROWSER = APP / "downloaders" / "browser_hls_capture.py"
PROXY = APP / "downloaders" / "http_toolkit_proxy_capture.py"
RUNTIME = APP / "http_toolkit_capture_runtime.py"
NODE_HELPER = APP / "downloaders" / "http_toolkit_proxy_helper.js"
WORKER = APP / "worker_run.py"


def require(value: bool, message: str) -> None:
    if not value:
        raise AssertionError(message)


def _extract_function(path: Path, name: str):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    node = next(
        (item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == name),
        None,
    )
    require(node is not None, f"Missing {name} in {path.name}.")
    module = ast.Module(body=[node], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace: dict[str, object] = {}
    exec(compile(module, str(path), "exec"), namespace)
    return namespace[name]


def main() -> int:
    for path in (HLS, BROWSER, PROXY, RUNTIME, WORKER):
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    output_args = _extract_function(HLS, "_hls_mp4_copy_output_args")("output.mp4")
    require("-sn" in output_args, "MP4 HLS output does not disable subtitle streams.")
    require("-dn" in output_args, "MP4 HLS output does not disable data/timed-ID3 streams.")
    require(output_args[-1] == "output.mp4", "MP4 output path is not final ffmpeg argument.")
    require("-map 0" not in " ".join(output_args), "Unsafe blanket '-map 0' remains in HLS MP4 output.")

    browser_text = BROWSER.read_text(encoding="utf-8")
    hls_text = HLS.read_text(encoding="utf-8")
    proxy_text = PROXY.read_text(encoding="utf-8")
    helper_text = NODE_HELPER.read_text(encoding="utf-8")
    worker_text = WORKER.read_text(encoding="utf-8")

    require("capture_browser_hls_via_mockttp" in browser_text, "Mockttp capture wrapper missing.")
    require(
        "cmd.extend(_hls_mp4_copy_output_args(temp_path))" in browser_text,
        "Browser-captured HLS does not use safe MP4 stream selection.",
    )
    require(
        "cmd.extend(_hls_mp4_copy_output_args(out_path))" in hls_text,
        "Encoded HLS fallback does not use safe MP4 stream selection.",
    )
    require(
        "_playwright_cookies_from_header" in proxy_text and "SimpleCookie" in proxy_text,
        "Proxy capture does not use URL-filtered Playwright cookie conversion.",
    )
    require(
        "_playwright_cookies_from_jar" in proxy_text and "_merge_capture_cookies" in proxy_text,
        "Proxy capture does not safely import the full RBD browser cookie jar.",
    )
    require("_all_browser_cookies" not in proxy_text, "Old unsafe bulk CookieJar conversion is still active.")
    require('proxy": {"server"' in proxy_text, "Chromium proxy wiring missing.")
    require("mockttp.generateCACertificate" in helper_text, "Mockttp CA generation missing.")
    require("res.body.getText()" in helper_text, "Response body inspection missing.")
    require("msg.streamId" in helper_text, "WebSocket stream correlation missing.")
    require(
        "found a playable manifest" in worker_text and "MP4 assembly failed" in worker_text,
        "Worker does not distinguish discovery from assembly failure.",
    )

    if os.name == "nt":
        sys.path.insert(0, str(APP))
        from http_toolkit_capture_runtime import runtime_paths

        node_exe, _packages, node_modules = runtime_paths()
        require(node_exe.is_file(), f"Portable Node runtime missing: {node_exe}")
        require((node_modules / "mockttp" / "package.json").is_file(), "Mockttp package missing.")

        result = subprocess.run(
            [str(node_exe), "--check", str(NODE_HELPER)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        require(result.returncode == 0, f"Node helper syntax error: {result.stdout}")

    print("HTTP Toolkit/Mockttp capture v3.1 smoke test: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
