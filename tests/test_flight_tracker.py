import copy
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import flight_tracker as ft

# Trimmed copy of the sample answer published in the API documentation.
SAMPLE = json.loads((ROOT / "tests/fixtures/everywhere.json").read_text())


def place(price, id="1"):
    return {"id": id, "code": "IT", "name": "Italy", "price": price, "direct": True}


class ParsingTests(unittest.TestCase):
    def test_price(self):
        for text, value in {"€18": 18, "€1,234": 1234, "19.99 €": 19.99, "": None}.items():
            self.assertEqual(ft.parse_price(text), value)

    def test_sample_answer(self):
        places = ft.parse_places(SAMPLE, "everywhereDestination")
        self.assertEqual(places[0]["name"], "United States")
        self.assertEqual(places[0]["price"], 18)
        self.assertEqual(places, sorted(places, key=lambda p: p["price"]))

    def test_unexpected_answer(self):
        for bad in ({"message": "blocked"}, {"data": None}, []):
            with self.assertRaises(ft.TrackerError):
                ft.parse_places(bad, "everywhereDestination")

    def test_months(self):
        today = date(2027, 2, 10)
        self.assertEqual(ft.parse_months("", today), [""])
        self.assertEqual(ft.parse_months("2027-01, 2027-02", today), ["2027-02"])
        for bad in ("2027-13", "2027-01"):
            with self.assertRaises(ft.TrackerError):
                ft.parse_months(bad, today)


class DealTests(unittest.TestCase):
    def test_only_new_or_cheaper(self):
        def keys(price, alerted):
            return len(ft.pick_deals([place(price)], "", alerted, 60, 5))
        self.assertEqual(keys(61, {}), 0)
        self.assertEqual(keys(60, {}), 1)
        self.assertEqual(keys(47, {"any:1": 50}), 0)
        self.assertEqual(keys(45, {"any:1": 50}), 1)

    def test_expensive_again_resets(self):
        alerted = {"any:1": 50}
        ft.pick_deals([place(90)], "", alerted, 60, 5)
        self.assertEqual(alerted, {})


class NotificationTests(unittest.TestCase):
    def test_request(self):
        for token, header in (("", None), ("tk_x", "Bearer tk_x")):
            with mock.patch.dict(os.environ, {"NTFY_TOKEN": token}, clear=True), \
                    mock.patch.object(ft, "http_json") as http:
                ft.send_notification("topic", "Title", "Italy €30", "https://x")
            request = http.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), header)
            self.assertEqual(json.loads(request.data)["message"], "Italy €30")


class RunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state.json"
        env = {"RAPIDAPI_KEY": "k", "NTFY_TOPIC": "t", "MAX_PRICE": "20"}
        cities = copy.deepcopy(SAMPLE)
        cities["data"]["countryDestination"] = cities["data"].pop("everywhereDestination")
        self.search = mock.Mock(side_effect=lambda *a: cities if len(a) > 4 else SAMPLE)
        self.send = mock.Mock()
        for patch in (mock.patch.object(ft, "STATE_FILE", self.state),
                      mock.patch.object(ft, "search", self.search),
                      mock.patch.object(ft, "send_notification", self.send),
                      mock.patch("builtins.print"),
                      mock.patch.dict(os.environ, env, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def saved(self):
        return json.loads(self.state.read_text())

    def test_alerts_once(self):
        ft.run(today=date(2027, 2, 1))
        ft.run(today=date(2027, 2, 2))
        self.send.assert_called_once()
        self.assertIn("United States: €18 direct", self.send.call_args.args[2])

    def test_failed_send_is_retried(self):
        self.send.side_effect = [ft.TrackerError("down"), None]
        with self.assertRaises(ft.TrackerError):
            ft.run(today=date(2027, 2, 1))
        self.assertEqual(self.saved()["alerted"], {})
        ft.run(today=date(2027, 2, 1))
        self.assertTrue(self.saved()["alerted"])

    def test_dry_run_sends_nothing(self):
        ft.run(dry_run=True, today=date(2027, 2, 1))
        self.send.assert_not_called()
        self.assertEqual(self.saved()["alerted"], {})

    def test_city_failure_keeps_alert(self):
        def search(*args):
            if len(args) > 4:
                raise ft.TrackerError("no cities")
            return SAMPLE
        self.search.side_effect = search
        ft.run(today=date(2027, 2, 1))
        self.send.assert_called_once()

    def test_a_full_month_of_daily_runs_fits_the_free_plan(self):
        for day in range(1, 32):
            state = self.saved() if self.state.exists() else {}
            state["alerted"] = {}  # worst case: new deals every single day
            self.state.write_text(json.dumps(state))
            ft.run(today=date(2027, 3, day))
        self.assertLessEqual(self.saved()["requests"], 50)
        self.assertEqual(self.send.call_count, 31)

    def test_budget_stops_requests_and_resets(self):
        self.state.write_text(json.dumps({"quota_month": "2027-02", "requests": 50}))
        with self.assertRaises(ft.TrackerError):
            ft.run(today=date(2027, 2, 28))
        self.search.assert_not_called()
        ft.run(today=date(2027, 3, 1))
        self.search.assert_called()


if __name__ == "__main__":
    unittest.main()
