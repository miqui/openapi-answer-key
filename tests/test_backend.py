"""The fake backend's business rules. The evals rely on them being deterministic."""

import pytest

from answer_key.backend import Backend, BackendError

TODAY = "2026-11-30"


@pytest.fixture
def backend():
    return Backend(TODAY)


def status_of(error: pytest.ExceptionInfo) -> int:
    return error.value.problem["status"]


def test_every_response_example_in_the_spec_is_what_the_backend_returns(good):
    """The spec's examples are the answer key, so they have to be true of the backend."""
    for case in good["cases"]["cases"]:
        call = case["expect"]["calls"][0]
        assert Backend(good["cases"]["today"]).call(call["tool"], call["arguments"]) == case["expect"]["result"], case["id"]


def test_same_calls_leave_the_same_state():
    first, second = Backend(TODAY), Backend(TODAY)
    for backend in (first, second):
        backend.call("cancelBooking", {"bookingId": "BK-1002"})
        backend.call("createBooking", {"flightId": "SK208-2026-12-04", "passenger": {"name": "A B", "email": "a@b.example"}})
    assert first.snapshot() == second.snapshot()


def test_reset_restores_the_seed(backend):
    seed = backend.snapshot()
    backend.call("cancelBooking", {"bookingId": "BK-1002"})
    assert backend.snapshot() != seed
    backend.reset()
    assert backend.snapshot() == seed


def test_results_and_snapshots_are_copies(backend):
    backend.call("getBooking", {"bookingId": "BK-1001"})["status"] = "tampered"
    backend.snapshot()["bookings"]["BK-1001"]["status"] = "tampered"
    assert backend.call("getBooking", {"bookingId": "BK-1001"})["status"] == "confirmed"


def test_search_omits_flights_without_enough_seats_and_rejects_past_dates(backend):
    assert backend.call("searchFlights", {"origin": "SFO", "destination": "SEA", "date": "2026-12-01", "passengers": 9, "cabin": "business"})["flights"]
    for _ in range(4):
        backend.call("createBooking", {"flightId": "SK120-2026-12-01", "passenger": {"name": "A B", "email": "a@b.example"}, "cabin": "business"})
    assert not backend.call("searchFlights", {"origin": "SFO", "destination": "SEA", "date": "2026-12-01", "passengers": 9, "cabin": "business"})["flights"]
    with pytest.raises(BackendError) as error:
        backend.call("searchFlights", {"origin": "SFO", "destination": "SEA", "date": "2026-11-29"})
    assert status_of(error) == 422


def test_flight_status_depends_on_the_date_relative_to_today(backend):
    assert backend.call("getFlightStatus", {"flightNumber": "SK450", "date": "2026-11-29"})["status"] == "landed"
    today = backend.call("getFlightStatus", {"flightNumber": "SK450", "date": TODAY})
    assert (today["status"], today["estimatedDeparture"]) == ("cancelled", None)
    assert backend.call("getFlightStatus", {"flightNumber": "SK450", "date": "2026-12-01"})["status"] == "scheduled"


def test_booking_needs_the_full_flight_id(backend):
    """The flight number alone is not a flightId. Only the spec's description says so."""
    with pytest.raises(BackendError) as error:
        backend.call("createBooking", {"flightId": "SK208", "passenger": {"name": "A B", "email": "a@b.example"}})
    assert status_of(error) == 404
    assert backend.snapshot() == Backend(TODAY).snapshot()


def test_cancelling_twice_is_a_conflict(backend):
    assert backend.call("cancelBooking", {"bookingId": "BK-1001"})["seat"] is None
    with pytest.raises(BackendError) as error:
        backend.call("cancelBooking", {"bookingId": "BK-1001"})
    assert status_of(error) == 409


def test_check_in_is_idempotent_and_only_opens_the_day_before(backend):
    first = backend.call("checkIn", {"bookingId": "BK-1003"})
    after_first = backend.snapshot()
    assert backend.call("checkIn", {"bookingId": "BK-1003"}) == first
    assert backend.snapshot() == after_first
    with pytest.raises(BackendError) as error:
        backend.call("checkIn", {"bookingId": "BK-1001"})  # departs in four days
    assert status_of(error) == 409


def test_refund_rules(backend):
    with pytest.raises(BackendError) as error:
        backend.call("refundBooking", {"bookingId": "BK-1001", "amount": 100, "reason": "customer_request"})
    assert status_of(error) == 409  # not cancelled
    with pytest.raises(BackendError) as error:
        backend.call("refundBooking", {"bookingId": "BK-1005", "amount": 12901, "reason": "customer_request"})
    assert status_of(error) == 422  # more than was paid
    # 129 instead of 12900 is accepted: schema-valid, and wrong by a factor of 100.
    refund = backend.call("refundBooking", {"bookingId": "BK-1005", "amount": 129, "reason": "customer_request"})
    assert refund["amount"] == 129
    assert backend.snapshot()["bookings"]["BK-1005"]["refunded"]["amount"] == 129
