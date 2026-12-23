#!/usr/bin/env python3
"""Notify me about cheap round trips from Athens to anywhere.

Flow of one run:
  1. Ask for the cheapest round trip price to every country (1 request).
  2. Keep the ones at or below MAX_PRICE that were not already announced.
  3. If the monthly quota allows it, look up the cheapest cities there.
  4. Send one phone notification through ntfy and remember what was sent.

Uses only the Python standard library, so there is nothing to install.
"""

import argparse
import calendar
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "state.json"
API_HOST = "flights-sky.p.rapidapi.com"
MAX_LINES = 12  # destinations listed in one notification


class TrackerError(Exception):
    """A problem worth showing to the user as a plain message."""


# ---------- settings ----------

def load_dotenv(path):
    """Read KEY=value lines into the environment. Real variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def setting(name, default=""):
    # GitHub Actions passes unset variables as "", so treat that as missing.
    return os.environ.get(name, "").strip() or default


def number_setting(name, default):
    raw = setting(name, str(default))
    try:
        return float(raw)
    except ValueError:
        raise TrackerError(f"{name} must be a number, got {raw!r}") from None


def parse_months(raw, today):
    """'2027-02,2027-03' -> list of months. Empty means any time ([''])."""
    months = [m.strip() for m in raw.split(",") if m.strip()]
    for month in months:
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            raise TrackerError(f"MONTHS must look like 2027-02,2027-03, got {month!r}")
    if not months:
        return [""]
    upcoming = [m for m in months if m >= today.strftime("%Y-%m")]
    if not upcoming:
        raise TrackerError("Every month in MONTHS is in the past, please update it")
    return upcoming


# ---------- network ----------

def http_json(request):
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")[:300]
        hint = {
            401: " (check RAPIDAPI_KEY)",
            403: " (are you subscribed to the API on RapidAPI?)",
            429: " (limit reached; for ntfy, set NTFY_TOKEN)",
        }.get(error.code, "")
        host = urllib.parse.urlsplit(request.full_url).netloc
        raise TrackerError(f"{host} answered HTTP {error.code}{hint}: {body}") from None
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise TrackerError(f"Request failed: {error}") from None


def search(origin, month, currency, api_key, to_entity=""):
    """Cheapest round trips to every country, or to the cities of one country."""
    params = {
        "fromEntityId": origin,
        "type": "roundtrip",
        "market": "GR",
        "locale": "en-GB",
        "currency": currency,
    }
    if to_entity:
        params["toEntityId"] = to_entity
    if month:
        params["year"], params["month"] = month.split("-")
    url = f"https://{API_HOST}/flights/search-everywhere?{urllib.parse.urlencode(params)}"
    return http_json(urllib.request.Request(url, headers={
        "x-rapidapi-key": api_key,
        "x-rapidapi-host": API_HOST,
        "User-Agent": "flight-tracker/1.0",
    }))


def send_notification(topic, title, message, link):
    body = {"topic": topic, "title": title, "message": message,
            "tags": ["airplane"], "click": link}
    headers = {"Content-Type": "application/json", "User-Agent": "flight-tracker/1.0"}
    token = setting("NTFY_TOKEN")
    if token:  # limits then count per account, not per shared IP address
        headers["Authorization"] = f"Bearer {token}"
    http_json(urllib.request.Request(
        setting("NTFY_SERVER", "https://ntfy.sh"),
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
    ))


# ---------- understanding the answer ----------

def parse_price(text):
    """'€1,234' -> 1234.0 (the en-GB locale uses a comma for thousands)."""
    match = re.search(r"\d[\d,]*(?:\.\d+)?", str(text))
    return float(match.group().replace(",", "")) if match else None


def parse_places(payload, section):
    """Return [{id, code, name, price, direct}], cheapest first."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get(section), dict):
        message = payload.get("message") if isinstance(payload, dict) else payload
        raise TrackerError(f"Unexpected API answer, no {section!r} section: {message}")
    places = {}
    for result in data[section].get("results") or []:
        content = result.get("content") or {}
        location = content.get("location") or {}
        quote = (content.get("flightQuotes") or {}).get("cheapest") or {}
        price = parse_price(quote.get("price", ""))
        if price is None or not location.get("id"):
            continue  # adverts, or places without a known price
        place = {
            "id": location["id"],
            "code": location.get("skyCode", ""),
            "name": location.get("name", "?"),
            "price": price,
            "direct": bool(quote.get("direct")),
        }
        if place["id"] not in places or price < places[place["id"]]["price"]:
            places[place["id"]] = place
    return sorted(places.values(), key=lambda p: p["price"])


def pick_deals(places, month, alerted, max_price, min_drop):
    """Places cheap enough, and new or at least min_drop cheaper than last time."""
    deals = []
    for place in places:
        key = f"{month or 'any'}:{place['id']}"
        if place["price"] > max_price:
            alerted.pop(key, None)  # expensive again: a future drop is news
            continue
        previous = alerted.get(key)
        if previous is None or place["price"] <= previous - min_drop:
            deals.append({**place, "month": month, "key": key})
    return deals


# ---------- quota and memory ----------

def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except ValueError:
            print("state.json is damaged, starting fresh", file=sys.stderr)
    return {}


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def use_request(state, today, budget):
    """Count one request, or stop when this month's budget is spent."""
    month = today.strftime("%Y-%m")
    if state.get("quota_month") != month:
        state["quota_month"], state["requests"] = month, 0
    if state["requests"] >= budget:
        raise TrackerError(f"Monthly budget of {budget:.0f} requests is used up")
    state["requests"] += 1


def can_spare_request(state, today, budget, per_day):
    """True if an extra request still leaves enough for the daily checks."""
    days_left = calendar.monthrange(today.year, today.month)[1] - today.day
    return state["requests"] + 1 + days_left * per_day <= budget


# ---------- message ----------

def skyscanner_link(origin, code=""):
    if code:
        path = f"flights/{origin}/{code}/"
    else:
        path = f"flights-from/{origin}/"
    return f"https://www.skyscanner.net/transport/{path.lower()}?rtn=1"


def money(price, currency):
    amount = f"{price:.0f}" if price == int(price) else f"{price:.2f}"
    return f"€{amount}" if currency == "EUR" else f"{amount} {currency}"


def format_message(deals, currency):
    lines = []
    for deal in deals[:MAX_LINES]:
        line = f"{deal['name']}: {money(deal['price'], currency)}"
        if deal["direct"]:
            line += " direct"
        if deal["month"]:
            line += f" ({deal['month']})"
        if deal.get("cities"):
            line += "\n   " + ", ".join(
                f"{c['name']} {money(c['price'], currency)}" for c in deal["cities"])
        lines.append(line)
    if len(deals) > MAX_LINES:
        lines.append(f"...and {len(deals) - MAX_LINES} more")
    return "\n".join(lines)


# ---------- main ----------

def run(dry_run=False, today=None):
    today = today or date.today()
    api_key = setting("RAPIDAPI_KEY")
    topic = setting("NTFY_TOPIC")
    if not api_key:
        raise TrackerError("RAPIDAPI_KEY is not set, see README.md")
    if not topic and not dry_run:
        raise TrackerError("NTFY_TOPIC is not set, see README.md")

    origin = setting("ORIGIN", "ATH")
    currency = setting("CURRENCY", "EUR").upper()
    max_price = number_setting("MAX_PRICE", 60)
    min_drop = number_setting("MIN_DROP", 5)
    budget = number_setting("MONTHLY_REQUESTS", 50)
    months = parse_months(setting("MONTHS"), today)

    state = load_state()
    alerted = state.setdefault("alerted", {})
    try:
        deals = []
        for month in months:
            use_request(state, today, budget)
            places = parse_places(search(origin, month, currency, api_key),
                                  "everywhereDestination")
            if not places:
                raise TrackerError("The API returned no prices, try again later")
            print(f"{month or 'Any time'}: {len(places)} destinations, cheapest "
                  f"{places[0]['name']} {money(places[0]['price'], currency)}")
            deals += pick_deals(places, month, alerted, max_price, min_drop)
        deals.sort(key=lambda d: d["price"])

        if not deals:
            print(f"Nothing new at or below {money(max_price, currency)}")
            return

        for deal in deals[:MAX_LINES]:
            if not can_spare_request(state, today, budget, len(months)):
                break
            use_request(state, today, budget)
            try:
                deal["cities"] = parse_places(
                    search(origin, deal["month"], currency, api_key, deal["id"]),
                    "countryDestination")[:3]
            except TrackerError as error:
                # Cities are a bonus: never lose the alert because of them.
                print(f"No city details for {deal['name']}: {error}", file=sys.stderr)
                break

        best = deals[0]
        title = f"Round trips from {origin}, from {money(best['price'], currency)}"
        message = format_message(deals, currency)
        print(f"\n{title}\n{message}")
        if dry_run:
            print("\nDry run: nothing sent")
            return
        link = skyscanner_link(origin, best["code"] if len(deals) == 1 else "")
        send_notification(topic, title, message, link)
        # Remember only after sending worked, so a failed alert is retried.
        alerted.update({deal["key"]: deal["price"] for deal in deals})
        print("\nNotification sent")
    finally:
        save_state(state)  # requests were spent even if something failed


def main():
    parser = argparse.ArgumentParser(description="Cheap round trips from Athens to anywhere")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true",
                       help="check real prices but only print the result")
    group.add_argument("--test-notification", action="store_true",
                       help="send a test message to your phone, no flight search")
    args = parser.parse_args()
    load_dotenv(HERE / ".env")
    try:
        if args.test_notification:
            topic = setting("NTFY_TOPIC")
            if not topic:
                raise TrackerError("NTFY_TOPIC is not set, see README.md")
            send_notification(topic, "Flight tracker test", "It works!",
                              skyscanner_link(setting("ORIGIN", "ATH")))
            print("Test notification sent")
        else:
            run(dry_run=args.dry_run)
    except TrackerError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
