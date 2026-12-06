"""Tests for the combined Agent 1 -> Agent 2 runner (`src/run_all.py`)."""

import json

from src import run_all


def test_run_all_chains_agent1_then_agent2_json(monkeypatch, capsys) -> None:
    calls: list[tuple[str, list[str]]] = []

    def _fake_a1(argv):
        calls.append(("a1", list(argv)))
        print(json.dumps({"scan": {"videos_downloaded": 2}}))
        return 0

    def _fake_a2(argv):
        calls.append(("a2", list(argv)))
        print(json.dumps({"edited_count": 2}))
        return 0

    monkeypatch.setattr(run_all.agent1_cli, "main", _fake_a1)
    monkeypatch.setattr(run_all.agent2_cli, "main", _fake_a2)

    rc = run_all.main(["--max-downloads", "5", "--json"])
    assert rc == 0
    assert calls[0] == ("a1", ["run", "--limit-kols", "5", "--max-downloads", "5", "--json"])
    assert calls[1] == ("a2", ["run", "--json"])
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["agent1"]["scan"]["videos_downloaded"] == 2
    assert parsed["agent2"]["edited_count"] == 2


def test_run_all_stops_before_agent2_when_agent1_fails_or_hits_captcha(monkeypatch) -> None:
    calls: list[str] = []

    def _fake_a1(argv):
        calls.append("a1")
        return 2

    def _fake_a2(argv):
        calls.append("a2")
        return 0

    monkeypatch.setattr(run_all.agent1_cli, "main", _fake_a1)
    monkeypatch.setattr(run_all.agent2_cli, "main", _fake_a2)

    rc = run_all.main([])
    assert rc == 2
    assert calls == ["a1"]
