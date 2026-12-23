# Flights tracker

Finds cheap Ryanair round trips from Athens to anywhere and tells you by email.
No keys, no accounts besides GitHub, and no packages to install (Python 3.9 or newer).

## How it works

Every day GitHub Actions runs `flight_tracker.py`. It asks Ryanair for the cheapest round
trip to every destination in the next 6 months. When something new costs €60 or less, it
opens an issue in this repository that mentions the owner, and GitHub emails it.

You hear about the same destination again only if it gets at least €5 cheaper, or if it
goes above your limit and comes back.

Prices come from the search behind the Ryanair website. It is not an official API, so it
can change without warning. Always check the final price before booking.

## Try it

    python3 flight_tracker.py
    MAX_PRICE=40 python3 flight_tracker.py

On your computer it only prints the deals. To send a real alert, open the Actions tab,
choose "Track flight prices" and press "Run workflow".

## Settings

All optional. In the repository open Settings, Secrets and variables, Actions, Variables.

| Name | Default | Meaning |
|---|---|---|
| `MAX_PRICE` | 60 | Alert at or below this price in euros, both ways together |
| `MIN_DROP` | 5 | How much cheaper it must get to alert again |
| `MIN_NIGHTS` | 2 | Shortest stay |
| `MAX_NIGHTS` | 7 | Longest stay |
| `MONTHS_AHEAD` | 6 | How many months to search, starting now |
| `MONTHS` | empty | Search only these months, such as `2027-02,2027-03` |

## Good to know

* No email? Check that email is on for "Participating, @mentions and custom" at
  https://github.com/settings/notifications.
* The schedule works only from the default branch. In a public repository GitHub pauses it
  after 60 days without activity, and you can turn it back on in the Actions tab.

## Tests

    python3 -m unittest discover tests
