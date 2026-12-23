import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import date
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import flight_tracker as ft

# First three fares of a real answer from Ryanair.
SAMPLE = json.loads((ROOT / "tests/fixtures/ryanair.json").read_text(encoding="utf-8"))


def trip(price, code="BGY", name="Milan"):
    return {"code": code, "name": name, "country": "Italy", "price": price,
            "out": "2027-02-09T19:00:00", "back": "2027-02-12T10:35:00"}


class ParsingTests(unittest.TestCase):
    def test_real_answer(self):
        trips = ft.parse_trips(SAMPLE)
        self.assertEqual(len(trips), 3)
        for found, fare in zip(trips, SAMPLE["fares"]):
            legs = fare["outbound"]["price"]["value"] + fare["inbound"]["price"]["value"]
            self.assertAlmostEqual(found["price"], legs, places=2)  # both ways

    def test_unexpected_answer(self):
        for bad in ({"code": "InvalidLimit"}, [], {"fares": [{}]}):
            with self.assertRaises(ft.TrackerError):
                ft.parse_trips(bad)

    def test_months(self):
        day = date(2026, 12, 24)
        self.assertEqual(ft.months_to_check("", 3, day), ["2026-12", "2027-01", "2027-02"])
        self.assertEqual(ft.months_to_check("2027-03, 2026-11", 3, day), ["2027-03"])
        for bad in ("2027-13", "2026-11"):
            with self.assertRaises(ft.TrackerError):
                ft.months_to_check(bad, 3, day)


class FetchTests(unittest.TestCase):
    def test_reads_every_page(self):
        pages = [{**SAMPLE, "nextPage": 1}, {**SAMPLE, "nextPage": None}]
        with mock.patch.object(ft, "http_json", side_effect=pages) as http:
            trips = ft.fetch_month("ATH", "2026-12", date(2026, 12, 24), 2, 7)
        self.assertEqual(len(trips), 6)
        queries = [parse_qs(urlsplit(c.args[0].full_url).query) for c in http.call_args_list]
        self.assertEqual([q["pageNumber"] for q in queries], [["0"], ["1"]])
        self.assertEqual(queries[0]["outboundDepartureDateFrom"], ["2026-12-24"])
        self.assertEqual(queries[0]["inboundDepartureDateTo"], ["2027-01-07"])

    def test_retries_network_errors(self):
        request = ft.urllib.request.Request("https://example.com")
        with mock.patch.object(ft.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("down")) as opened, \
                mock.patch.object(ft.time, "sleep"):
            with self.assertRaises(ft.TrackerError):
                ft.http_json(request)
        self.assertEqual(opened.call_count, 3)


class DealTests(unittest.TestCase):
    def test_only_new_or_cheaper(self):
        for price, alerted, expected in ((61, {}, 0), (60, {}, 1),
                                         (47, {"BGY": 50}, 0), (45, {"BGY": 50}, 1)):
            self.assertEqual(len(ft.pick_deals([trip(price)], alerted, 60, 5)), expected)

    def test_expensive_again_resets(self):
        alerted = {"BGY": 50}
        ft.pick_deals([trip(90)], alerted, 60, 5)
        self.assertEqual(alerted, {})

    def test_cheapest_dates_win(self):
        trips = ft.cheapest_per_destination([trip(50), trip(30), trip(40, "PFO")])
        self.assertEqual([(t["code"], t["price"]) for t in trips], [("BGY", 30), ("PFO", 40)])


class RunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state.json"
        self.issue = mock.Mock()
        env = {"GITHUB_REPOSITORY": "someone/repo", "GITHUB_TOKEN": "t", "MAX_PRICE": ""}
        for patch in (mock.patch.object(ft, "STATE_FILE", self.state),
                      mock.patch.object(ft, "fetch_month", return_value=[trip(34.98)]),
                      mock.patch.object(ft, "open_issue", self.issue),
                      mock.patch("builtins.print"),
                      mock.patch.dict(os.environ, env, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_alerts_once(self):
        ft.run(date(2027, 1, 1))
        ft.run(date(2027, 1, 2))
        self.issue.assert_called_once()
        title, body = self.issue.call_args.args[:2]
        self.assertEqual(title, "Flights from ATH: Milan €34.98")
        self.assertIn("| Tue 9 Feb 2027 19:00 | Fri 12 Feb 2027 10:35 |", body)

    def test_failed_alert_is_retried(self):
        self.issue.side_effect = [ft.TrackerError("down"), None]
        with self.assertRaises(ft.TrackerError):
            ft.run(date(2027, 1, 1))
        ft.run(date(2027, 1, 1))
        self.assertEqual(self.issue.call_count, 2)

    def test_local_run_only_prints(self):
        del os.environ["GITHUB_TOKEN"]
        ft.run(date(2027, 1, 1))
        self.issue.assert_not_called()
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
