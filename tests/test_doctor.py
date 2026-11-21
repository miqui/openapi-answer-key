"""`answer-key doctor`: the recommendation for each kind of machine. No network, no real tools."""

import pytest

from answer_key import doctor

SECRET = "sk-or-v1-do-not-print-me"
VERSIONS = {"uv": "uv 0.12.12", "node": "v24.16.0", "node_modules/.bin/openlint": "1.3.0"}


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """A machine with a working toolchain, no credentials and no recordings. Tests change one thing each."""
    state = {"versions": dict(VERSIONS), "network": (True, True)}
    monkeypatch.setattr(doctor, "load_dotenv", lambda: None)
    monkeypatch.setattr(doctor, "_version", lambda command: state["versions"].get(command[0]))
    monkeypatch.setattr(doctor, "_openrouter", lambda jev_model: state["network"])
    monkeypatch.setattr(doctor, "RECORDINGS", (str(tmp_path / "good.json"), str(tmp_path / "weak.json")))
    for name in ("OPENROUTER_API_KEY", "AGENT_MODEL", "JEV_MODEL"):
        monkeypatch.delenv(name, raising=False)
    state["tmp"] = tmp_path
    return state


def with_recordings(machine):
    for name in ("good.json", "weak.json"):
        (machine["tmp"] / name).write_text("{}")


def test_key_model_and_network_mean_live(machine, monkeypatch, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)
    monkeypatch.setenv("AGENT_MODEL", "vendor/some-model")
    assert doctor.run() == 0
    out = capsys.readouterr().out
    assert "Ready for a LIVE run:   make demo-good   and   make demo-weak" in out
    assert "ok    OPENROUTER_API_KEY  set" in out
    assert "vendor/some-model" in out
    assert SECRET not in out  # only whether it is set, never its value


def test_no_key_but_recordings_means_replay(machine, capsys):
    with_recordings(machine)
    assert doctor.run() == 0
    out = capsys.readouterr().out
    assert "warn  OPENROUTER_API_KEY  not set" in out
    assert "Use REPLAY mode:   make replay" in out


def test_key_without_network_means_replay(machine, monkeypatch, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)
    monkeypatch.setenv("AGENT_MODEL", "vendor/some-model")
    machine["network"] = (False, False)
    with_recordings(machine)
    assert doctor.run() == 0
    out = capsys.readouterr().out
    assert "not reachable from this network" in out
    assert "Use REPLAY mode:   make replay" in out


def test_neither_live_nor_replay_fails(machine, capsys):
    assert doctor.run() == 1
    assert "Neither mode is available" in capsys.readouterr().out


@pytest.mark.parametrize(
    "tool, version, message",
    [
        ("node", None, "Node.js             not found. Install it: brew install node@24"),
        ("node", "v20.11.0", "v20.11.0, OpenLint needs 22 or 24 and newer"),
        ("uv", None, "not found. Install it: brew install uv"),
        ("node_modules/.bin/openlint", None, "not installed. Run: npm ci   (installs the pinned 1.3.0)"),
        ("node_modules/.bin/openlint", "1.2.0", "1.2.0, but package.json pins 1.3.0. Run: npm ci"),
    ],
)
def test_broken_toolchain_fails_even_with_recordings(machine, capsys, tool, version, message):
    with_recordings(machine)
    machine["versions"][tool] = version
    assert doctor.run() == 1
    out = capsys.readouterr().out
    assert message in out
    assert "Not ready. Fix the FAIL lines above" in out


def test_jev_model_default_and_override_are_shown(machine, monkeypatch, capsys):
    with_recordings(machine)
    doctor.run()
    assert "JEV_MODEL           typesafe/jev-1.14 (default)" in capsys.readouterr().out
    monkeypatch.setenv("JEV_MODEL", "typesafe/jev-1.13")
    machine["network"] = (True, False)
    doctor.run()
    out = capsys.readouterr().out
    assert "JEV_MODEL           typesafe/jev-1.13\n" in out
    assert "typesafe/jev-1.13 is not in OpenRouter's list of decision models" in out
