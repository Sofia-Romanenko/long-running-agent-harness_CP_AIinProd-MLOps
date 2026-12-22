"""Reproduction helpers preserve prior measurements and isolate configuration."""
import json

import pytest

from scripts import experiment_io


def test_simulation_configuration_is_explicit(monkeypatch):
    monkeypatch.setenv("HARNESS_LLM", "anthropic")
    monkeypatch.setenv("HARNESS_DEFAULT_TOKEN_BUDGET", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "example-not-a-real-key")
    env = experiment_io.experiment_env({"HARNESS_LLM": "sim"})
    assert env["HARNESS_LLM"] == "sim"
    assert env["HARNESS_DEFAULT_TOKEN_BUDGET"] == 40000
    assert "ANTHROPIC_API_KEY" not in env
    assert "HARNESS_DB_PATH" not in env  # Stack controls its own isolated database


def test_output_refuses_overwrite(tmp_path):
    p = experiment_io.output_path(tmp_path, "part1.json")
    experiment_io.write_result(p, {"complete": True})
    assert json.loads(p.read_text()) == {"complete": True}
    with pytest.raises(SystemExit, match="Results already exist"):
        experiment_io.output_path(tmp_path, "part1.json")
    with pytest.raises(FileExistsError):
        experiment_io.write_result(p, {"complete": False})
    assert json.loads(p.read_text()) == {"complete": True}
    assert sorted(x.name for x in tmp_path.iterdir()) == ["part1.json"]


def test_metadata_does_not_capture_secrets(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "example-not-a-real-key")
    metadata = experiment_io.environment()
    assert metadata["python"]
    assert metadata["revision"]
    assert "example-not-a-real-key" not in json.dumps(metadata)
