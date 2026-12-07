"""Exercise an installed wheel's two CLI presets from outside the source checkout.

Run with the independent environment's Python -I. Only loopback HTTP and owned local MCP.
No private evidence roots, tests fixtures, shared .pth, Provider or Sandbox are needed.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import atlasos


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    package = Path(atlasos.__file__).resolve()
    assert package.is_relative_to(Path(sys.prefix)), "must import the independently installed wheel"
    results = []
    for preset in ("preview", "local"):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        command = [
            sys.executable,
            "-I",
            "-m",
            "atlasos.app.cli",
            "workbench",
            preset,
            "--port",
            str(port),
            "--runs-root",
            str(root / preset),
        ]
        log = (root / f"{preset}.log").open("wb")
        process = subprocess.Popen(command, cwd=root, stdout=log, stderr=log)
        runs = []

        def request(path, body=None, origin=origin) -> tuple[int, dict[str, Any]]:
            # Heterogeneous JSON API boundary; each assertion below checks the fields it uses.
            encoded = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(
                origin + path, encoded, {"Content-Type": "application/json"}
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as response:
                    raw = response.read()
                    # Assets only need an HTTP status. API responses used here are objects.
                    value = json.loads(raw) if raw[:1] == b"{" else {}
                    assert isinstance(value, dict)
                    return response.status, value
            except urllib.error.HTTPError as error:
                return error.code, {"http_error": error.read().decode("utf-8", errors="replace")}

        def until(read, process=process):
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise AssertionError("server exited early; inspect saved log")
                try:
                    value = read()
                    if value:
                        return value
                except (urllib.error.URLError, ConnectionError):
                    pass
                time.sleep(0.05)
            raise AssertionError("local product timeout")

        try:
            until(lambda: request("/workbench")[0] == 200)
            cases = request("/api/workbench/v1/observe/runs")[1]["items"]
            assert len(cases) >= 4
            for asset in ("product-ui.js", "observability.js", "tool-governance.js"):
                assert request("/workbench/assets/" + asset)[0] == 200
            guide = request("/api/workbench/v1/observe/guide")[1]
            assert len(guide["modes"]) == 4 and guide["en"]["intro"]
            if preset == "preview":
                assert request("/api/workbench/v1/runs", {})[0] == 403
                assert request("/api/workbench/v1/mcp")[1]["profiles"] == []
            else:
                for decision in ("APPROVED", "REJECTED"):
                    status, started = request(
                        "/api/workbench/v1/runs",
                        {
                            "goal": "Portable local MCP demonstration",
                            "mode": "main_direct",
                            "task_type": "mcp",
                            "profile_id": "local-tools",
                            "scenario": "write",
                            "value": "portable demo value",
                        },
                    )
                    assert status == 202
                    run = started["run_id"]
                    runs.append(run)
                    url = "/api/workbench/v1/runs/" + run

                    def state(wanted, url=url):
                        detail = request(url)[1]
                        return detail if detail["state"]["run"]["status"] in wanted else None

                    held = until(lambda: state({"waiting_approval", "failed"}))
                    assert held["state"]["run"]["status"] == "waiting_approval"
                    approval = held["state"]["governance"]["approvals"][0]
                    assert approval["review"]["value"] == "portable demo value"
                    writes = root / preset / run / "local-mcp-state" / "writes.jsonl"
                    assert not writes.exists()
                    assert (
                        request(
                            url + "/approvals/" + approval["approval_id"],
                            {
                                "decision": decision,
                                "expected_version": approval["version"],
                            },
                        )[0]
                        == 200
                    )
                    final = until(lambda: state({"completed", "failed"}))
                    expected = "completed" if decision == "APPROVED" else "failed"
                    assert final["state"]["run"]["status"] == expected
                    if decision == "APPROVED":
                        assert len(writes.read_text().splitlines()) == 1
                    else:
                        assert not writes.exists()
                    assert final["state"]["governance"]["events"][-1]["kind"] == "mcp_closed"
            results.append(
                {
                    "preset": preset,
                    "status": "passed",
                    "command": command,
                    "cases": len(cases),
                    "run_ids": runs,
                }
            )
        finally:
            # Ask the owning Workbench to cancel any incomplete test run before exiting.
            for run in runs:
                try:
                    url = "/api/workbench/v1/runs/" + run
                    if request(url)[1]["state"]["run"]["status"] not in {"completed", "failed"}:
                        request(url + "/cancel", {})
                        time.sleep(0.5)
                except (OSError, ValueError):
                    pass
            process.terminate()
            process.wait(timeout=10)
            log.close()
    result = {
        "status": "passed",
        "platform": platform.platform(),
        "python": sys.version,
        "atlasos_import": str(package),
        "prefix": sys.prefix,
        "checks": results,
        "versions": {n: importlib.metadata.version(n) for n in ("atlasos", "mcp", "anycode-py")},
        "log_sha256": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.glob("*.log")
        },
        "real_provider_requests": 0,
        "real_sandbox_operations": 0,
    }
    (root / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("Independent installed wheel: preview + MCP approve/reject passed")


if __name__ == "__main__":
    main()
