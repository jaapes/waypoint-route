import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from waypoint_route.config import Settings, default_config_path, load_settings, set_setting
from waypoint_route.errors import ExitCode


def cfg_path() -> Path:
    return Path(os.environ["WAYPOINT_ROUTE_CONFIG"])


def test_defaults():
    s = load_settings(cfg_path())
    assert s == Settings()
    assert (s.max_stops, s.request_timeout_s, s.retries, s.retry_backoff_s, s.region) == (10, 30.0, 1, 2.0, "na")
    assert (s.place_id_max_len, s.places_timeout_s) == (512, 10.0)


def test_config_set_writes_and_logs_who_and_when(run_cli):
    r = run_cli(["config", "set", "retries", "3", "--by", "ops-bot"])
    assert r.code == 0, r.err
    assert json.loads(cfg_path().read_text())["retries"] == 3
    r = run_cli(["config", "set", "retries", "2", "--by", "maintainer"])
    lines = (cfg_path().parent / "config-changes.jsonl").read_text().splitlines()
    assert len(lines) == 2
    first, second = map(json.loads, lines)
    assert first["key"] == "retries" and first["old"] == 1 and first["new"] == 3 and first["by"] == "ops-bot"
    assert second["old"] == 3 and second["new"] == 2 and second["by"] == "maintainer"
    ts = datetime.fromisoformat(second["timestamp"].replace("Z", "+00:00"))
    assert ts.tzinfo is not None and ts.utcoffset().total_seconds() == 0
    assert abs((datetime.now(UTC) - ts).total_seconds()) < 60

    r = run_cli(["config", "log"])
    assert r.out.splitlines() == lines


def test_set_fixed_timestamp(tmp_path):
    rec = set_setting(tmp_path / "c.json", "region", "eu", "tester", now=datetime(2000, 1, 1, tzinfo=UTC))
    assert rec["timestamp"] == "2000-01-01T00:00:00Z"


def test_config_set_requires_by(run_cli):
    assert run_cli(["config", "set", "retries", "3"]).code == ExitCode.USAGE
    assert run_cli(["config", "set", "retries", "3", "--by", "  "]).code == ExitCode.USAGE
    assert not cfg_path().exists()


def test_config_set_validates(run_cli):
    assert run_cli(["config", "set", "nope", "3", "--by", "x"]).code == ExitCode.USAGE
    assert run_cli(["config", "set", "retries", "-1", "--by", "x"]).code == ExitCode.USAGE
    assert run_cli(["config", "set", "retries", "1.5", "--by", "x"]).code == ExitCode.USAGE
    assert run_cli(["config", "set", "region", "moon", "--by", "x"]).code == ExitCode.USAGE
    assert run_cli(["config", "set", "place_id_min_len", "600", "--by", "x"]).code == ExitCode.USAGE
    assert not cfg_path().exists()


def test_config_show(run_cli):
    run_cli(["config", "set", "max_stops", "5", "--by", "x"])
    r = run_cli(["config", "show"])
    out = json.loads(r.out)
    assert out["settings"]["max_stops"] == 5
    assert out["config_path"] == str(cfg_path())


def test_config_file_used_by_send(run_cli, key_file, token_file):
    run_cli(["config", "set", "max_stops", "1", "--by", "x"])
    r = run_cli(["--dry-run", "--key-file", str(key_file), "--token-file", str(token_file), "--vin", "TESTV1NFAKE000001", "FAKE_PLACE_A", "FAKE_PLACE_B"])
    assert r.code == ExitCode.USAGE
    r = run_cli(["--dry-run", "--max-stops", "2", "--key-file", str(key_file), "--token-file", str(token_file), "--vin", "TESTV1NFAKE000001", "FAKE_PLACE_A", "FAKE_PLACE_B"])
    assert r.code == 0, r.err


def test_invalid_config_file_is_config_error(run_cli, key_file, token_file):
    cfg_path().parent.mkdir(parents=True)
    cfg_path().write_text('{"retries": "many"}')
    r = run_cli(["--dry-run", "--key-file", str(key_file), "--token-file", str(token_file), "--vin", "TESTV1NFAKE000001", "FAKE_PLACE_A"])
    assert r.code == ExitCode.CONFIG


def test_config_path_resolution(monkeypatch, tmp_path):
    assert default_config_path("/x/y.json") == Path("/x/y.json")
    monkeypatch.delenv("WAYPOINT_ROUTE_CONFIG")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert default_config_path() == tmp_path / "waypoint-route" / "config.json"


def test_help_lists_exit_codes(run_cli):
    r = run_cli(["--help"])
    assert r.code == 0
    assert "exit codes" in r.out and "rate limited (429)" in r.out
    r = run_cli(["send", "--help"])
    assert r.code == 0
    assert "--token-stdin" in r.out and "payment required (402)" in r.out
    assert "--token " not in r.out


def test_module_help_subprocess():
    src = str(Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "PYTHONPATH": src}
    p = subprocess.run([sys.executable, "-m", "waypoint_route", "--help"], capture_output=True, text=True, env=env)
    assert p.returncode == 0
    assert "waypoint-route" in p.stdout
