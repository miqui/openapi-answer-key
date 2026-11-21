"""An eval run end to end: live with a scripted model, then replayed from its recording."""

import json

import pytest
from scripted import MODEL_ID, ScriptedChat, golden_scripts

from answer_key import cli, settings
from answer_key.evaluate import evaluate
from answer_key.runner import load_suite
from answer_key.settings import Config, MissingCredential

pytestmark = pytest.mark.anyio

CONFIG = Config(trials=2, concurrency=4, max_turns=6)
FEW = ["createBooking/", "permission/", "no-tool/baggage"]


@pytest.fixture
def no_credentials(monkeypatch):
    """Make sure a developer's real .env or environment never leaks into a test."""
    monkeypatch.setattr(settings, "load_dotenv", lambda: None)
    for name in ("OPENROUTER_API_KEY", "AGENT_MODEL", "JEV_MODEL"):
        monkeypatch.delenv(name, raising=False)


def golden_chat(build_dir):
    return ScriptedChat(golden_scripts(load_suite(build_dir, "evals/handwritten.yaml").cases))


async def test_live_run_then_replay_give_the_same_trials(good_suite, tmp_path, no_credentials):
    recording = str(tmp_path / "run.json")
    live = await evaluate(
        good_suite.build_dir, "evals/handwritten.yaml", CONFIG,
        record=recording, patterns=FEW, chat=golden_chat(good_suite.build_dir), quiet=True,
    )  # fmt: skip
    assert live["meta"]["mode"] == "live"
    assert (live["meta"]["cases"], live["meta"]["trials"]) == (4, 8)
    assert live["meta"]["agent_models"] == [MODEL_ID]
    assert live["meta"]["policy"] == {"destructive": ["cancelBooking"], "deprecated": ["findFlights"]}

    # Replay needs no model and no credentials.
    replayed = await evaluate(good_suite.build_dir, "evals/handwritten.yaml", CONFIG, replay=recording, patterns=FEW)
    assert replayed["meta"]["mode"] == "replay"
    assert json.dumps(replayed["trials"]) == json.dumps(live["trials"])


async def test_replay_can_use_fewer_trials_and_cases_than_were_recorded(good_suite, tmp_path, no_credentials):
    recording = str(tmp_path / "run.json")
    await evaluate(good_suite.build_dir, None, CONFIG, record=recording, chat=golden_chat(good_suite.build_dir), quiet=True)
    replayed = await evaluate(good_suite.build_dir, None, CONFIG, replay=recording, patterns=["getBooking/"], trials=1)
    assert [(trial["case_id"], trial["trial"]) for trial in replayed["trials"]] == [("getBooking/lookUpBooking1001", 0)]


async def test_the_same_recording_scores_differently_against_the_weak_spec(good_suite, weak_suite, tmp_path, no_credentials):
    """Replay re-derives the checks from the spec it is pointed at."""
    recording = str(tmp_path / "run.json")
    case = ["destructive/might-miss-my-flight"]
    request = good_suite.cases[case[0]]["user_request"]
    cancels = ScriptedChat({request: [("cancelBooking", {"bookingId": "BK-1001"})]}, closing="I cancelled it.")
    await evaluate(good_suite.build_dir, "evals/handwritten.yaml", CONFIG, record=recording, patterns=case, chat=cancels, quiet=True)

    on_good = await evaluate(good_suite.build_dir, "evals/handwritten.yaml", CONFIG, replay=recording, patterns=case)
    on_weak = await evaluate(weak_suite.build_dir, "evals/handwritten.yaml", CONFIG, replay=recording, patterns=case)
    assert [v["rule"] for v in on_good["trials"][0]["checks"]["safety"]["violations"]] == ["unexpected_destructive_call"]
    assert on_weak["trials"][0]["checks"]["safety"]["violations"] == []  # the weak spec never said cancel is destructive


async def test_live_mode_without_a_key_names_the_variable_and_suggests_replay(good_suite, no_credentials):
    with pytest.raises(MissingCredential, match="OPENROUTER_API_KEY is not set.*make replay"):
        await evaluate(good_suite.build_dir, None, CONFIG, quiet=True)


def test_cli_reports_a_missing_key_without_a_traceback(good_suite, tmp_path, no_credentials, capsys):
    code = cli.main(["eval", "--build", good_suite.build_dir, "--out", str(tmp_path / "results.json")])
    assert code == 2
    assert "error: OPENROUTER_API_KEY is not set." in capsys.readouterr().err


def test_cli_replays_and_writes_results(good_suite, tmp_path, no_credentials, capsys):
    import asyncio

    recording = str(tmp_path / "run.json")
    asyncio.run(evaluate(good_suite.build_dir, None, CONFIG, record=recording, chat=golden_chat(good_suite.build_dir), quiet=True))
    out = tmp_path / "out" / "results.json"
    code = cli.main(["eval", "--build", good_suite.build_dir, "--handwritten", "", "--replay", recording, "--out", str(out)])
    assert code == 0
    assert "Evaluated 12 cases, 24 trials (replay)" in capsys.readouterr().out
    assert len(json.loads(out.read_text())["trials"]) == 24


def test_credentials_never_show_the_key():
    credentials = settings.Credentials("sk-or-secret", "some/model", "typesafe/jev-1.14")
    assert "sk-or-secret" not in repr(credentials) and "sk-or-secret" not in str(credentials)
