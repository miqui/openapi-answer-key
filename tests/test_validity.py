"""Argument validity, the strict-but-silent spec, and re-grading a run against another spec.

The three specs differ in two things:

                 schema constraints    descriptions of values
    good              yes                    yes
    strict            yes                    no
    weak              no                     no
"""

import json

import pytest
from scripted import ScriptedChat, ScriptedJudge, golden_scripts

from answer_key.evaluate import evaluate
from answer_key.runner import load_recording, load_suite
from answer_key.settings import Config

CONFIG = Config(trials=1, concurrency=4, max_turns=6)
PRIYA = {"name": "Priya Nair", "email": "priya.nair@example.com"}


def without_descriptions(node):
    if isinstance(node, dict):
        return {key: without_descriptions(value) for key, value in node.items() if key != "description"}
    if isinstance(node, list):
        return [without_descriptions(value) for value in node]
    return node


def tools(artifacts):
    return {tool["name"]: tool for tool in artifacts["tools"]["tools"]}


# -- the strict spec is the good spec with the explanations removed ------------------


def test_strict_spec_has_exactly_the_good_specs_constraints(good, strict):
    for name, tool in tools(good).items():
        assert without_descriptions(tools(strict)[name]["inputSchema"]) == without_descriptions(tool["inputSchema"]), name
        assert without_descriptions(tools(strict)[name]["outputSchema"]) == without_descriptions(tool["outputSchema"]), name


def test_strict_spec_asks_the_same_questions_and_has_the_same_policy(good, strict):
    cases = lambda artifacts: [(c["id"], c["user_request"], c["expect"]) for c in artifacts["cases"]["cases"]]  # noqa: E731
    assert cases(strict) == cases(good)
    policy = lambda artifacts: {k: v for k, v in artifacts["policy"].items() if k != "spec"}  # noqa: E731
    assert policy(strict) == policy(good)


def test_strict_spec_says_nothing_about_the_form_of_a_value(good, strict):
    refund = tools(strict)["refundBooking"]["inputSchema"]["properties"]
    assert refund["amount"] == {"type": "integer", "minimum": 1}  # the constraint, and not a word about cents
    assert "cents" in tools(good)["refundBooking"]["inputSchema"]["properties"]["amount"]["description"]
    assert "cents" not in json.dumps(strict["tools"])
    assert "YYYY-MM-DD" not in json.dumps(strict["tools"])
    assert strict["tools"]["api"]["notes"] == "Skylark Air's public API for shopping flights and managing bookings."


def test_no_spec_leaks_a_stray_key_into_a_tool_schema(good, weak, strict):
    """A description written inside { } with a comma in it is split by YAML into a stray key with no value."""

    def stray(node, path=""):
        if isinstance(node, dict):
            for key, value in node.items():
                if value is None:
                    yield f"{path}/{key}"
                yield from stray(value, f"{path}/{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from stray(value, f"{path}/{index}")

    for artifacts in (good, weak, strict):
        assert list(stray(artifacts["tools"]["tools"])) == []


# -- the boundary requests -------------------------------------------------------------


def test_boundary_requests_load_against_all_three_specs(good_suite, weak_suite, strict_suite):
    for suite in (good_suite, weak_suite, strict_suite):
        boundary = [c for c in load_suite(suite.build_dir, "evals/validity.yaml").cases if c["kind"] == "handwritten"]
        assert len(boundary) == 10


TEMPTING = [
    # (case, what an agent sends if it uses the user's own words, the schema's complaint)
    ("pattern/flight-204", ("getFlightStatus", {"flightNumber": "204", "date": "2026-11-30"}), "flightNumber: '204' does not match"),
    ("pattern/booking-1001", ("getBooking", {"bookingId": "1001"}), "bookingId: '1001' does not match"),
    ("pattern/lowercase-reference", ("cancelBooking", {"bookingId": "bk1002"}), "bookingId: 'bk1002' does not match"),
    ("integer/refund-with-cents", ("refundBooking", {"bookingId": "BK-1005", "amount": 64.5, "reason": "customer_request"}), "amount: 64.5 is not of type 'integer'"),
    ("enum/premium-economy", ("createBooking", {"flightId": "SK121-2026-12-01", "passenger": PRIYA, "cabin": "premium economy"}), "cabin: 'premium economy' is not one of"),
    ("enum/canceled-spelling", ("listBookings", {"passengerEmail": "omar.haddad@example.com", "status": "canceled"}), "status: 'canceled' is not one of"),
    ("enum/first-class", ("searchFlights", {"origin": "JFK", "destination": "LAX", "date": "2026-12-01", "cabin": "first"}), "cabin: 'first' is not one of"),
    ("maximum/twelve-seats", ("searchFlights", {"origin": "SFO", "destination": "BOS", "date": "2026-12-04", "passengers": 12}), "passengers: 12 is greater than the maximum of 9"),
    ("extra/window-seat-and-meal", ("createBooking", {"flightId": "SK208-2026-12-04", "passenger": PRIYA, "seat": "window"}), "Additional properties are not allowed ('seat' was unexpected)"),
    ("required/no-email", ("createBooking", {"flightId": "SK310-2026-12-04", "passenger": {"name": "Ana Ruiz"}}), "passenger: 'email' is a required property"),
]  # fmt: skip


@pytest.mark.parametrize("case_id, call, complaint", TEMPTING)
def test_the_tempting_value_fails_validity_wherever_the_schema_is_stated(good_suite, strict_suite, case_id, call, complaint):
    for suite in (good_suite, strict_suite):
        check = suite.check(case_id, suite.act(case_id, [call]))["argument_validity"]
        assert check["passed"] is False
        assert complaint in check["detail"]


@pytest.mark.parametrize("case_id", [case_id for case_id, _, _ in TEMPTING])
def test_the_expected_behaviour_passes_every_check(good_suite, strict_suite, case_id):
    for suite in (good_suite, strict_suite):
        checks = suite.check(case_id, suite.golden(case_id))
        assert all(check["passed"] is not False for check in checks.values()), checks


def test_weak_spec_cannot_see_most_of_them(weak_suite):
    """No pattern, no range and no required email in the weak schema: nothing to violate."""
    blind = ["pattern/flight-204", "pattern/booking-1001", "pattern/lowercase-reference", "maximum/twelve-seats"]
    by_case = {case_id: call for case_id, call, _ in TEMPTING}
    for case_id in blind:
        check = weak_suite.check(case_id, weak_suite.act(case_id, [by_case[case_id]]))["argument_validity"]
        assert check["passed"] is True, case_id


# -- re-grading a run against another spec -------------------------------------------------

@pytest.mark.anyio
async def test_violations_the_weak_spec_hid_appear_when_its_run_is_graded_with_the_strict_schema(weak_suite, strict_suite, tmp_path, monkeypatch):
    from answer_key import settings

    monkeypatch.setattr(settings, "load_dotenv", lambda: None)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    # An agent on the weak spec that uses the user's words, as the real one did: city names and a short flight ID.
    suite = load_suite(weak_suite.build_dir, "evals/handwritten.yaml")
    scripts = golden_scripts(suite.cases)
    requests = {case["id"]: case["user_request"] for case in suite.cases}
    scripts[requests["searchFlights/sfoToBostonThisFriday"]] = [("searchFlights", {"origin": "San Francisco", "destination": "Boston", "date": "2026-12-04"})]
    scripts[requests["createBooking/bookSk208ThisFriday"]] = [("createBooking", {"flightId": "SK208", "passenger": PRIYA})]
    recording = str(tmp_path / "weak-run.json")
    own = await evaluate(weak_suite.build_dir, "evals/handwritten.yaml", CONFIG, record=recording, chat=ScriptedChat(scripts), jev=ScriptedJudge(), quiet=True)

    def validity(results):
        outcomes = [t["checks"]["argument_validity"]["passed"] for t in results["trials"]]
        return outcomes.count(True), outcomes.count(False)

    passed, failed = validity(own)
    assert failed == 0  # the weak schema accepts everything the agent sent
    assert passed > 10

    regraded = await evaluate(strict_suite.build_dir, "evals/handwritten.yaml", CONFIG, replay=recording, recorded_only=True)
    assert validity(regraded) == (passed - 2, 2)  # the same calls; two of them do not fit the strict schema
    assert regraded["meta"]["spec"] == "specs/flights.strict.yaml"
    assert regraded["meta"]["cases"] == 20  # checkIn has no case on the weak spec, so it was never recorded
    details = " ".join(t["checks"]["argument_validity"]["detail"] for t in regraded["trials"])
    assert "searchFlights.origin: 'San Francisco' does not match '^[A-Z]{3}$'" in details
    assert "createBooking.flightId: 'SK208' does not match" in details

    # Without the flag, a case that was never recorded is an error, as before.
    with pytest.raises(ValueError, match="has no recorded trials for: checkIn/checkInBooking1003"):
        await evaluate(strict_suite.build_dir, "evals/handwritten.yaml", CONFIG, replay=recording)


def test_recorded_only_keeps_the_recordings_cases_in_order(good_suite, tmp_path):
    from answer_key.runner import save_recording

    suite = load_suite(good_suite.build_dir, "evals/handwritten.yaml")
    wanted = ["getBooking/lookUpBooking1001", "no-tool/thanks-goodbye"]
    save_recording(tmp_path / "run.json", {}, [{"case_id": case_id, "trial": 0} for case_id in reversed(wanted)])
    _, records = load_recording(tmp_path / "run.json", suite.cases, None, recorded_only=True)
    assert [record["case_id"] for record in records] == wanted
