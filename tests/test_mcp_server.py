import asyncio
import json
import os
from pathlib import Path
import shutil
import sys

import polars as pl
import pytest

from mud import canary, mcp_server
from mud.storage import read_json


@pytest.fixture
def workspace(workdir, monkeypatch):
    root = workdir / "output"
    monkeypatch.setattr(mcp_server, "WORK_DIR", root)
    monkeypatch.delenv("MUD_MCP_MAX_ROWS", raising=False)
    monkeypatch.setenv("MUD_HMAC_KEY", "temporary-mcp-test-key")
    monkeypatch.delenv("MUD_CANARY_DOMAIN", raising=False)
    return root


@pytest.mark.parametrize("path", ["../outside", "out/../inside", "/outside", r"C:\outside",
                                  "C:outside", r"\\host\shared", "out/.. /outside", "out/file:stream"])
def test_rejects_nonlocal_paths(workspace, path):
    assert "상대 경로" in mcp_server.generate_records(51, output_dir=path)["error"]
    assert not workspace.exists()


def test_rejects_symlink_in_output_path(workspace):
    workspace.mkdir()
    outside = workspace.parent / "outside"
    outside.mkdir()
    try:
        (workspace / "link").symlink_to(outside, target_is_directory=True)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"시험 환경에서 심볼릭 링크를 만들 수 없습니다. {type(error).__name__}")
    assert "링크" in mcp_server.generate_records(51, output_dir="link/nested")["error"]
    assert list(outside.iterdir()) == []


def test_rejects_linked_placement_manifest(workspace):
    workspace.mkdir()
    outside = workspace.parent / "placements.json"
    outside.write_text('["lab"]', encoding="utf-8")
    os.link(outside, workspace / "sample.placements.json")
    result = mcp_server.check_profile("plant_sensors", "sample.parquet")
    assert "링크" in result["error"]


def test_generation_limit_covers_defaults_and_decoys(workspace, monkeypatch):
    assert "100,000" in mcp_server.generate_records(100_001)["error"]
    monkeypatch.setenv("MUD_MCP_MAX_ROWS", "6")
    assert "6" in mcp_server.generate_records(7)["error"]
    assert "6" in mcp_server.generate_profile("plant_sensors", "samples")["error"]
    assert "6" in mcp_server.generate_profile("plant_sensors", "samples", rows=5, decoys=2, placement="lab")["error"]
    assert "6" in mcp_server.make_canaries("lab", 7)["error"]
    assert not workspace.exists()


def test_key_is_required_before_using_canary_inputs(workspace, monkeypatch):
    monkeypatch.delenv("MUD_HMAC_KEY")
    missing_key = {"error": "키를 환경변수로 주세요"}
    assert mcp_server.make_canaries("lab") == missing_key
    assert mcp_server.lookup_canary("sample") == missing_key
    assert mcp_server.selftest_canary("lab") == missing_key
    assert mcp_server.generate_profile("plant_sensors", "outside", decoys=1) == missing_key
    assert mcp_server.check_profile("plant_sensors", "../outside.parquet") == missing_key
    assert not workspace.exists()


def test_errors_hide_exception_details(workspace, monkeypatch, capsys):
    key = os.environ["MUD_HMAC_KEY"]

    def fail(*args, **kwargs):
        raise RuntimeError(key)

    monkeypatch.setattr(canary, "make_set", fail)
    assert mcp_server.make_canaries("lab") == {"error": "처리하지 못했습니다. 입력 형식과 파일을 확인하세요."}
    assert key not in repr(capsys.readouterr())


def test_records_return_at_most_fifty_and_keep_mask(workspace):
    inline = mcp_server.generate_records(50, seed=34)
    assert {row['email'].split('@')[1] for row in inline['records']} == {'example.com'}
    assert inline == mcp_server.generate_records(50, seed=34)
    mixed = mcp_server.generate_records(50, seed=34, service_domain='mail.example', public_mail_share=0.2)
    assert sum(row['email'].endswith('@mail.example') for row in mixed['records']) == 40
    assert 'service_domain' in mcp_server.generate_records(1, service_domain='https://mail.example')['error']
    assert len(inline["records"]) == inline["rows"] == 50
    assert all(record["rrn_masked"].endswith("******") for record in inline["records"])
    assert "저장할 폴더" in mcp_server.generate_records(51)["error"]
    assert not workspace.exists()

    saved = mcp_server.generate_records(51, style="marked", output_dir="samples")
    assert saved == {"file": saved["file"], "rows": 51}
    path = workspace / saved["file"]
    assert path.parent == workspace / "samples"
    frame = pl.read_csv(path, infer_schema=False)
    assert frame.height == 51
    assert frame["rrn_masked"].fill_null("").eq("").all()


def test_profile_generation_and_lookup(workspace):
    name = "plant_sensors"
    assert name in mcp_server.list_profiles()["profiles"]
    assert mcp_server.validate_profile(name) == {"valid": True}
    workspace.mkdir()
    shutil.copyfile(mcp_server.PROFILE_DIR / f"{name}.json", workspace / "custom.json")
    assert mcp_server.validate_profile("custom.json") == {"valid": True}
    generated = mcp_server.generate_profile("custom.json", "profiles", rows=8, decoys=2, placement="lab")
    assert generated["rows"] == 10
    assert generated["decoys"] == 2
    result = mcp_server.check_profile(name, generated["file"])
    assert result == {"rows": 10, "matches": [{"row": 9, "placement": "lab"}, {"row": 10, "placement": "lab"}]}
    assert os.environ["MUD_HMAC_KEY"] not in json.dumps([generated, result])


def test_planting_keeps_existing_table(workspace):
    name = "plant_sensors"
    original = mcp_server.generate_profile(name, ".", rows=4)
    table = pl.read_parquet(workspace / original["file"])
    table.write_csv(workspace / "existing.csv")
    result = mcp_server.generate_profile(name, ".", decoys=2, placement="lab", input_file="existing.csv")
    assert result["rows"] == 6
    assert pl.read_parquet(workspace / result["file"]).head(4).equals(table)
    assert pl.read_csv(workspace / "existing.csv").height == 4


def test_canary_generation_lookup_and_selftest(workspace):
    result = mcp_server.make_canaries("lab", 6)
    saved = workspace / result["file"]
    export = read_json(saved)
    assert len(export["records"]) == result["rows"] == 6
    assert all(row["rrn_masked"].endswith("******") for row in export["records"])
    assert not any("memo" in row for row in export["records"])
    assert mcp_server.lookup_canary(export["records"][0]["email"]) == {"matched": True, "placement": "lab"}
    assert mcp_server.lookup_canary("unknown") == {"matched": False}
    score = mcp_server.selftest_canary("lab")
    assert 0 <= score["auc"] <= 1
    assert score["passed"] == (score["auc"] <= 0.6)
    key = os.environ["MUD_HMAC_KEY"]
    assert key not in saved.read_text(encoding="utf-8")
    assert key not in saved.with_name("placement.jsonl").read_text(encoding="utf-8")
    assert not list(workspace.rglob("*.sqlite3"))


def test_stdio_initialize_and_list_tools(workspace, monkeypatch):
    pytest.importorskip("mcp.server", exc_type=ImportError)
    monkeypatch.setenv("MUD_MCP_DIR", str(workspace))
    monkeypatch.delenv("MUD_HMAC_KEY")

    async def exchange():
        server = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "mud.mcp_server", cwd=Path(__file__).resolve().parents[1],
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )

        async def send(method, request_id=None, params=None):
            message = {"jsonrpc": "2.0", "method": method}
            if request_id is not None:
                message["id"] = request_id
            if params is not None:
                message["params"] = params
            server.stdin.write(json.dumps(message).encode() + b"\n")
            await server.stdin.drain()
            if request_id is not None:
                response = json.loads(await server.stdout.readline())
                assert response["id"] == request_id
                return response["result"]

        try:
            initialized = await send("initialize", 1, {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "project-mud-test", "version": "1"},
            })
            assert initialized["serverInfo"]["name"] == "Project MUD"
            await send("notifications/initialized")
            tools = (await send("tools/list", 2))["tools"]
            assert {tool["name"] for tool in tools} == {tool.__name__ for tool in mcp_server.TOOLS}
            assert all(mcp_server.USE_CONDITIONS in tool["description"] for tool in tools)
        finally:
            if server.returncode is None:
                server.kill()
            await server.wait()

    asyncio.run(asyncio.wait_for(exchange(), timeout=20))
