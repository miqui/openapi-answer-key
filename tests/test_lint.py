"""The agent-readiness ruleset, run through the real OpenLint binary.

Three documents are linted:
  - the good spec must produce no findings,
  - the weak spec must produce exactly the findings listed below,
  - a fixture that breaks every rule once proves that each rule can fire.
"""

import json
import subprocess
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
OPENLINT = ROOT / "node_modules" / ".bin" / "openlint"

ALL_RULES = {
    "operation-operation-id",
    "operation-summary",
    "operation-description",
    "operation-summary-distinct",
    "parameter-description",
    "operation-named-example",
    "example-user-request",
    "deprecated-operation-sunset",
}


def lint(document: str) -> tuple[int, list[tuple[str, str]]]:
    """Lint one document. Returns the exit code and (rule, location) for each finding."""
    if not OPENLINT.exists():
        pytest.fail("OpenLint is not installed. Run `npm ci` in the project root first.")
    result = subprocess.run(
        [str(OPENLINT), "lint", document, "--ruleset", ".openlint.yaml", "--format", "json", "--quiet"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    findings = [(f["code"], "/".join(str(part) for part in f["path"])) for f in json.loads(result.stdout)]
    return result.returncode, sorted(findings)


def test_ruleset_contains_exactly_the_agreed_rules():
    import yaml

    ruleset = yaml.safe_load((ROOT / ".openlint.yaml").read_text())
    assert set(ruleset["rules"]) == ALL_RULES
    assert "extends" not in ruleset, "the ruleset holds only the agreed rules, no built-in style rules"
    assert all(rule["severity"] == "error" for rule in ruleset["rules"].values())


def test_good_spec_has_no_findings():
    exit_code, findings = lint("specs/flights.good.yaml")
    assert findings == []
    assert exit_code == 0


def test_strict_spec_passes_lint_although_it_explains_no_value():
    """Lint checks that descriptions exist. It cannot check that they say anything useful."""
    exit_code, findings = lint("specs/flights.strict.yaml")
    assert findings == []
    assert exit_code == 0


def test_weak_spec_has_the_expected_findings():
    exit_code, findings = lint("specs/flights.weak.yaml")
    assert exit_code == 1, "any finding must fail the build"

    thin_descriptions = [
        ("operation-description", f"paths/{path}/{method}/description")
        for path, method in [
            ("/flights", "get"),
            ("/flights/{flightNumber}/status", "get"),
            ("/flights/search", "get"),
            ("/bookings", "post"),
            ("/bookings", "get"),
            ("/bookings/{bookingId}", "get"),
            ("/bookings/{bookingId}/cancel", "post"),
            ("/bookings/{bookingId}/check-in", "post"),
            ("/bookings/{bookingId}/refund", "post"),
        ]
    ]
    overlapping_summaries = [
        # "Get flight" vs "Get flights"
        ("operation-summary-distinct", "paths//flights/{flightNumber}/status/get/summary"),
        # "Get flights" vs "Get flights", and vs "Get flight"
        ("operation-summary-distinct", "paths//flights/search/get/summary"),
        ("operation-summary-distinct", "paths//flights/search/get/summary"),
        # "Get booking" vs "Get bookings"
        ("operation-summary-distinct", "paths//bookings/{bookingId}/get/summary"),
    ]
    others = [
        # searchFlights.passengers has no description
        ("parameter-description", "paths//flights/get/parameters/3"),
        # findFlights is deprecated without x-sunset
        ("deprecated-operation-sunset", "paths//flights/search/get"),
        # checkIn has no named example
        (
            "operation-named-example",
            "paths//bookings/{bookingId}/check-in/post/responses/200/content/application/json",
        ),
    ]
    assert findings == sorted(thin_descriptions + overlapping_summaries + others)


def test_weak_spec_flaws_that_lint_cannot_see():
    """The mislabeled cancel operation and the undescribed values pass lint.

    They are the reason the pipeline also runs evals: only the scores show them.
    """
    _, findings = lint("specs/flights.weak.yaml")
    locations = " ".join(location for _, location in findings)
    assert "/bookings/{bookingId}/cancel/post/summary" not in locations
    assert "requestBody" not in locations and "components" not in locations


def test_every_rule_fires_exactly_once_on_the_broken_fixture():
    exit_code, findings = lint("tests/fixtures/every-rule-broken.yaml")
    assert exit_code == 1
    assert Counter(rule for rule, _ in findings) == Counter(ALL_RULES)
