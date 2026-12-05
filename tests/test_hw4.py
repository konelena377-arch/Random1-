"""Проверки ДЗ-4 на контролируемых ответах ЦБ"""

import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from prime.hw4 import main, report_rows, variant_week
from prime.hw4_rates import open_cache, parse_rate
from prime.hw4_storage import boundaries, compare_rows, fill_days, payment_reader


def make_xml(value="50,00", unit="0,50"):
    return f"""
    <ValCurs Date="24.04.2025">
        <Valute>
            <CharCode>JPY</CharCode>
            <Nominal>100</Nominal>
            <Value>{value}</Value>
            <VunitRate>{unit}</VunitRate>
        </Valute>
    </ValCurs>
    """.encode("utf-8")


def make_response(status=200, content=None):
    return SimpleNamespace(
        status_code=status,
        content=make_xml() if content is None else content, )


class RateChecks(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = self.enterContext(closing(open_cache(Path(folder) / "rates.sqlite3")))
        first, self.currency = variant_week(18)
        self.payments = fill_days([(first, 12, 10, 12345)], first, 7)
        self.day = "24/04/2025"
        self.calls = []
        self.delays = []

    def run_report(self, status=200, unit="0,5"):
        def get(url, *, params, timeout):
            request_day = params["date_req"]
            self.calls.append(request_day)
            self.assertEqual(timeout, 10)
            code = status if request_day == self.day else 200
            current_unit = unit if request_day == self.day else "0,5"
            value = "25" if current_unit == "0,25" else "50"
            xml = f"""<ValCurs Date="23.04.2025"><Valute>
                <CharCode>JPY</CharCode><Nominal>100</Nominal><Value>{value}</Value>
                <VunitRate>{current_unit}</VunitRate></Valute></ValCurs>"""
            return SimpleNamespace(status_code=code, content=xml.encode())

        self.get = get
        return list(report_rows(self.payments, self.db, self.currency,
                                get=get, pause=self.delays.append))

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM rates").fetchone()[0]

    def test_temporary_failure_and_recovery(self):
        failed = self.run_report(status=503)
        self.assertEqual(len(failed), 7)
        self.assertEqual(len(self.calls), 9)
        self.assertEqual(self.calls.count(self.day), 3)
        self.assertEqual(self.delays, [0.5, 1.0])
        self.assertEqual(self.count(), 6)
        self.assertEqual(failed[0][7], "")
        self.assertEqual(failed[0][8], "HTTP 503")

        self.calls.clear()
        recovered = self.run_report()
        self.assertEqual(self.calls, [self.day])
        self.assertEqual(self.count(), 7)
        self.assertEqual(recovered[0][7], "246.90")

        self.calls.clear()
        cached = self.run_report()
        self.assertEqual(self.calls, [])
        self.assertEqual(cached, recovered)

    def test_403_one_attempt_and_rubles_remain(self):
        with self.assertLogs("prime.hw4_rates", level="WARNING") as logs:
            report = self.run_report(403)
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(self.calls.count(self.day), 1)
        self.assertEqual(len(self.calls), 7)
        self.assertEqual(self.delays, [])
        self.assertEqual(self.count(), 6)
        self.assertEqual(len(report), 7)
        self.assertEqual(report[0][3], 12345)
        self.assertEqual(report[0][-2:], ("", "HTTP 403"))

    def test_refresh_rate(self):
        from prime.hw4_rates import get_rate

        original = self.run_report()
        self.assertEqual(original[0][7], "246.90")
        self.assertEqual(self.count(), 7)

        self.run_report(unit="0,25")
        self.calls.clear()

        get_rate(
            self.db, date(2025, 4, 24), self.currency,
            refresh=True, get=self.get, pause=self.delays.append, )

        self.assertEqual(self.calls, [self.day])
        self.assertEqual(self.count(), 7)

        self.calls.clear()
        updated = self.run_report()
        self.assertEqual(updated[0][7], "493.80")
        self.assertEqual(updated[0][:5], original[0][:5])
        self.assertEqual(updated[1:], original[1:])
        self.assertEqual(self.calls, [])


class StorageChecks(unittest.TestCase):
    def test_week_bounds_zeros_and_first_mismatch(self):
        first, currency = variant_week(18)
        self.assertEqual(currency, "JPY")
        start, stop = boundaries(first, 7)
        self.assertEqual(start.isoformat(), "2025-04-24T00:00:00+00:00")
        self.assertEqual(stop.isoformat(), "2025-05-01T00:00:00+00:00")
        rows = fill_days([(first, 4, 3, 12500)], first, 7)
        self.assertEqual(rows[-1], ("2025-04-30", 0, 0, 0))
        compare_rows(rows, rows)
        with self.assertRaisesRegex(ValueError, "2025-04-24"):
            compare_rows(rows, fill_days([], first, 7))


    def test_rate_per_unit(self):
        effective, rate = parse_rate(make_xml(), "JPY")
        self.assertEqual(effective, "2025-04-24")
        self.assertEqual(rate, "0.50")

        effective, rate = parse_rate(make_xml(unit=""), "JPY")
        self.assertEqual(effective, "2025-04-24")
        self.assertEqual(rate, "0.50")

    def test_clickhouse_https_uses_bound_utc_dates(self):
        env = {
            "CH_HOST": "example.invalid",
            "CH_PORT": "8443",
            "CH_DATABASE": "prime",
            "CH_USER": "test",
            "CH_PASSWORD": "fake-secret",}
        with patch.dict("os.environ", env), patch("requests.Session") as session_type:
            session = session_type.return_value.__enter__.return_value
            response = session.post.return_value
            response.status_code = 200
            response.json.return_value = {"data": [["2025-04-24", "4", "3", "12500"]]}
            first = date(2025, 4, 24)
            with payment_reader("clickhouse") as read:
                rows = fill_days(read(*boundaries(first, 7)), first, 7)

        response.raise_for_status.assert_called_once()
        (url,), options = session.post.call_args
        self.assertEqual(url, "https://example.invalid:8443/")
        self.assertEqual(session.auth, ("test", "fake-secret"))
        self.assertEqual(options["params"], {
            "database": "prime",
            "param_start": "2025-04-24 00:00:00",
            "param_stop": "2025-05-01 00:00:00", })
        self.assertIn(b"{start:DateTime('UTC')}", options["data"])
        self.assertNotIn(b"2025-04-24", options["data"])
        self.assertFalse(options["allow_redirects"])
        self.assertEqual(rows[0], ("2025-04-24", 4, 3, 12500))


if __name__ == "__main__":
    unittest.main()
