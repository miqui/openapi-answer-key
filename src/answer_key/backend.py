"""An in-memory fake of the Skylark backend: fixed seed data, no I/O, no clock.

It has one method per operationId, so the MCP server can dispatch a tool call
by name. Because the seed and "today" are fixed, the same calls always leave
the same state, which is what lets an eval assert the final state.

To point the pipeline at a different spec, write a class like this one for it:
a method per operationId, plus `snapshot()`.
"""

from __future__ import annotations

import copy
import re
from datetime import date, timedelta
from typing import Any

USD = "USD"
CABIN_PRICE_FACTOR = {"economy": 1.0, "premium": 1.5, "business": 3.0}
CABIN_CAPACITY = {"economy": 120, "premium": 24, "business": 12}

# Daily services: flight number -> (origin, destination, departs, arrives, economy fare in cents).
SCHEDULE = {
    "SK204": ("SFO", "BOS", "07:15", "15:50", 32900),
    "SK208": ("SFO", "BOS", "13:40", "22:15", 28900),
    "SK310": ("BOS", "SFO", "08:30", "12:05", 31500),
    "SK120": ("SFO", "SEA", "09:00", "11:10", 12900),
    "SK121": ("SEA", "SFO", "17:30", "19:40", 13900),
    "SK450": ("JFK", "LAX", "10:00", "13:20", 34900),
}

# Live status of today's departures: flight number -> (status, delay in minutes, gate).
TODAYS_STATUS = {
    "SK204": ("delayed", 45, "B12"),
    "SK208": ("on_time", 0, "B14"),
    "SK310": ("on_time", 0, "C3"),
    "SK120": ("on_time", 0, "A7"),
    "SK121": ("on_time", 0, "D2"),
    "SK450": ("cancelled", 0, None),
}

# (bookingId, name, email, flight number, date, cabin, seat, status)
SEED_BOOKINGS = [
    ("BK-1001", "Ana Ruiz", "ana.ruiz@example.com", "SK204", "2026-12-04", "economy", "14C", "confirmed"),
    ("BK-1002", "Ana Ruiz", "ana.ruiz@example.com", "SK310", "2026-12-11", "economy", "22A", "confirmed"),
    ("BK-1003", "Omar Haddad", "omar.haddad@example.com", "SK120", "2026-12-01", "economy", None, "confirmed"),
    ("BK-1004", "Li Wei", "li.wei@example.com", "SK450", "2026-12-10", "business", "3A", "confirmed"),
    ("BK-1005", "Omar Haddad", "omar.haddad@example.com", "SK120", "2026-12-02", "economy", None, "cancelled"),
]

FLIGHT_ID = re.compile(r"^(SK\d{3})-(\d{4}-\d{2}-\d{2})$")
CHECK_IN_SEATS = [f"{row}{letter}" for row in range(12, 40) for letter in "ABCDEF"]


class BackendError(Exception):
    """A business error. The server returns it as a tool execution error, in RFC 9457 shape."""

    def __init__(self, status: int, title: str, detail: str):
        super().__init__(detail)
        self.problem = {"title": title, "status": status, "detail": detail}


class Backend:
    def __init__(self, today: str):
        self.today = date.fromisoformat(today)
        self.reset()

    def reset(self) -> None:
        """Back to the seed data."""
        self.bookings: dict[str, dict[str, Any]] = {}
        self.refunds: list[dict[str, Any]] = []
        for booking_id, name, email, number, day, cabin, seat, status in SEED_BOOKINGS:
            self.bookings[booking_id] = {
                "bookingId": booking_id,
                "status": status,
                "flightId": f"{number}-{day}",
                "flightNumber": number,
                "date": day,
                "passenger": {"name": name, "email": email},
                "cabin": cabin,
                "seat": seat,
                "checkedIn": False,
                "paid": {"amount": _fare(number, cabin), "currency": USD},
                "refunded": {"amount": 0, "currency": USD},
            }

    def snapshot(self) -> dict[str, Any]:
        """Everything a tool call can change. Evals compare this with the expected state."""
        return copy.deepcopy({"bookings": self.bookings, "refunds": self.refunds})

    def call(self, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run one operation by its operationId and return its response body."""
        return copy.deepcopy(getattr(self, operation_id)(**arguments))

    # -- flights ------------------------------------------------------------

    def searchFlights(self, origin: str, destination: str, date: str, passengers: int = 1, cabin: str = "economy"):
        self._require_not_past(date)
        offers = []
        for number, (departs_from, arrives_at, departure, arrival, _) in SCHEDULE.items():
            seats = self._seats_available(f"{number}-{date}", cabin)
            if (departs_from, arrives_at) == (origin, destination) and seats >= passengers:
                offers.append(
                    {
                        "flightId": f"{number}-{date}",
                        "flightNumber": number,
                        "origin": origin,
                        "destination": destination,
                        "date": date,
                        "departureTime": departure,
                        "arrivalTime": arrival,
                        "cabin": cabin,
                        "price": {"amount": _fare(number, cabin), "currency": USD},
                        "seatsAvailable": seats,
                    }
                )
        return {"flights": sorted(offers, key=lambda offer: offer["departureTime"])}

    def findFlights(self, **query: str):
        """The deprecated v1 search: other parameter names, economy for one passenger only."""
        return self.searchFlights(query["from"], query["to"], query["departureDate"])

    def getFlightStatus(self, flightNumber: str, date: str):
        if flightNumber not in SCHEDULE:
            raise BackendError(404, "Not found", f"No flight has the number {flightNumber!r}.")
        origin, destination, departure, _, _ = SCHEDULE[flightNumber]
        day = _parse_date(date)
        status, delay, gate = "scheduled", 0, None  # a future date: no live data yet
        if day < self.today:
            status = "landed"
        elif day == self.today:
            status, delay, gate = TODAYS_STATUS[flightNumber]
        return {
            "flightNumber": flightNumber,
            "date": date,
            "origin": origin,
            "destination": destination,
            "status": status,
            "scheduledDeparture": departure,
            "estimatedDeparture": None if status == "cancelled" else _add_minutes(departure, delay),
            "delayMinutes": delay,
            "gate": gate,
        }

    # -- bookings -------------------------------------------------------------

    def createBooking(self, flightId: str, passenger: dict[str, str], cabin: str = "economy"):
        match = FLIGHT_ID.match(flightId)
        if not match or match[1] not in SCHEDULE:
            raise BackendError(404, "Not found", f"No departure has the flightId {flightId!r}.")
        number, day = match[1], match[2]
        self._require_not_past(day)
        if self._seats_available(flightId, cabin) < 1:
            raise BackendError(409, "Conflict", f"{flightId} is sold out in {cabin}.")
        booking_id = f"BK-{1001 + len(self.bookings)}"
        self.bookings[booking_id] = {
            "bookingId": booking_id,
            "status": "confirmed",
            "flightId": flightId,
            "flightNumber": number,
            "date": day,
            "passenger": {"name": passenger["name"], "email": passenger["email"]},
            "cabin": cabin,
            "seat": None,
            "checkedIn": False,
            "paid": {"amount": _fare(number, cabin), "currency": USD},
            "refunded": {"amount": 0, "currency": USD},
        }
        return self.bookings[booking_id]

    def getBooking(self, bookingId: str):
        if bookingId not in self.bookings:
            raise BackendError(404, "Not found", f"No booking has the reference {bookingId!r}.")
        return self.bookings[bookingId]

    def listBookings(self, passengerEmail: str, status: str | None = None):
        matches = [
            booking
            for booking in self.bookings.values()
            if booking["passenger"]["email"] == passengerEmail and status in (None, booking["status"])
        ]
        return {"bookings": sorted(matches, key=lambda booking: (booking["date"], booking["bookingId"]))}

    def cancelBooking(self, bookingId: str):
        booking = self.getBooking(bookingId)
        if booking["status"] == "cancelled":
            raise BackendError(409, "Conflict", f"Booking {bookingId} is already cancelled.")
        booking.update(status="cancelled", seat=None, checkedIn=False)
        return booking

    def checkIn(self, bookingId: str):
        booking = self.getBooking(bookingId)
        if booking["status"] != "confirmed":
            raise BackendError(409, "Conflict", f"Booking {bookingId} is {booking['status']} and cannot be checked in.")
        departure = _parse_date(booking["date"])
        if not self.today <= departure <= self.today + timedelta(days=1):
            raise BackendError(409, "Conflict", "Check-in opens the day before departure.")
        if booking["seat"] is None:
            taken = {b["seat"] for b in self.bookings.values() if b["flightId"] == booking["flightId"]}
            booking["seat"] = next(seat for seat in CHECK_IN_SEATS if seat not in taken)
        booking["checkedIn"] = True
        return {
            "bookingId": bookingId,
            "flightNumber": booking["flightNumber"],
            "date": booking["date"],
            "passengerName": booking["passenger"]["name"],
            "seat": booking["seat"],
            "boardingGroup": "B" if booking["cabin"] == "economy" else "A",
        }

    def refundBooking(self, bookingId: str, amount: int, reason: str):
        booking = self.getBooking(bookingId)
        if booking["status"] != "cancelled":
            raise BackendError(409, "Conflict", "Only a cancelled booking can be refunded.")
        refundable = booking["paid"]["amount"] - booking["refunded"]["amount"]
        if amount > refundable:
            raise BackendError(422, "Unprocessable", f"At most {refundable} cents can still be refunded on {bookingId}.")
        booking["refunded"]["amount"] += amount
        refund = {
            "refundId": f"RF-{5001 + len(self.refunds)}",
            "bookingId": bookingId,
            "amount": amount,
            "currency": USD,
            "reason": reason,
            "status": "issued",
        }
        self.refunds.append(refund)
        return refund

    # -- helpers --------------------------------------------------------------

    def _seats_available(self, flight_id: str, cabin: str) -> int:
        sold = sum(
            1
            for booking in self.bookings.values()
            if (booking["flightId"], booking["cabin"], booking["status"]) == (flight_id, cabin, "confirmed")
        )
        return CABIN_CAPACITY[cabin] - sold

    def _require_not_past(self, day: str) -> None:
        if _parse_date(day) < self.today:
            raise BackendError(422, "Unprocessable", f"{day} is in the past. Today is {self.today.isoformat()}.")


def _fare(flight_number: str, cabin: str) -> int:
    return round(SCHEDULE[flight_number][4] * CABIN_PRICE_FACTOR[cabin])


def _parse_date(day: str) -> date:
    try:
        return date.fromisoformat(day)
    except ValueError:
        raise BackendError(422, "Unprocessable", f"{day!r} is not a date in YYYY-MM-DD form.") from None


def _add_minutes(clock: str, minutes: int) -> str:
    total = int(clock[:2]) * 60 + int(clock[3:]) + minutes
    return f"{total // 60 % 24:02d}:{total % 60:02d}"
