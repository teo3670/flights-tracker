#!/usr/bin/env python3
"""Tell me about cheap Ryanair round trips from Athens to anywhere.

Flow of one run:
  1. Ask Ryanair for the cheapest round trip to every destination, month by month.
  2. Keep the cheapest dates of each destination.
  3. Pick the ones at or below MAX_PRICE that were not already announced.
  4. Open a GitHub issue, which GitHub then emails to the repository owner.

No keys and no packages needed. Outside GitHub Actions it only prints the deals.
"""

import calendar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

STATE_FILE = Path(__file__).resolve().parent / "state.json"
FARES_URL = "https://www.ryanair.com/api/farfnd/v4/roundTripFares"
USER_AGENT = "flight-tracker/1.0"
MAX_PAGES = 10  # safety net, a month normally has 1 or 2 pages


class TrackerError(Exception):
    """A problem worth showing to the user as a plain message."""


# ---------- settings ----------

def setting(name, default=""):
    # GitHub Actions passes unset variables as "", so treat that as missing.
    return os.environ.get(name, "").strip() or default


def number_setting(name, default, kind=int):
    raw = setting(name, str(default))
    try:
        value = kind(raw)
    except ValueError:
        value = -1
    if not 0 <= value < 100000:
        raise TrackerError(f"{name} must be a positive number, got {raw!r}")
    return value


def months_to_check(raw, ahead, first_day):
    """'2027-02,2027-03' -> those months. Empty -> the next `ahead` months."""
    months = [m.strip() for m in raw.split(",") if m.strip()]
    for month in months:
        if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", month):
            raise TrackerError(f"MONTHS must look like 2027-02,2027-03, got {month!r}")
    if not months:
        start = first_day.year * 12 + first_day.month - 1
        months = [f"{m // 12}-{m % 12 + 1:02d}" for m in range(start, start + ahead)]
    upcoming = sorted({m for m in months if m >= first_day.strftime("%Y-%m")})
    if not upcoming:
        raise TrackerError("No upcoming month to check, look at MONTHS and MONTHS_AHEAD")
    return upcoming


# ---------- network ----------

def http_json(request, attempts=3):
    host = urllib.parse.urlsplit(request.full_url).netloc
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            problem = f"HTTP {error.code}: {error.read().decode('utf-8', 'replace')[:300]}"
            if error.code < 500:
                break  # asking again would give the same answer
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            problem = str(error)
        if attempt < attempts:
            time.sleep(5 * attempt)
    raise TrackerError(f"{host} did not answer properly. {problem}")


def fetch_month(origin, month, first_day, min_nights, max_nights):
    """All round trips leaving in one month, cheapest one per destination."""
    year, number = map(int, month.split("-"))
    start = max(first_day, date(year, number, 1))
    end = date(year, number, calendar.monthrange(year, number)[1])
    params = {
        "departureAirportIataCode": origin,
        "outboundDepartureDateFrom": start,
        "outboundDepartureDateTo": end,
        "inboundDepartureDateFrom": start,
        "inboundDepartureDateTo": end + timedelta(days=max_nights),
        "durationFrom": min_nights,
        "durationTo": max_nights,
        "market": "en-gb",
        "currency": "EUR",
    }
    trips, page = [], 0
    for _ in range(MAX_PAGES):
        query = urllib.parse.urlencode({**params, "pageNumber": page})
        answer = http_json(urllib.request.Request(
            f"{FARES_URL}?{query}", headers={"User-Agent": USER_AGENT}))
        trips += parse_trips(answer)
        next_page = answer.get("nextPage")
        if not answer["fares"] or next_page is None or next_page <= page:
            break
        page = next_page
    return trips


def open_issue(title, body, repo, token):
    owner = repo.split("/")[0]
    api = setting("GITHUB_API_URL", "https://api.github.com")
    # One attempt only: a retry after a lost answer could open the issue twice.
    http_json(urllib.request.Request(
        f"{api}/repos/{repo}/issues",
        # The mention is what makes GitHub notify the owner.
        data=json.dumps({"title": title, "body": f"@{owner}\n\n{body}"}).encode("utf-8"),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    ), attempts=1)


# ---------- choosing deals ----------

def parse_trips(answer):
    if not isinstance(answer, dict) or not isinstance(answer.get("fares"), list):
        raise TrackerError(f"Unexpected answer from Ryanair: {str(answer)[:300]}")
    try:
        return [{
            "code": fare["outbound"]["arrivalAirport"]["iataCode"],
            "name": fare["outbound"]["arrivalAirport"]["name"],
            "country": fare["outbound"]["arrivalAirport"]["countryName"],
            "out": fare["outbound"]["departureDate"],
            "back": fare["inbound"]["departureDate"],
            "price": float(fare["summary"]["price"]["value"]),
        } for fare in answer["fares"]]
    except (KeyError, TypeError, ValueError) as error:
        raise TrackerError(f"Ryanair changed its answer format: {error!r}") from None


def cheapest_per_destination(trips):
    best = {}
    for trip in trips:
        if trip["code"] not in best or trip["price"] < best[trip["code"]]["price"]:
            best[trip["code"]] = trip
    return sorted(best.values(), key=lambda t: t["price"])


def pick_deals(trips, alerted, max_price, min_drop):
    """Trips cheap enough, and new or at least min_drop cheaper than last time."""
    deals = []
    for trip in trips:
        if trip["price"] > max_price:
            alerted.pop(trip["code"], None)  # expensive again: a future drop is news
            continue
        previous = alerted.get(trip["code"])
        if previous is None or trip["price"] <= previous - min_drop:
            deals.append(trip)
    return deals


# ---------- output ----------

def nice_date(stamp):
    day = date.fromisoformat(stamp[:10])
    return f"{day:%a} {day.day} {day:%b %Y} {stamp[11:16]}"


def booking_link(origin, trip):
    return "https://www.ryanair.com/gb/en/trip/flights/select?" + urllib.parse.urlencode({
        "adults": 1, "teens": 0, "children": 0, "infants": 0,
        "dateOut": trip["out"][:10], "dateIn": trip["back"][:10], "isReturn": "true",
        "originIata": origin, "destinationIata": trip["code"],
    })


def format_table(deals, origin):
    rows = ["| Destination | Price | Leave | Return | |", "|---|---|---|---|---|"]
    for deal in deals:
        rows.append(f"| {deal['name']}, {deal['country']} | €{deal['price']:.2f} "
                    f"| {nice_date(deal['out'])} | {nice_date(deal['back'])} "
                    f"| [Book]({booking_link(origin, deal)}) |")
    return "\n".join(rows)


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except ValueError:
            print("state.json is damaged, starting fresh", file=sys.stderr)
    return {}


# ---------- main ----------

def run(today=None):
    first_day = (today or date.today()) + timedelta(days=1)
    origin = setting("ORIGIN", "ATH").upper()
    max_price = number_setting("MAX_PRICE", 80, float)
    min_drop = number_setting("MIN_DROP", 5, float)
    min_nights = number_setting("MIN_NIGHTS", 2)
    max_nights = number_setting("MAX_NIGHTS", 7)
    if min_nights > max_nights:
        raise TrackerError("MIN_NIGHTS is larger than MAX_NIGHTS")
    months = months_to_check(setting("MONTHS"), number_setting("MONTHS_AHEAD", 6), first_day)
    repo, token = setting("GITHUB_REPOSITORY"), setting("GITHUB_TOKEN")

    found = []
    for month in months:
        trips = fetch_month(origin, month, first_day, min_nights, max_nights)
        print(f"{month}: {len(trips)} destinations")
        found += trips
    if not found:
        raise TrackerError("Ryanair returned no trips at all, something may have changed")

    alerted = load_state().get("alerted", {}) if token else {}
    deals = pick_deals(cheapest_per_destination(found), alerted, max_price, min_drop)
    if deals:
        title = (f"Flights from {origin}: {deals[0]['name']} €{deals[0]['price']:.2f}"
                 + (f" and {len(deals) - 1} more" if len(deals) > 1 else ""))
        print(f"\n{title}")
        for deal in deals:
            print(f"  €{deal['price']:>6.2f}  {deal['name']}: "
                  f"{nice_date(deal['out'])} to {nice_date(deal['back'])}")
    else:
        print(f"Nothing new at or below €{max_price:.2f}")

    if not (repo and token):
        print("\nNot running on GitHub Actions: only printing, no alert sent")
        return
    if deals:
        open_issue(title, format_table(deals, origin), repo, token)
        print("\nIssue opened")
    # Saved only after the alert worked, so a failed alert is tried again.
    alerted.update({deal["code"]: deal["price"] for deal in deals})
    STATE_FILE.write_text(json.dumps({"alerted": alerted}, indent=2, sort_keys=True),
                          encoding="utf-8")


def main():
    try:
        run()
    except TrackerError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
