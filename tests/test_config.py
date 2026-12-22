from harness import config


def test_env_file_fills_gaps_only(tmp_path, monkeypatch):
    env = {"HARNESS_POLICY": "fifo"}
    monkeypatch.setattr(config.os, "environ", env)
    f = tmp_path / ".env"
    f.write_text('# comment=1\n\nHARNESS_POLICY=fair\nHARNESS_LLM = "sim"\nANTHROPIC_API_KEY=\n', encoding="utf-8-sig")
    config.load_env_file(str(f))
    config.load_env_file(str(tmp_path / "missing"))
    assert env == {"HARNESS_POLICY": "fifo", "HARNESS_LLM": "sim"}
