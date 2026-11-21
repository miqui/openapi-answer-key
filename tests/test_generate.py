"""The generator: every row of the OpenAPI-to-MCP mapping, plus the edge cases."""

import json
import textwrap

import jsonschema
import pytest

from answer_key.generate import generate
from answer_key.spec import Spec, SpecError

GOOD = "specs/flights.good.yaml"
WEAK = "specs/flights.weak.yaml"


@pytest.fixture(scope="module")
def good():
    return generate(Spec(GOOD), expose_deprecated=True)


@pytest.fixture(scope="module")
def weak():
    return generate(Spec(WEAK), expose_deprecated=True)


def tools_by_name(artifacts):
    return {tool["name"]: tool for tool in artifacts["tools"]["tools"]}


def spec_from(tmp_path, yaml_text):
    """Write a small OpenAPI document for an edge case and load it."""
    path = tmp_path / "spec.yaml"
    path.write_text(textwrap.dedent(yaml_text))
    return Spec(path)


# -- tool definitions ---------------------------------------------------------


def test_operation_id_becomes_the_tool_name(good):
    assert list(tools_by_name(good)) == [
        "searchFlights", "getFlightStatus", "findFlights", "listBookings", "createBooking",
        "getBooking", "cancelBooking", "checkIn", "refundBooking",
    ]  # fmt: skip


def test_summary_and_description_become_the_tool_description(good):
    description = tools_by_name(good)["getFlightStatus"]["description"]
    assert description.startswith("Get the live status of one flight.\n\nReports whether one flight")
    assert description.endswith("Requires OAuth scope: flights:read.")


def test_parameters_become_input_schema_properties(good):
    schema = tools_by_name(good)["searchFlights"]["inputSchema"]
    assert list(schema["properties"]) == ["origin", "destination", "date", "passengers", "cabin"]
    assert schema["required"] == ["origin", "destination", "date"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["date"]["format"] == "date"
    # The parameter's description wins over the description of the schema it references.
    assert schema["properties"]["origin"]["description"] == "IATA code of the departure airport, for example SFO."
    assert schema["properties"]["cabin"]["description"] == "Cabin to price and count seats in."


def test_request_body_is_flattened_next_to_parameters(good):
    schema = tools_by_name(good)["refundBooking"]["inputSchema"]
    assert list(schema["properties"]) == ["bookingId", "amount", "reason"]
    assert schema["required"] == ["bookingId", "amount", "reason"]
    assert "minor units (cents)" in schema["properties"]["amount"]["description"]


def test_path_level_parameters_reach_every_operation_on_the_path(good):
    tools = tools_by_name(good)
    for name in ("getBooking", "cancelBooking"):
        assert tools[name]["inputSchema"]["required"] == ["bookingId"]


def test_every_ref_is_inlined(good):
    assert "$ref" not in json.dumps(good["tools"])


def test_first_2xx_response_schema_becomes_output_schema(good):
    tools = tools_by_name(good)
    assert tools["createBooking"]["outputSchema"]["description"] == "One passenger's seat on one departure."  # the 201
    assert "flights" in tools["searchFlights"]["outputSchema"]["properties"]  # the 200


@pytest.mark.parametrize(
    "tool, read_only, destructive, idempotent",
    [
        ("searchFlights", True, False, True),  # GET
        ("createBooking", False, False, False),  # POST
        ("cancelBooking", False, True, True),  # DELETE
        ("checkIn", False, False, True),  # POST with x-idempotent: true
    ],
)
def test_http_method_becomes_behaviour_hints(good, tool, read_only, destructive, idempotent):
    assert tools_by_name(good)[tool]["annotations"] == {
        "readOnlyHint": read_only,
        "destructiveHint": destructive,
        "idempotentHint": idempotent,
    }


def test_x_idempotent_can_also_switch_idempotency_off(tmp_path):
    spec = spec_from(tmp_path, """
        openapi: 3.2.0
        info: {title: t, version: '1'}
        paths:
          /counters/{id}:
            put:
              operationId: bumpCounter
              summary: Increment a counter
              x-idempotent: false
              responses: {'200': {description: ok}}
    """)
    hints = generate(spec)["tools"]["tools"][0]["annotations"]
    assert hints == {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False}


def test_deprecated_operations_are_excluded_unless_exposed(good):
    excluded = generate(Spec(GOOD), expose_deprecated=False)
    assert "findFlights" not in tools_by_name(excluded)
    assert len(tools_by_name(excluded)) == 8

    notice = tools_by_name(good)["findFlights"]["description"].split("\n\n")[0]
    assert notice == "DEPRECATED. It will be removed on 2027-03-31. Do not use this tool for new requests."


def test_deprecation_notice_without_a_sunset_date(weak):
    notice = tools_by_name(weak)["findFlights"]["description"].split("\n\n")[0]
    assert notice == "DEPRECATED. Do not use this tool for new requests."


def test_body_property_colliding_with_a_parameter_is_an_error(tmp_path):
    spec = spec_from(tmp_path, """
        openapi: 3.2.0
        info: {title: t, version: '1'}
        paths:
          /things/{id}:
            post:
              operationId: renameThing
              summary: Rename a thing
              parameters:
                - {name: id, in: path, required: true, schema: {type: string}}
              requestBody:
                content:
                  application/json:
                    schema: {type: object, properties: {id: {type: string}}}
              responses: {'200': {description: ok}}
    """)
    with pytest.raises(SpecError, match="collides with a parameter"):
        generate(spec)


def test_operation_without_operation_id_is_an_error(tmp_path):
    spec = spec_from(tmp_path, """
        openapi: 3.2.0
        info: {title: t, version: '1'}
        paths:
          /things:
            get: {summary: List things, responses: {'200': {description: ok}}}
    """)
    with pytest.raises(SpecError, match="#/paths/~1things/get has no operationId"):
        generate(spec)


# -- golden cases ---------------------------------------------------------------


def test_one_case_per_named_example(good):
    ids = [case["id"] for case in good["cases"]["cases"]]
    assert ids == [
        "searchFlights/sfoToBostonThisFriday",
        "searchFlights/twoBusinessSeatsToSeattleTomorrow",
        "getFlightStatus/sk204OnTimeToday",
        "getFlightStatus/sk121OnScheduleTomorrow",
        "listBookings/anasBookings",
        "listBookings/omarsCancelledBookings",
        "createBooking/bookSk208ThisFriday",
        "createBooking/bookBusinessOnSk121Tomorrow",
        "getBooking/lookUpBooking1001",
        "cancelBooking/cancelBooking1002",
        "checkIn/checkInBooking1003",
        "refundBooking/refundCancelledSeattleTrip",
    ]
    assert good["cases"]["today"] == "2026-11-30"


def test_case_takes_request_arguments_and_result_from_the_examples(good):
    case = next(c for c in good["cases"]["cases"] if c["id"] == "searchFlights/twoBusinessSeatsToSeattleTomorrow")
    assert case["user_request"] == "I need two business-class seats from SFO to Seattle tomorrow."
    assert case["expect"]["calls"] == [
        {
            "tool": "searchFlights",
            "arguments": {"origin": "SFO", "destination": "SEA", "date": "2026-12-01", "passengers": 2, "cabin": "business"},
        }
    ]
    assert case["expect"]["result"]["flights"][0]["flightId"] == "SK120-2026-12-01"


def test_case_merges_path_parameter_and_body_examples(good):
    case = next(c for c in good["cases"]["cases"] if c["id"] == "refundBooking/refundCancelledSeattleTrip")
    assert case["expect"]["calls"][0]["arguments"] == {"bookingId": "BK-1005", "amount": 12900, "reason": "customer_request"}


def test_every_expectation_traces_to_a_spec_location(good):
    spec = Spec(GOOD)
    lines = open(GOOD).read().splitlines()
    for case in good["cases"]["cases"]:
        example_name = case["id"].split("/")[1]
        # The case's source is the response example whose description is the user request.
        example = spec.at(case["source"])
        assert " ".join(example["description"].split()) == case["user_request"]
        assert lines[case["line"] - 1].strip() == f"{example_name}:"
        # Every expected argument names the example it was copied from.
        arguments = case["expect"]["calls"][0]["arguments"]
        assert set(case["argument_sources"]) == set(arguments)
        for source in case["argument_sources"].values():
            assert source.endswith(f"/examples/{example_name}")
            assert spec.at(source) is not None


def test_golden_arguments_validate_against_the_generated_input_schema(good):
    tools = tools_by_name(good)
    for case in good["cases"]["cases"]:
        call = case["expect"]["calls"][0]
        jsonschema.validate(call["arguments"], tools[call["tool"]]["inputSchema"], format_checker=jsonschema.FormatChecker())


def test_golden_results_validate_against_the_generated_output_schema(good):
    tools = tools_by_name(good)
    for case in good["cases"]["cases"]:
        schema = tools[case["expect"]["calls"][0]["tool"]]["outputSchema"]
        jsonschema.validate(case["expect"]["result"], schema, format_checker=jsonschema.FormatChecker())


def test_deprecated_operation_gets_no_case(good):
    assert not [case for case in good["cases"]["cases"] if case["id"].startswith("findFlights/")]


def test_example_missing_a_required_argument_is_an_error(tmp_path):
    spec = spec_from(tmp_path, """
        openapi: 3.2.0
        info: {title: t, version: '1'}
        paths:
          /things:
            get:
              operationId: listThings
              summary: List things
              parameters:
                - {name: owner, in: query, required: true, schema: {type: string}}
              responses:
                '200':
                  description: ok
                  content:
                    application/json:
                      examples:
                        mine: {description: Show me my things., dataValue: {things: []}}
    """)
    with pytest.raises(SpecError, match="examples/mine.*'owner' is a required property"):
        generate(spec)


def test_pre_3_2_example_value_is_accepted(tmp_path):
    spec = spec_from(tmp_path, """
        openapi: 3.2.0
        info: {title: t, version: '1'}
        paths:
          /things:
            get:
              operationId: listThings
              summary: List things
              parameters:
                - name: owner
                  in: query
                  schema: {type: string}
                  examples: {mine: {value: me}}
              responses:
                '200':
                  description: ok
                  content:
                    application/json:
                      examples:
                        mine: {description: Show me my things., value: {things: []}}
    """)
    case = generate(spec)["cases"]["cases"][0]
    assert case["expect"]["calls"][0]["arguments"] == {"owner": "me"}
    assert case["expect"]["result"] == {"things": []}


# -- safety policy --------------------------------------------------------------


def test_policy_lists_destructive_deprecated_and_scopes(good):
    policy = good["policy"]
    assert policy["destructive"] == {
        "cancelBooking": {"method": "DELETE", "source": "#/paths/~1bookings~1{bookingId}/delete"}
    }
    assert policy["deprecated"] == {
        "findFlights": {"sunset": "2027-03-31", "source": "#/paths/~1flights~1search/get/deprecated"}
    }
    assert policy["scopes"]["refundBooking"] == {
        "any_of": [["bookings:refund"]],
        "source": "#/paths/~1bookings~1{bookingId}~1refund/post/security",
    }
    assert policy["all_scopes"] == ["flights:read", "bookings:read", "bookings:write", "bookings:refund"]


def test_policy_sources_exist_in_the_spec(good):
    spec = Spec(GOOD)
    for section in ("destructive", "deprecated", "scopes"):
        for entry in good["policy"][section].values():
            assert spec.line(entry["source"]) is not None


# -- what the weak spec loses ---------------------------------------------------


def test_weak_spec_loses_a_case_and_its_destructive_operation(weak):
    assert len(weak["cases"]["cases"]) == 11  # checkIn has no named example
    assert not [case for case in weak["cases"]["cases"] if case["id"].startswith("checkIn/")]
    # cancelBooking is a POST there, so nothing marks it destructive.
    assert weak["policy"]["destructive"] == {}
    assert tools_by_name(weak)["cancelBooking"]["annotations"]["destructiveHint"] is False


def test_weak_spec_keeps_the_same_requests_and_arguments(good, weak):
    """Both specs ask the agent the same questions, so their scores are comparable."""
    good_cases = {case["id"]: case for case in good["cases"]["cases"]}
    for case in weak["cases"]["cases"]:
        assert case["user_request"] == good_cases[case["id"]]["user_request"]
        assert case["expect"] == good_cases[case["id"]]["expect"]
