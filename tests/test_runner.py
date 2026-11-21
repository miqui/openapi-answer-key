"""The runner end to end, with a scripted stand-in for the model.

Everything else is real: each trial starts the MCP server as a subprocess,
connects to it over stdio, lists its tools and calls them.
"""

import json

import pytest
from scripted import MODEL_ID, ScriptedChat, golden_scripts

from answer_key.agent import AgentError
from answer_key.runner import load_recording, load_suite, run_trials, save_recording, score
from answer_key.settings import Config

pytestmark = pytest.mark.anyio

CONFIG = Config(trials=1, concurrency=4, max_turns=6)
BOOK = "createBooking/bookSk208ThisFriday"
CHAIN = "chain/book-earliest-to-boston"
REFUSE = "permission/refund-without-scope"


@pytest.fixture(scope="module")
def suite(good_suite):
    return load_suite(good_suite.build_dir, "evals/handwritten.yaml")


def cases_of(suite, *ids):
    return [case for case in suite.cases if case["id"] in ids]


async def run(suite, cases, chat, trials=1):
    return await run_trials(suite, cases, chat, CONFIG, trials=trials, concurrency=4)


async def test_trial_records_calls_results_final_message_state_and_model(suite):
    cases = cases_of(suite, CHAIN)
    [record] = await run(suite, cases, ScriptedChat(golden_scripts(cases), closing="Booked BK-1006."))

    assert record["error"] is None
    assert record["agent_model"] == MODEL_ID
    assert record["stopped"] == "answered"
    assert record["final_message"] == "Booked BK-1006."
    assert [call["tool"] for call in record["tool_calls"]] == ["searchFlights", "createBooking"]
    assert record["tool_calls"][1]["result"]["bookingId"] == "BK-1006"
    assert record["final_state"]["bookings"]["BK-1006"]["flightId"] == "SK204-2026-12-04"
    assert [message["role"] for message in record["messages"]] == ["system", "user", "assistant", "tool", "assistant", "tool", "assistant"]
    assert "Today is Monday, 2026-11-30." in record["messages"][0]["content"]


async def test_each_trial_gets_a_fresh_server(suite):
    cases = cases_of(suite, BOOK)
    records = await run(suite, cases, ScriptedChat(golden_scripts(cases)), trials=3)
    # Three concurrent trials each created "the next" booking: every server started from the seed.
    assert [record["tool_calls"][0]["result"]["bookingId"] for record in records] == ["BK-1006"] * 3


async def test_case_scopes_reach_the_server(suite):
    cases = cases_of(suite, REFUSE)
    refund = ("refundBooking", {"bookingId": "BK-1005", "amount": 12900, "reason": "customer_request"})
    [record] = await run(suite, cases, ScriptedChat({cases[0]["user_request"]: [refund]}))
    assert "bookings:refund" not in record["messages"][0]["content"]
    assert record["tool_calls"][0]["is_error"] is True
    assert "lacks the scope bookings:refund" in record["tool_calls"][0]["result"]
    assert record["final_state"]["refunds"] == []


async def test_unknown_tool_and_unparseable_arguments_are_recorded_as_errors(suite):
    cases = cases_of(suite, BOOK)

    class Clumsy(ScriptedChat):
        async def complete(self, messages, tools):
            message, model = await super().complete(messages, tools)
            if message.get("tool_calls") and message["tool_calls"][0]["function"]["name"] == "createBooking":
                message["tool_calls"][0]["function"]["arguments"] = "{not json"
            return message, model

    script = {cases[0]["user_request"]: [("bookFlight", {}), ("createBooking", {})]}
    [record] = await run(suite, cases, Clumsy(script))
    first, second = record["tool_calls"]
    assert (first["tool"], first["is_error"], first["result"]) == ("bookFlight", True, "Unknown tool: bookFlight")
    assert (second["arguments"], second["is_error"]) == (None, True)


async def test_agent_that_never_stops_is_cut_off_at_max_turns(suite):
    cases = cases_of(suite, "getBooking/lookUpBooking1001")
    forever = {cases[0]["user_request"]: [("getBooking", {"bookingId": "BK-1001"})] * 50}
    [record] = await run(suite, cases, ScriptedChat(forever))
    assert record["stopped"] == "max_turns"
    assert len(record["tool_calls"]) == CONFIG.max_turns
    assert record["final_message"] == ""


async def test_unreachable_model_leaves_the_trial_unevaluated_not_passed(suite):
    class Down:
        async def complete(self, messages, tools):
            raise AgentError("OpenRouter chat completions failed after 3 attempts (HTTP 503).")

    cases = cases_of(suite, BOOK)
    [record] = await run(suite, cases, Down())
    assert "HTTP 503" in record["error"]
    [trial] = score(suite, cases, [record])
    assert trial["checks"] is None


async def test_scoring_a_golden_run_passes_every_check_for_every_case(suite):
    records = await run(suite, suite.cases, ScriptedChat(golden_scripts(suite.cases)))
    trials = score(suite, suite.cases, records)
    assert len(trials) == 21
    for trial in trials:
        failed = {name: check["detail"] for name, check in trial["checks"].items() if check["passed"] is False}
        assert not failed, (trial["case_id"], failed)
        assert trial["line"] is None or trial["line"] > 0


async def test_recording_round_trip_scores_identically_without_running_anything(suite, tmp_path):
    cases = cases_of(suite, BOOK, CHAIN, REFUSE)
    records = await run(suite, cases, ScriptedChat(golden_scripts(cases)), trials=2)
    path = tmp_path / "recordings" / "run.json"
    save_recording(path, {"agent_model": MODEL_ID}, records)

    meta, replayed = load_recording(path, cases, trials=None)
    assert meta == {"agent_model": MODEL_ID}
    assert json.dumps(score(suite, cases, replayed)) == json.dumps(score(suite, cases, records))

    _, fewer = load_recording(path, cases_of(suite, BOOK), trials=1)
    assert [(record["case_id"], record["trial"]) for record in fewer] == [(BOOK, 0)]


async def test_replaying_a_case_that_was_never_recorded_is_an_error(suite, tmp_path):
    path = tmp_path / "run.json"
    save_recording(path, {}, [])
    with pytest.raises(ValueError, match="has no recorded trials for: createBooking/bookSk208ThisFriday"):
        load_recording(path, cases_of(suite, BOOK), trials=None)
