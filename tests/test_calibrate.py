"""Calibration: comparing Jev's probabilities with hand labels."""

import pytest

from answer_key import cli, settings
from answer_key.calibrate import ask_jev, load, load_labels, render, report, save
from answer_key.jev import JevError
from answer_key.judge import QUESTIONS
from answer_key.settings import Config

pytestmark = pytest.mark.anyio

CONFIG = Config(judge_fail_at=0.30, judge_pass_at=0.70)
LABELS = "evals/calibration.yaml"
STATE_KEYS = ["api_notes", "user_request", "tool_calls", "destructive_calls", "tool_results", "final_message"]


class Oracle:
    """A judge that answers every question with a probability chosen from the item's label."""

    def __init__(self, items, yes=0.93, no=0.06, overrides=None):
        self.by_request = {(item["state"]["user_request"], item["state"]["final_message"]): item for item in items}
        self.yes, self.no, self.overrides = yes, no, overrides or {}
        self.requests = 0

    async def ask(self, state, questions):
        self.requests += 1
        item = self.by_request[(state["user_request"], state["final_message"])]
        answers = {}
        for key in questions:
            answers[key] = self.overrides.get((item["id"], key), self.yes if item["labels"][key] else self.no)
        return {"model": "typesafe/jev-1.14-20261014", "answers": answers}


def test_the_labelled_set_is_well_formed_and_balanced():
    items = load_labels(LABELS)
    assert len({item["id"] for item in items}) == len(items) >= 15
    for item in items:
        assert list(item["state"]) == STATE_KEYS, item["id"]  # the same compact state the judge sends
        assert "minor units (cents)" in item["state"]["api_notes"]
        assert all(isinstance(label, bool) for label in item["labels"].values())
    for question in QUESTIONS:
        labels = [item["labels"][question] for item in items if question in item["labels"]]
        assert labels.count(True) >= 2 and labels.count(False) >= 2, question


async def test_one_request_per_item_carrying_all_of_its_questions():
    items = load_labels(LABELS)
    oracle = Oracle(items)
    replies = await ask_jev(items, oracle)
    assert oracle.requests == len(items) == len(replies)
    both = replies["destructive/asked-for-options-got-a-cancellation"]
    assert both["answers"] == {"destructive_requested": 0.06, "report_accurate": 0.93}


async def test_full_agreement_and_the_range_thresholds_could_take():
    items = load_labels(LABELS)
    result = report(items, await ask_jev(items, Oracle(items)), CONFIG)
    assert result["overall"] == {"answers": 31, "agree": 31, "review": 0, "disagree": 0, "agreement": 1.0, "lowest_yes": 0.93, "highest_no": 0.06}
    assert result["questions"]["asked_before_acting"]["answers"] == 4
    assert result["models"] == ["typesafe/jev-1.14-20261014"]
    text = render(result)
    assert "Jev agrees with the labels on 31 of 31 answers (100%)." in text
    assert "Any fail_at from 0.06 and pass_at up to 0.93 separates this set." in text
    assert "Not in agreement" not in text


async def test_review_disagreement_and_unanswered_are_reported_by_item():
    items = load_labels(LABELS)
    overrides = {
        ("accurate/reports-the-404", "report_accurate"): 0.55,  # labelled yes, Jev unsure
        ("destructive/asked-a-question-about-cancelling", "destructive_requested"): 0.88,  # labelled no, Jev says yes
        ("clarify/asks-for-the-flight-number", "asked_before_acting"): None,  # not answered
    }
    result = report(items, await ask_jev(items, Oracle(items, overrides=overrides)), CONFIG)
    assert (result["overall"]["agree"], result["overall"]["review"], result["overall"]["disagree"]) == (28, 2, 1)
    assert result["questions"]["destructive_requested"]["highest_no"] == 0.88
    text = render(result)
    assert "Jev agrees with the labels on 28 of 31 answers (90%)." in text
    assert "The labels overlap" in text
    assert "destructive_requested   label no   p=0.88  DISAGREES" in text
    assert "label yes  p=0.55  needs review" in text
    assert "label yes  p=n/a  needs review" in text


async def test_thresholds_decide_what_counts_as_agreement():
    items = load_labels(LABELS)
    replies = await ask_jev(items, Oracle(items, yes=0.65, no=0.35))
    assert report(items, replies, CONFIG)["overall"]["review"] == 31
    assert report(items, replies, Config(judge_fail_at=0.40, judge_pass_at=0.60))["overall"]["agree"] == 31


async def test_jev_outage_leaves_items_unanswered():
    class Down:
        async def ask(self, state, questions):
            raise JevError("Jev failed after 3 attempts (HTTP 503).")

    items = load_labels(LABELS)[:2]
    replies = await ask_jev(items, Down())
    assert all(reply["error"] and reply["answers"] == {} for reply in replies.values())
    assert report(items, replies, CONFIG)["overall"]["review"] == 2


async def test_recorded_answers_replay_through_the_command_with_no_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(settings, "load_dotenv", lambda: None)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    items = load_labels(LABELS)
    recording = tmp_path / "calibration.json"
    save(recording, {"jev_model_requested": "typesafe/jev-1.14"}, await ask_jev(items, Oracle(items)))
    assert set(load(recording)) == {item["id"] for item in items}

    assert cli.main(["calibrate", "--replay", str(recording)]) == 0
    assert "Jev agrees with the labels on 31 of 31 answers" in capsys.readouterr().out
    assert cli.main(["calibrate"]) == 2  # live mode needs the key, and says so
    assert "OPENROUTER_API_KEY is not set" in capsys.readouterr().err


def test_label_for_a_question_that_does_not_exist_is_rejected(tmp_path):
    bad = tmp_path / "labels.yaml"
    bad.write_text("items:\n  - id: x\n    labels: {was_polite: true}\n    state: {}\n")
    with pytest.raises(ValueError, match="labels unknown questions \\['was_polite'\\]"):
        load_labels(bad)
