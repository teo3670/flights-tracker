# Flights tracker

Sends a phone notification when a round trip from Athens to anywhere gets cheap.
Plain Python 3.9 or newer, no packages to install.

## Where the prices come from

Skyscanner gives its official API only to approved businesses. This script uses
[Flights Scraper Sky](https://rapidapi.com/ntd119/api/flights-sky), an unofficial
service that returns Skyscanner prices. It can change or stop at any time. Prices are
estimates, so always check them on Skyscanner before booking.

## Setup

1. Create a RapidAPI account, open the link above and subscribe to the **Basic** plan
   ($0, 50 requests per month). Copy your `X-RapidAPI-Key`.
2. Install the [ntfy](https://ntfy.sh) app on your phone and subscribe to a topic with a
   long random name. Topics are public to anyone who knows the name.
3. Copy `.env.example` to `.env` and fill in `RAPIDAPI_KEY` and `NTFY_TOPIC`.

## Run

    python3 flight_tracker.py --test-notification   # is the phone connected?
    python3 flight_tracker.py --dry-run             # real prices, nothing sent
    python3 flight_tracker.py                       # the real thing

A dry run also spends requests from your quota.

## Run every day for free with GitHub Actions

In the repository open Settings, Secrets and variables, Actions:

* Secrets: `RAPIDAPI_KEY`, `NTFY_TOPIC`, `NTFY_TOKEN`
* Variables (optional): `MAX_PRICE`, `MIN_DROP`, `MONTHS`, `MONTHLY_REQUESTS`

ntfy limits anonymous messages per IP address, and GitHub machines share addresses, so
without a token alerts can fail with HTTP 429. Create a free account on ntfy.sh, make an
access token in the Account page and save it as `NTFY_TOKEN`.

The schedule works only from the default branch. In a public repository GitHub pauses it
after 60 days without activity, and you can turn it back on in the Actions tab.

## Quota

One daily check uses about 30 of the 50 free requests. The rest go to city details. Each
extra month in `MONTHS` adds one request per run, so with two or more months run it less
often. Local runs and GitHub Actions count separately, so avoid using both every day.

## Tests

    python3 -m unittest discover tests
