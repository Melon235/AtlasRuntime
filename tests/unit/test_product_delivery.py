"""WP3 safe presets and public package-facing assets; no Provider or Sandbox."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from atlasos.app.cli import app


@pytest.mark.parametrize("preset,readonly", [("preview", True), ("local", False)])
def test_demo_preset_uses_loopback_offline_paths(tmp_path: Path, monkeypatch, preset, readonly):
    import uvicorn

    captured = []

    def serve(instance, **options):
        captured.append(options)
        service = instance.state.service
        assert service.provider == "deterministic"
        assert service.sandbox_enabled is False
        with TestClient(instance, base_url="http://127.0.0.1", client=("127.0.0.1", 123)) as client:
            assert client.get("/workbench").status_code == 200
            assert client.get("/workbench/assets/product-ui.js").status_code == 200
            cases = client.get("/api/workbench/v1/observe/runs").json()["items"]
            assert {c["mode"] for c in cases} == {
                "static_dag",
                "planned_dag",
                "main_direct",
                "main_dynamic",
            }
            mcp = client.get("/api/workbench/v1/mcp").json()
            assert mcp["read_only"] is readonly
            assert bool(mcp["profiles"]) is not readonly
            if readonly:
                assert client.post("/api/workbench/v1/runs", json={}).status_code == 403
            guide = client.get("/api/workbench/v1/observe/guide").json()
            assert guide["en"]["intro"]
            assert all(mode["en"]["entryNote"] and mode["example"] for mode in guide["modes"])

    monkeypatch.setattr(uvicorn, "run", serve)
    args = ["workbench", "--runs-root", str(tmp_path)]
    if preset != "preview":
        args.insert(1, preset)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, (result.output, result.exception)
    assert captured == [{"host": "127.0.0.1", "port": 8000, "log_level": "info"}]


def test_demo_cannot_enable_real_provider_or_remote_host():
    help_result = CliRunner().invoke(app, ["--help"])
    assert help_result.exit_code == 0
    assert "workbench" in help_result.output
    assert "demo" not in help_result.output.lower()
    assert CliRunner().invoke(app, ["demo"]).exit_code == 2
    for args in (
        ["workbench", "real"],
        ["workbench", "--provider", "deepseek"],
        ["workbench", "--host", "0.0.0.0"],
    ):
        assert CliRunner().invoke(app, args).exit_code == 2
