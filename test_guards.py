"""What a run may not do: lose a published day, wipe a feed, or hide that an input is old.

Offline. Prices are made up; the parts that would reach the network are replaced.
"""
from __future__ import annotations

import csv
import http.client
import http.server
import json
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

import breadth
import cvs
import eval as evaluation
import fear
import pcr
import premarket
import stress
import valuation
import website
import yearly

sys.path.insert(0, str(Path(__file__).parent / "artifact"))
import refresh  # noqa: E402

NY = "America/New_York"


def quiet(fn, *args, **kwargs):
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        return fn(*args, **kwargs)


class Scratch(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        # A test that starts the server must never reach the real copy.
        self.swap(stress, "BACKUP_DIR", self.tmp / "backup_dir.txt")

    def swap(self, owner, name, value) -> None:
        patcher = patch.object(owner, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)


class BuildTests(Scratch):
    """The real build(), on twelve years of invented prices."""

    def setUp(self) -> None:
        super().setUp()
        idx = pd.bdate_range("2014-01-01", "2026-12-23")
        rng = np.random.default_rng(5)
        market = rng.normal(0, .011, len(idx))
        self.prices = pd.DataFrame({t: 100 * np.exp(np.cumsum(market + rng.normal(0, .004, len(idx))))
                                    for t in stress.TICKERS}, index=idx)
        self.breadth = pd.DataFrame({"s5fi": rng.uniform(10, 90, len(idx)),
                                     "s5th": rng.uniform(10, 90, len(idx))}, index=idx)
        self.now = pd.Timestamp("2026-12-23 17:05", tz=NY)
        for name in ("SCORES", "META", "LEDGER"):
            self.swap(stress, name, self.tmp / getattr(stress, name).name)
        self.swap(stress, "download", lambda tickers, start: (self.prices.copy(), {}))
        self.swap(stress, "market_now", lambda: self.now)
        self.swap(stress, "MIN_CORR", 1.0)      # noise clears no bar; every candidate is let in
        self.swap(stress, "MIN_CAL", 500)
        self.swap(breadth, "load", lambda: self.breadth)
        self.swap(pcr, "load", lambda: pd.DataFrame({"total": pd.Series(dtype=float)}))
        self.swap(valuation, "load", pd.DataFrame)
        self.swap(stress.debt, "load", pd.DataFrame)
        for module in (premarket, yearly):
            self.swap(module, "snapshot", lambda: None)

    def build(self) -> dict:
        page = quiet(stress.build, SimpleNamespace(start=stress.START, lookback=252, bench=False, full=False))
        return json.loads(page.split('type="application/json">', 1)[1].split("</script>", 1)[0])

    def meta(self) -> dict:
        return json.loads(stress.META.read_text(encoding="utf-8"))

    def test_a_lost_session_stops_the_run_and_names_the_feed(self) -> None:
        self.build()
        before = stress.SCORES.read_bytes(), stress.META.read_bytes(), stress.LEDGER.read_bytes()
        self.prices.loc["2026-12-22", "XLU"] = np.nan
        with self.assertRaisesRegex(RuntimeError, r"2026-12-22 is already published.*XLU"):
            self.build()
        self.assertEqual(before, (stress.SCORES.read_bytes(), stress.META.read_bytes(),
                                  stress.LEDGER.read_bytes()), "a refused run wrote something")
        self.prices.loc["2026-12-22", "XLU"] = 100.0
        self.build()      # the feed healed, and so does the run

    def test_the_session_in_progress_is_shown_but_not_scored(self) -> None:
        self.now = pd.Timestamp("2026-12-23 11:03", tz=NY)
        page = self.build()
        self.assertEqual(page["reading"]["date"], "2026-12-22")
        self.assertEqual(self.meta()["data_as_of"], "2026-12-22")
        self.assertEqual(page["markets"][0]["date"], "2026-12-23", "the price card stays live")
        self.assertIn("22.12.2026", page["notice"])
        self.now = pd.Timestamp("2026-12-23 17:05", tz=NY)
        page = self.build()
        self.assertEqual(page["reading"]["date"], "2026-12-23")
        self.assertIsNone(page["notice"])

    def test_an_unfinished_row_from_an_older_version_is_not_a_lost_day(self) -> None:
        self.build()               # the 23rd, scored in full
        self.now = pd.Timestamp("2026-12-23 14:00", tz=NY)
        self.build()               # the same afternoon: the row goes, the run stands
        self.assertEqual(self.meta()["data_as_of"], "2026-12-22")
        self.prices = self.prices.drop(pd.Timestamp("2026-12-22"))
        with self.assertRaisesRegex(RuntimeError, "2026-12-22 .* the whole feed"):
            self.build()

    def test_an_old_input_is_said_on_the_page_and_in_the_meta_file(self) -> None:
        self.breadth = self.breadth.loc[:"2026-12-21"]
        page = self.build()
        late = self.meta()["late_inputs"]
        self.assertEqual([(x["input"], x["as_of"]) for x in late], [("breadth", "2026-12-21")])
        self.assertIn("רוחב השוק (עד 21.12)", page["notice"])

    def test_outcomes_are_counted_on_sessions_the_model_had_to_drop(self) -> None:
        self.prices.loc["2020-03-02":"2020-03-20", "UUP"] = np.nan
        self.prices.loc["2020-03-10", "^GSPC"] *= .5      # the fall sits inside the dropped weeks
        seen = {}
        real = stress.event_rate
        self.swap(stress, "event_rate", lambda spx, mss: seen.setdefault("spx", spx) is None or real(spx, mss))
        self.build()
        self.assertIn(pd.Timestamp("2020-03-10"), seen["spx"].index)
        self.assertTrue(stress.event_labels(seen["spx"]).loc["2020-02-28"])

    def test_the_ledger_only_grows(self) -> None:
        self.build()
        first = stress.LEDGER.read_text(encoding="utf-8")
        self.build()
        self.assertEqual(stress.LEDGER.read_text(encoding="utf-8"), first, "the same reading twice")
        self.prices.loc["2026-12-23"] *= 1.1
        self.prices.loc["2026-12-23", "^VIX"] *= 3
        self.build()
        text = stress.LEDGER.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(first) and len(text) > len(first), "an old line was touched")

    def test_an_outage_is_a_message_and_not_a_crash(self) -> None:
        self.prices[:] = np.nan
        self.prices.loc["2026-12-23", "^GSPC"] = 100.0    # what patches.csv leaves of a dead download
        with self.assertRaisesRegex(RuntimeError, "brought 1 S&P 500 closes"):
            self.build()


class FeedTests(Scratch):
    def feed(self, days: int = 200, end: str = "2026-12-22") -> pd.DataFrame:
        return pd.DataFrame({"v": range(days)}, index=pd.bdate_range(end=end, periods=days, name="date"),
                            dtype=float)

    def test_a_bad_download_leaves_the_cache_alone(self) -> None:
        path = self.tmp / "feed.csv"
        good = self.feed()
        cvs.save_feed(path, good)
        before = path.read_bytes()
        for bad in (good.iloc[:0], good.iloc[:-1], good.drop(good.index[-5]), good.iloc[-40:]):
            with self.assertRaises(RuntimeError):
                cvs.save_feed(path, bad)
            self.assertEqual(path.read_bytes(), before)
        # A new day is accepted, and so is a start that moved: membership decides it.
        cvs.save_feed(path, self.feed(195, "2026-12-23"))
        self.assertEqual(len(pd.read_csv(path)), 195)
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["feed.csv"], "a temporary file was left")

    def test_reanalysis_keeps_breadth_when_the_download_is_empty(self) -> None:
        self.swap(breadth, "CSV", self.tmp / "breadth.csv")
        cvs.save_feed(breadth.CSV, self.feed())
        self.swap(breadth, "members", lambda: [])
        self.swap(breadth, "build", lambda tickers, start: pd.DataFrame({"v": []}))
        self.swap(stress.debt, "fetch", lambda: (_ for _ in ()).throw(RuntimeError("off")))
        self.swap(pcr, "gather", lambda note=None: (0, 0))
        self.swap(fear, "gather", lambda: (0, 0))
        self.swap(stress, "build", lambda a, live=True: "page")
        said: list[str] = []
        stress.reanalyse(None, {}, said.append)
        self.assertEqual(len(pd.read_csv(breadth.CSV)), 200)
        self.assertTrue(any("keeping the cached file" in line for line in said), said)

    def test_an_outage_is_not_written_down_as_holidays(self) -> None:
        self.swap(pcr, "CSV", self.tmp / "pcr.csv")
        self.swap(pcr, "FIRST", str((pd.Timestamp.now() - pd.offsets.BDay(30)).date()))
        self.swap(pcr, "fetch_day", lambda day: None)
        self.assertEqual(pcr.gather(note=lambda m: None), (0, 0))
        self.assertFalse(pcr.CSV.exists(), "every day answered 403 and was recorded")
        day = (pd.Timestamp.now(tz=NY).normalize().tz_localize(None) - pd.offsets.BDay(20)).normalize()
        ratios = dict.fromkeys(pcr.KEEP.values(), 0.9)
        self.swap(pcr, "fetch_day", lambda d: None if d == day else ratios)
        pcr.gather(note=lambda m: None)
        stored = pd.read_csv(pcr.CSV, index_col=0, parse_dates=True)
        self.assertTrue(stored.loc[day].isna().all(), "one blank day among files is a holiday")

    def test_breadth_is_counted_on_finished_sessions_only(self) -> None:
        idx = pd.bdate_range(end="2026-12-23", periods=300)
        px = pd.DataFrame({("Close", f"T{i}"): 100.0 + np.arange(300) for i in range(310)}, index=idx)
        self.swap(breadth.yf, "download", lambda *a, **k: px)
        for hour, last in ((11, "2026-12-22"), (17, "2026-12-23")):
            self.swap(breadth, "market_now", lambda: pd.Timestamp(f"2026-12-23 {hour}:05", tz=NY))
            self.assertEqual(f"{breadth.build([], '').index[-1]:%Y-%m-%d}", last)

    def test_the_opening_history_takes_no_unfinished_day_and_no_short_answer(self) -> None:
        self.swap(premarket, "CACHE", self.tmp / "ohlc.csv")
        idx = pd.bdate_range(end="2026-12-23", periods=300, name="date")
        px = pd.DataFrame({"Open": 100.0, "Close": 101.0}, index=idx)
        import yfinance
        self.swap(yfinance, "download", lambda *a, **k: px)
        self.swap(premarket, "market_now", lambda: pd.Timestamp("2026-12-23 11:00", tz=NY))
        self.assertEqual(premarket.ohlc(offline=False).index[-1], pd.Timestamp("2026-12-22"))
        self.assertEqual(premarket.ohlc(offline=True).index[-1], pd.Timestamp("2026-12-22"))
        before = premarket.CACHE.read_bytes()
        px = px.iloc[-3:]
        with self.assertRaises(RuntimeError):
            premarket.ohlc(offline=False)
        self.assertEqual(premarket.CACHE.read_bytes(), before)

    def test_a_missing_history_file_is_an_error_the_server_can_catch(self) -> None:
        # SystemExit is not an Exception: it ended the daily clock without a word.
        self.swap(premarket, "CACHE", self.tmp / "absent.csv")
        with self.assertRaises(RuntimeError):
            premarket.ohlc(offline=True)
        self.swap(sys, "argv", ["premarket.py", "--offline"])
        self.assertEqual(quiet(premarket.main), 1)

    def test_an_empty_put_call_file_is_asked_for_again(self) -> None:
        self.swap(pcr, "CSV", self.tmp / "pcr.csv")
        self.swap(pcr, "FIRST", str((pd.Timestamp.now() - pd.offsets.BDay(3)).date()))
        ratios: list = []
        reply = SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"ratios": ratios})
        self.swap(pcr.requests, "get", lambda *a, **k: reply)
        self.assertEqual(pcr.gather(note=lambda m: None)[0], 0, "a file without the ratio was stored as a day")
        ratios.append({"name": "TOTAL PUT/CALL RATIO", "value": "0.9"})
        self.assertGreater(pcr.gather(note=lambda m: None)[0], 0)

    def test_a_short_workbook_does_not_replace_the_pe_history(self) -> None:
        self.swap(valuation, "CSV", self.tmp / "valuation.csv")
        months = pd.date_range("2000-01-01", periods=300, freq="MS", name="date")
        good = pd.DataFrame({"pe": 20.0}, index=months)
        self.swap(valuation, "fetch", lambda: good)
        self.swap(sys, "argv", ["valuation.py"])
        self.assertEqual(quiet(valuation.main), 0)
        before = valuation.CSV.read_bytes()
        good = good.iloc[-40:]
        self.assertEqual(quiet(valuation.main), 1)
        self.assertEqual(valuation.CSV.read_bytes(), before)

    def test_the_reading_uses_the_put_call_ratio_it_could_have_had(self) -> None:
        idx = pd.bdate_range("2024-01-01", periods=400)
        px = pd.DataFrame({t: 100.0 + np.arange(400) % 7 for t in stress.TICKERS}, index=idx)
        ratio = pd.Series(np.arange(400.0), index=idx)
        whole = stress.candidates(px, pc=ratio)["puts_heavy"]
        self.assertEqual(whole.iloc[-1], 398.0)
        # And the evening it is scored, before CBOE has posted the day, it reads the same.
        self.assertEqual(stress.candidates(px, pc=ratio.iloc[:-1])["puts_heavy"].iloc[-1], 398.0)

    def test_a_gap_in_the_put_call_ratio_is_not_filled_from_later_days(self) -> None:
        idx = pd.bdate_range("2024-01-01", periods=400)
        px = pd.DataFrame({t: 100.0 + np.arange(400) % 7 for t in stress.TICKERS}, index=idx)
        ratio = pd.Series(np.arange(400.0), index=idx).drop(idx[200:207])
        # The last ratio before the gap stands for five sessions, and then there is none.
        # The first one after it, 207.0, is read a session later like any other.
        got = stress.candidates(px, pc=ratio)["puts_heavy"].iloc[200:209]
        np.testing.assert_array_equal(got, [199.0] * 6 + [np.nan] * 2 + [207.0])


class ServiceTests(Scratch):
    def test_a_damaged_stamp_means_run_again(self) -> None:
        self.swap(stress, "STAMP", self.tmp / "stamp")
        for text in ("", "not a date"):
            stress.STAMP.write_text(text, encoding="utf-8")
            self.assertIsNone(stress.last_run())
        stress.STAMP.write_text("2026-12-23T17:01:13-05:00", encoding="utf-8")
        self.assertEqual(stress.last_run().hour, 17)

    def test_failed_runs_back_off_to_an_hour(self) -> None:
        self.assertEqual([stress.retry_wait(n) for n in (0, 1, 2, 3, 4, 40)], [300, 600, 1200, 2400, 3600, 3600])

    def test_the_ledger_copy_only_ever_grows(self) -> None:
        cloud = self.tmp / "cloud"
        self.swap(stress, "LEDGER", self.tmp / "published.csv")
        self.assertIsNone(stress.backup(), "no folder named, nothing to do")
        stress.BACKUP_DIR.write_text(f"{cloud}\n", encoding="utf-8")
        stress.LEDGER.write_bytes(b"date,mss\r\n2026-12-23,57.7\r\n")
        with self.assertRaises(OSError):
            stress.backup()   # signed out: said, not papered over with a new folder
        self.assertFalse(cloud.exists())
        cloud.mkdir()
        for more in (b"", b"2026-12-24,51.1\r\n"):
            stress.LEDGER.write_bytes(stress.LEDGER.read_bytes() + more)
            stress.backup()
            self.assertEqual((cloud / "published.csv").read_bytes(), stress.LEDGER.read_bytes())
        good = stress.LEDGER.read_bytes()
        for damaged in (b"", good[:20], good.replace(b"57.7", b"99.9") + b"2026-12-28,50\r\n"):
            stress.LEDGER.write_bytes(damaged)
            with self.assertRaises(RuntimeError):
                stress.backup()
            self.assertEqual((cloud / "published.csv").read_bytes(), good)

    def test_the_ledger_is_copied_at_start_and_after_every_run(self) -> None:
        copies: list = []
        self.swap(stress, "backup", lambda: copies.append(1))
        runs, _ = self.nightly_runs(late_for=1)
        for _ in range(100):
            if len(copies) == runs + 1:
                break
            time.sleep(.01)
        self.assertEqual(len(copies), runs + 1)

    def nightly_runs(self, late_for: int) -> tuple[int, list[int]]:
        """Runs and waits of one night whose first `late_for` readings lack breadth."""
        self.swap(stress, "STAMP", self.tmp / "stamp")
        self.swap(stress, "META", self.tmp / "meta.json")
        self.swap(stress, "market_now", lambda: pd.Timestamp("2026-12-23 17:05", tz=NY))
        self.swap(stress, "build", lambda a, live=True: "page")
        runs, waits, done = [], [], threading.Event()

        def reanalyse(a, state, note) -> None:
            runs.append(1)
            late = [{"input": "breadth"}] if len(runs) <= late_for else [{"input": "debt"}]
            stress.META.write_text(json.dumps({"late_inputs": late}), encoding="utf-8")

        def sleep(seconds: int) -> None:
            waits.append(seconds)
            if len(waits) == 9:
                done.set()
                raise SystemExit   # ends the clock's thread, quietly

        class TestServer(http.server.ThreadingHTTPServer):
            def serve_forever(self, poll_interval: float = 0.05) -> None:
                done.wait(5)

        self.swap(stress, "reanalyse", reanalyse)
        self.swap(stress, "time", SimpleNamespace(sleep=sleep))
        self.swap(http.server, "ThreadingHTTPServer", TestServer)
        quiet(stress.serve, SimpleNamespace(preview=False, no_open=True), 0)
        self.assertTrue(done.is_set(), "the clock stopped")
        return len(runs), waits

    def test_late_breadth_is_asked_for_again_the_same_night(self) -> None:
        runs, waits = self.nightly_runs(late_for=2)
        self.assertEqual(runs, 3, "the night's run and two more, then breadth arrived")
        self.assertEqual(waits[:4], [600, 1200, 300, 300])

    def test_breadth_that_never_comes_is_given_up_on(self) -> None:
        runs, waits = self.nightly_runs(late_for=99)
        self.assertEqual(runs, 1 + stress.LATE_RUNS)
        self.assertEqual(waits[:7], [600, 1200, 2400, 3600, 3600, 300, 300])

    def test_a_night_with_breadth_runs_once(self) -> None:
        self.assertEqual(self.nightly_runs(late_for=0)[0], 1)

    def test_a_restart_right_after_a_page_view_comes_back(self) -> None:
        servers: list = []
        ready = threading.Event()

        class TestServer(http.server.ThreadingHTTPServer):
            def serve_forever(self, poll_interval: float = 0.05) -> None:
                servers.append(self)
                ready.set()
                super().serve_forever(poll_interval)

        self.swap(http.server, "ThreadingHTTPServer", TestServer)
        self.swap(website, "cached_page", lambda **k: "page")
        port = 0
        for life in ("first", "second"):
            ready.clear()
            worker = threading.Thread(target=quiet, daemon=True,
                                      args=(stress.serve, SimpleNamespace(preview=True, no_open=True), port))
            worker.start()
            self.assertTrue(ready.wait(5), f"the {life} server never served")
            port = servers[-1].server_port
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/")
            self.assertEqual(conn.getresponse().read(), b"page")
            servers[-1].shutdown()
            servers[-1].server_close()
            worker.join(5)

    def test_a_port_that_cannot_be_bound_is_a_failure_unless_somebody_answers(self) -> None:
        def refuse(*a, **k):
            raise OSError(48, "Address already in use")

        self.swap(http.server, "ThreadingHTTPServer", type("Dead", (), {"__init__": refuse}))
        self.swap(website, "cached_page", lambda **k: "page")
        a = SimpleNamespace(preview=True, no_open=True)
        self.assertEqual(quiet(stress.serve, a, 0), 1, "launchd would leave the page down")
        replies = iter([False, True])         # free at the probe, taken by the time of the bind
        self.swap(stress, "answers", lambda port: next(replies))
        self.assertEqual(quiet(stress.serve, a, 0), 3)

    def test_a_reader_who_leaves_is_not_a_failed_refresh(self) -> None:
        ready, building, go, servers = threading.Event(), threading.Event(), threading.Event(), []

        class TestServer(http.server.ThreadingHTTPServer):
            def serve_forever(self, poll_interval: float = 0.05) -> None:
                servers.append(self)
                ready.set()
                super().serve_forever(poll_interval)

        def build(a, live=False):
            building.set()
            go.wait(5)
            return "new page"

        self.swap(http.server, "ThreadingHTTPServer", TestServer)
        self.swap(website, "cached_page", lambda **k: "old page")
        self.swap(stress, "build", build)
        worker = threading.Thread(target=quiet, daemon=True,
                                  args=(stress.serve, SimpleNamespace(preview=True, no_open=True), 0))
        worker.start()
        self.assertTrue(ready.wait(5))
        port = servers[0].server_port

        def get(route: str) -> bytes:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", route)
            return conn.getresponse().read()

        try:
            before = json.loads(get("/status"))
            with socket.create_connection(("127.0.0.1", port)) as phone:
                phone.sendall(b"POST /refresh HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")
                self.assertTrue(building.wait(5))
                # Reset instead of a polite close, so the reply has nowhere to go.
                phone.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            go.set()
            for _ in range(100):
                after = json.loads(get("/status"))
                if after["done"]:
                    break
                time.sleep(.05)
            self.assertEqual((after["done"], after["error"], after["running"]), (1, None, False))
            self.assertEqual(get("/"), b"new page")
            self.assertNotEqual(after["built"], before["built"], "an open tab cannot tell it is old")
        finally:
            go.set()
            servers[0].shutdown()
            servers[0].server_close()
            worker.join(5)

    def test_a_start_without_data_serves_the_saved_prices_and_says_so(self) -> None:
        ready, servers = threading.Event(), []

        class TestServer(http.server.ThreadingHTTPServer):
            def serve_forever(self, poll_interval: float = 0.05) -> None:
                servers.append(self)
                ready.set()
                super().serve_forever(poll_interval)

        self.swap(http.server, "ThreadingHTTPServer", TestServer)
        self.swap(website, "cached_page", lambda **k: "saved prices")
        self.swap(stress, "build", lambda a, live=False: (_ for _ in ()).throw(RuntimeError("no network")))
        self.swap(stress, "due", lambda *a: False)
        worker = threading.Thread(target=quiet, daemon=True,
                                  args=(stress.serve, SimpleNamespace(preview=False, no_open=True), 0))
        worker.start()
        self.assertTrue(ready.wait(5), "the server exited")

        def get(route: str) -> bytes:
            conn = http.client.HTTPConnection("127.0.0.1", servers[0].server_port, timeout=5)
            conn.request("GET", route)
            return conn.getresponse().read()

        try:
            self.assertEqual(get("/"), b"saved prices")
            self.assertEqual(json.loads(get("/status"))["error"], "no network")
        finally:
            servers[0].shutdown()
            servers[0].server_close()
            worker.join(5)


class ReadingTests(unittest.TestCase):
    def test_the_range_repeats_and_is_wider_than_counting_days(self) -> None:
        idx = pd.bdate_range("2005-01-01", periods=4000)
        rng = np.random.default_rng(3)
        mood = pd.Series(rng.normal(0, 1, len(idx)), index=idx).rolling(40, min_periods=1).mean()
        score = mood.rank(pct=True) * 100
        hit = (mood + rng.normal(0, .02, len(idx))) > mood.quantile(.8)
        curve = stress.calibration(score, hit)
        at = float(curve["score"].iloc[3])
        low, high = stress.chance_interval(at, score, hit)
        self.assertEqual((low, high), stress.chance_interval(at, score, hit))
        self.assertTrue(low <= stress.chance(at, curve) <= high)
        rate, n = curve["rate"].iloc[3] / 100, curve["days"].iloc[3]
        self.assertGreater(high - low, 1.5 * 2 * 196 * (rate * (1 - rate) / n) ** .5)

    def test_a_day_without_a_score_has_no_label(self) -> None:
        idx = pd.bdate_range("2020-01-01", periods=6)
        res = stress.score(pd.DataFrame({"a": 90.0}, index=idx), ["a"])
        got = stress.historical_scores(res, pd.Series([90.0, np.nan, 82.0, 79.0], index=idx[2:]))
        self.assertEqual(got["regime"].iloc[2], "CRITICAL")
        self.assertTrue(pd.isna(got["regime"].iloc[3]))
        self.assertEqual(list(got["regime"].iloc[4:]), ["CRITICAL", "ELEVATED"], "the gap broke the hysteresis")

    def test_a_quote_from_after_the_close_is_not_an_opening_gap(self) -> None:
        def quotes(at):
            stamp = pd.Timestamp(at, tz=NY)
            return {"ES=F": .011, "ES=F_at": stamp, "SPY": .0086, "SPY_at": stamp}

        table = pd.DataFrame({"מה קרה לפני הפתיחה": [premarket.bucket_of(1.1)[0]], "ימים": [792],
                              "ירד 2%+ באותו יום": [.9], "נפילה של 5% ב-20 יום": [18.3]})
        with patch.object(premarket, "table", lambda offline: table):
            with patch.object(premarket, "live", lambda: quotes("2026-12-23 16:55")):
                evening = premarket.snapshot()
            with patch.object(premarket, "live", lambda: quotes("2026-12-23 08:30")):
                morning = premarket.snapshot()
        self.assertFalse(evening["gap"])
        self.assertIsNone(evening["historical"])
        self.assertEqual(morning["historical"]["days"], 792)

    def test_a_holiday_has_no_session_and_no_opening_gap(self) -> None:
        # Memorial Day 2025: Yahoo had futures quotes from 04:00 on and nothing for SPY.
        friday = pd.Timestamp("2025-05-23 19:55", tz=NY)
        for hour in (8, 10, 18):
            quotes = {"ES=F": -.011, "ES=F_at": pd.Timestamp(f"2025-05-26 {hour}:30", tz=NY),
                      "SPY": .001, "SPY_at": friday}
            with patch.object(premarket, "live", lambda: quotes):
                got = premarket.snapshot()
            self.assertEqual((got["session"], got["gap"], got["historical"]), ("סגור", False, None), hour)

    def test_eval_does_not_take_an_unfinished_session_for_a_close(self) -> None:
        idx = pd.bdate_range("2026-01-01", "2026-12-23")
        px = pd.DataFrame({"^GSPC": 100.0, "^VIX": 20.0}, index=idx)
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(evaluation, "CACHE", Path(folder) / "spx.csv"), \
             patch.object(evaluation, "closes", lambda t, s: (px, {})), \
             patch.object(evaluation, "market_now", lambda: pd.Timestamp("2026-12-23 12:00", tz=NY)):
            evaluation.hits(idx, offline=False)
            self.assertEqual(pd.read_csv(evaluation.CACHE)["date"].iloc[-1], "2026-12-22")


class SharedPageTests(unittest.TestCase):
    """artifact/refresh.py: every number on the page comes from the run."""

    def setUp(self) -> None:
        idx = pd.bdate_range(end="2026-12-23", periods=700)
        rng = np.random.default_rng(8)
        self.raw = pd.DataFrame({t: 50 * np.exp(np.cumsum(rng.normal(0, .01, 700))) for t in refresh.TICKERS}, index=idx)
        self.score = [{"date": f"{d:%Y-%m-%d}", "chance_pct": f"{12 + i % 9}", "percentile": f"{50 + i % 9}.5",
                       "regime": "WATCH"} for i, d in enumerate(idx[-200:])]
        self.meta = {"data_as_of": "2026-12-23", "baseline_rate": 15.63, "flag": 85, "signal": False,
                     "bands": {"WATCH": {"enter": 45, "exit": 40}}, "walk_forward_from": "1999-01-04",
                     "factors": ["vix_level", "breadth_thin_50", "debt_growth_20"], "missing_factors": [],
                     "late_inputs": [], "skipped_years": [2000, 2001, 2002],
                     "evidence": [{"band": b, "days": 9, "rate": r} for b, r in
                                  (("0-44", 9.9), ("45-69", 17.8), ("70-84", 23.8), ("85+", 31.0))]}
        self.debt = pd.DataFrame({"total": np.linspace(39e12, 40e12, 700)}, index=idx)
        self.breadth = pd.DataFrame({"s5fi": rng.uniform(5, 90, 700), "s5th": rng.uniform(5, 90, 700)}, index=idx)
        self.fear = [(d.date(), 40.0 + i % 5) for i, d in enumerate(idx[-90:])]
        at = pd.Timestamp("2026-12-23 16:50", tz=NY)
        self.quote = {"ES=F": .011, "ES=F_at": at, "SPY": .008, "SPY_at": at}
        self.template = refresh.TEMPLATE.read_text(encoding="utf-8")

    def page(self, **meta) -> str:
        now = pd.Timestamp("2026-12-24 00:02", tz="Asia/Jerusalem")
        return refresh.fill(self.template, refresh.values(self.score, {**self.meta, **meta}, self.raw, self.fear,
                                                          self.debt, self.breadth, self.quote, now))

    def test_the_high_stress_signal_shows_both_ways(self) -> None:
        self.assertIn("אין איתות לחץ גבוה", self.page())
        on = self.page(signal=True)
        self.assertIn(">איתות לחץ גבוה פעיל<", on)
        self.assertNotIn("אין איתות", on)
        self.assertIn("זו אינה הוראת מכירה", on)

    def test_what_is_in_the_score_follows_the_factors(self) -> None:
        self.assertIn("1 גורמי חוב נכנסים השנה לציון", self.page())
        without = self.page(factors=["vix_level", "breadth_thin_50"])
        self.assertNotIn("גורמי חוב", without)
        self.assertNotIn("חוב פדרלי, ", without)
        self.assertIn("(XLY/XLP) · השנה לא בציון", without)
        self.assertNotIn("(VIX) · השנה לא בציון", without)

    def test_a_missing_factor_and_an_old_input_are_said(self) -> None:
        self.assertIn("כל 3 הגורמים דיווחו.", self.page())
        told = self.page(missing_factors=["vix_level"],
                         late_inputs=[{"input": "breadth", "label": "רוחב השוק", "as_of": "2026-12-21"}])
        self.assertIn("2 מתוך 3 גורמים דיווחו, רוחב השוק מעודכן רק עד 21.12", told)

    def test_every_chart_moves_with_the_data(self) -> None:
        lines = lambda page: re.findall(r'points="([^"]+)"', page)
        before = lines(self.page())
        self.raw *= np.exp(np.random.default_rng(9).normal(0, .01, self.raw.shape).cumsum(axis=0))
        self.breadth = 100 - self.breadth
        self.debt["total"] = self.debt["total"].iloc[::-1].to_numpy() + np.arange(700.) ** 2
        self.fear = [(d, 100 - v) for d, v in self.fear]
        self.score = [dict(r, chance_pct=f"{25 - float(r['chance_pct'])}") for r in self.score]
        after = lines(self.page())
        self.assertEqual(len(before), 17)
        self.assertEqual([i for i, (a, b) in enumerate(zip(before, after)) if a == b], [], "a chart stood still")

    def test_each_chart_is_drawn_from_its_own_prices(self) -> None:
        names = ("spx", "rsp", "vix", "xlp", "xly", "breadth")
        before = refresh.six_charts(self.raw, self.breadth, [])
        bump = np.linspace(1, 1.5, 700) ** 3
        for ticker, moves in (("^GSPC", {"spx", "xlp"}), ("^VIX", {"vix"}), ("RSP", {"rsp"}), ("SPY", {"rsp"}),
                              ("XLP", {"xlp", "xly"}), ("XLY", {"xly"})):
            after = refresh.six_charts(self.raw.assign(**{ticker: self.raw[ticker] * bump}), self.breadth, [])
            self.assertEqual({n for n in names if before[f"{n}_line"] != after[f"{n}_line"]}, moves, ticker)

    def test_each_average_belongs_to_the_line_above_it(self) -> None:
        # A steady ratio is its own average, whatever the length: the two lines meet.
        flat = pd.DataFrame({"^GSPC": 100.0, "^VIX": 20.0, "RSP": 30.0, "SPY": 60.0, "XLP": 7.0, "XLY": 21.0},
                            index=self.raw.index)
        same = pd.DataFrame({"s5fi": 40.0, "s5th": 40.0}, index=self.raw.index)
        drawn = refresh.six_charts(flat, same, [])
        for name in ("spx", "rsp", "vix", "xlp", "xly", "breadth"):
            self.assertEqual(drawn[f"{name}_line"], drawn[f"{name}_mean"], name)

    def test_the_strip_does_not_date_an_open_it_cannot_know(self) -> None:
        # On the night of 2026-12-24 it announced an open on Christmas Day.
        head = lambda at: refresh.opening(self.raw, self.quote, pd.Timestamp(at, tz="Asia/Jerusalem"))["open_head"]
        self.assertEqual(head("2026-12-24 00:02"), "פתיחת המסחר · טרם נפתח")
        self.assertEqual(head("2026-12-26 12:00"), "פתיחת המסחר · סוף שבוע")
        self.assertEqual(head("2026-12-23 23:55"), "פתיחת המסחר · 23.12, המסחר ננעל")

    def test_on_a_holiday_the_strip_compares_no_futures(self) -> None:
        quote = {"ES=F": -.011, "ES=F_at": pd.Timestamp("2025-05-26 08:30", tz=NY),
                 "SPY": .001, "SPY_at": pd.Timestamp("2025-05-23 19:55", tz=NY)}
        now = pd.Timestamp("2025-05-26 15:35", tz="Asia/Jerusalem")
        self.assertEqual(refresh.opening(self.raw, quote, now)["futures"], "חוזי S&P · אין עדיין קריאה")

    def test_the_market_is_open_only_on_a_day_it_trades(self) -> None:
        is_open = lambda spy, now: refresh.is_open({"SPY_at": pd.Timestamp(spy, tz=NY)},
                                                   pd.Timestamp(now, tz="Asia/Jerusalem"))
        self.assertFalse(is_open("2025-05-23 19:55", "2025-05-26 17:00"), "Memorial Day")
        self.assertTrue(is_open("2025-05-27 09:55", "2025-05-27 17:00"))
        self.assertFalse(is_open("2025-05-27 16:20", "2025-05-27 23:25"), "after the close")

    def test_the_board_can_still_read_the_date(self) -> None:
        # The swing board on this Mac finds the page's reading with this pattern.
        self.assertEqual(re.search(r"מודל: נתוני (\d\d)\.(\d\d)\.(\d{4})", self.page()).groups(), ("23", "12", "2026"))

    def test_a_name_without_a_value_stops_the_run(self) -> None:
        with self.assertRaises(AssertionError):
            refresh.fill(self.template + "{{new_number}}", refresh.values(
                self.score, self.meta, self.raw, self.fear, self.debt, self.breadth, self.quote,
                pd.Timestamp("2026-12-24 00:02", tz="Asia/Jerusalem")))

    def test_no_number_is_typed_into_the_template(self) -> None:
        # Definitions only. A figure that depends on the data belongs in {{ }}.
        allowed = {"מתוך 100, ציון גולמי:", "הטבעת בסולם 0–40%; הקו הדק = %, הבסיס בכל הימים שדורגו",
                   "זה הסיכוי שמדד ה-S&amp;P 500 יפול ב-5% או יותר, במהלך 20 ימי המסחר הקרובים.",
                   "הסיכוי לנפילה — 6 החודשים האחרונים", "130 ימי מסחר אחרונים, החל ב-",
                   "אחוז הפעמים שנפילה של 5% הגיעה תוך 20 יום, לפי הרמה שהציון היה בה",
                   "250 ימי מסחר אחרונים, עד", "S&amp;P 500 מול הממוצע ל-200 יום",
                   'קו מקווקו = רמת 20, סף שמעליו נחשב "עצבני".', "רוחב השוק (S5FI)",
                   "אחוז מתוך 500 החברות שנסחרות מעל הממוצע הנע שלהן (50 יום / 200 יום).",
                   "ככל שהציון גבוה יותר, בעבר קרו יותר נפילות של 5% תוך 20 יום. זו לא תחזית — זו סטטיסטיקה על העבר."}
        text = re.sub(r"<(style|script)[\s\S]*?</\1>|\{\{\w+\}\}", "", self.template)
        found = {n.strip() for n in re.findall(r">([^<>]*\d[^<>]*)<", text)}
        self.assertEqual(found - allowed, set())

    def test_both_pages_use_the_same_words(self) -> None:
        script = (Path(__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
        words = dict(re.findall(r"(NORMAL|WATCH|ELEVATED|CRITICAL):'([^']+)'", script))
        self.assertEqual(words, refresh.REGIME_WORD)


if __name__ == "__main__":
    unittest.main()
