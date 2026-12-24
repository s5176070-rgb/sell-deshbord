"""Nothing is scored on data it was chosen with - the rule, held by tests.

A leak does not crash and does not look wrong. It only makes the record look
better than it was. So every test here changes the future and asks whether
anything dated before the change has moved. A change too small to notice would
pass that by luck, so the tests that alter one year also check that the year
after it does move.

All feeds are made up in memory: no network, no cached files.
"""
from __future__ import annotations

import inspect
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import debt
import stress

SAME = {"check_freq": False, "rtol": 0, "atol": 1e-9}  # equal, up to the last bits of a float


def market(seed: int = 17) -> dict[str, pd.DataFrame | pd.Series]:
    """Seventeen synthetic years of every feed `stress.candidates` takes.

    One slow level of fear drives the volatility of the index, so nervous days
    really are followed by deeper falls and each January has factors to pick.
    The slower feeds skip Wednesdays, and every cut below is a Wednesday: a gap
    filled from the next reading instead of the last one shows only there.
    """
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2000-01-03", "2016-12-30")
    n = len(days)
    fear = pd.Series(rng.normal(size=n)).ewm(span=60).mean().to_numpy() * 8
    before = np.r_[0, fear[:-1]]
    move = 6e-4 - 1e-3 * before + 7e-3 * np.exp(0.4 * before) * rng.normal(size=n)
    px = pd.DataFrame({t: 100 * np.exp(np.cumsum(rng.uniform(0.3, 1.5) * move
                                                 + rng.normal(0, 6e-3, n)))
                       for t in stress.TICKERS}, index=days)
    px["^GSPC"] = 100 * np.exp(np.cumsum(move))
    for ticker, level, pull in (("^VIX", 18, 0.4), ("^VIX3M", 20, 0.3), ("^VVIX", 90, 0.15)):
        px[ticker] = level * np.exp(pull * fear + rng.normal(0, 0.05, n))

    posted = days[days.day_of_week != 2]
    months = pd.date_range("2000-01-01", days[-1], freq="MS")
    total = 1e13 * np.exp(np.cumsum(rng.normal(3e-4, 1e-3, len(posted))))
    return {
        "px": px,
        "br": pd.DataFrame(rng.uniform(5, 95, (len(posted), 4)), index=posted,
                           columns=["s5fi", "s5th", "s5nh", "s5nl"]),
        "pc": pd.Series(rng.uniform(0.6, 1.2, len(posted)), index=posted),
        "val": pd.DataFrame({"pe": rng.uniform(12, 30, len(months))}, index=months),
        "gov": pd.DataFrame({"total": total,
                             "public": total * rng.uniform(0.6, 0.8, len(posted))}, index=posted),
    }


def analyse(feeds: dict) -> tuple[dict[str, pd.DataFrame], dict[int, list[str]]]:
    """The scoring steps of `stress.build`, and what each January picked."""
    spx = feeds["px"]["^GSPC"]
    raw = stress.candidates(**feeds)
    ranks = raw.apply(stress.pct_rank, lookback=252).dropna(how="all")
    score, picks = stress.walk_forward(ranks, spx)
    hit = stress.event_labels(spx).reindex(score.index)
    chance, _, bounds = stress.chance_walk_forward(score, score, hit)
    return {"candidates": raw, "ranks": ranks, "score": score.to_frame("MSS"),
            "chance": bounds.assign(chance=chance)}, picks


def crash(spx: pd.Series, year: int) -> pd.Series:
    """The same index up to December; from January on it falls 2% every session."""
    out = spx.copy()
    after = out.index.year >= year
    out[after] = out[~after].iloc[-1] * 0.98 ** np.arange(1, after.sum() + 1)
    return out


class LeakTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.feeds = market()
        cls.spx = cls.feeds["px"]["^GSPC"]
        cls.tables, cls.picks = analyse(cls.feeds)

    def test_every_feed_reaches_the_factors(self) -> None:
        # A feed missing here is a feed whose leaks the next test cannot see.
        self.assertEqual(set(inspect.signature(stress.candidates).parameters), set(self.feeds))
        self.assertLessEqual({"breadth_nhnl", "puts_heavy", "pe_stretch", "debt_accel"},
                             set(self.tables["candidates"]))

    def test_cutting_off_the_future_changes_nothing_before_the_cut(self) -> None:
        # The first cut is early in January, while the outcomes of late December are open.
        for cut in ("2014-01-08", "2014-10-22", "2015-06-24", "2016-03-16"):
            tables, picks = analyse({name: feed.loc[:cut] for name, feed in self.feeds.items()})
            for name, table in tables.items():
                with self.subTest(cut=cut, table=name):
                    self.assertTrue(table.iloc[-1].notna().all(), "nothing to compare on the last day")
                    pd.testing.assert_frame_equal(table, self.tables[name].loc[:cut], **SAME)
            with self.subTest(cut=cut, table="picks"):
                self.assertEqual(picks, {y: p for y, p in self.picks.items() if y <= int(cut[:4])})

    def test_a_year_is_picked_before_its_own_outcomes(self) -> None:
        ranks, score = self.tables["ranks"], self.tables["score"]["MSS"]
        for year in range(min(self.picks), max(self.picks)):
            with self.subTest(year=year):
                got, picks = stress.walk_forward(ranks.loc[:f"{year + 1}"], crash(self.spx, year))
                self.assertEqual(picks[year], self.picks[year])
                pd.testing.assert_series_equal(got.loc[:f"{year}"], score.loc[:f"{year}"],
                                               check_names=False, **SAME)
                self.assertNotEqual(picks.get(year + 1), self.picks[year + 1],
                                    "the crash must be large enough to change the next January")

    def test_a_year_is_calibrated_before_its_own_outcomes(self) -> None:
        def curve(year: int, spx: pd.Series) -> pd.DataFrame:
            """The curve `year` is read off: the newest one when the scores end with it."""
            score = self.tables["score"]["MSS"].loc[:f"{year}"]
            hit = stress.event_labels(spx).reindex(score.index)
            return stress.chance_walk_forward(score, score, hit)[1]

        calibrated = self.tables["chance"]["chance"].dropna().index.year
        for year in range(calibrated.min(), calibrated.max()):
            with self.subTest(year=year):
                crashed = crash(self.spx, year)
                pd.testing.assert_frame_equal(curve(year, crashed), curve(year, self.spx), **SAME)
                self.assertFalse(curve(year + 1, crashed).equals(curve(year + 1, self.spx)),
                                 "the crash must be large enough to change the next curve")

    def test_debt_is_dated_the_business_day_after_its_record(self) -> None:
        # Thursday, Friday and Monday: posted on Friday, Monday and Tuesday.
        rows = [{"record_date": day, "tot_pub_debt_out_amt": total, "debt_held_public_amt": public}
                for day, total, public in (("2026-08-27", "101", "81"), ("2026-08-28", "102", "82"),
                                           ("2026-08-31", "103", "83"))]
        with patch.object(debt.requests, "get") as get:
            get.return_value.json.return_value = {"data": rows}
            got = debt.fetch()
        self.assertEqual(list(got.index), [pd.Timestamp(day) for day in
                                           ("2026-08-28", "2026-08-31", "2026-09-01")])
        self.assertEqual(got["total"].tolist(), [101, 102, 103])
        self.assertEqual(got["public"].tolist(), [81, 82, 83])


if __name__ == "__main__":
    unittest.main()
