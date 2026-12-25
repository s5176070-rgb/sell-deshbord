"""S&P 500 trailing P/E, monthly, from Robert Shiller's data (shillerdata.com).

Yardeni's forward-earnings tape (price against consensus forward EPS x15) is
LSEG data behind a paywall - not available here. Shiller's workbook answers
the same shape of question with real trailing twelve-month earnings instead of
an analyst estimate: is price stretched above what the index is actually
earning. Monthly, not daily, and that is the honest cost of a free source -
`stress.py` forward-fills it like it does every other slow feed.

Until 2026-11 this read multpl.com's monthly table. multpl refused every
connection from 2026-11-24 on (port 443 and 80, from here and from an
independent network), and its history is Shiller's: measured 2026-11-28, the
two series agree to within 0.04% on every month from 1871 to 2019. From 2020
they differ by up to 9% because the stored multpl copy carried preliminary
earnings that Shiller has since replaced with reported ones.

Each row holds only what was known on its date: the average price of the month
that had just ended, over the newest quarter whose reports were already in (see
KNOWN_AFTER). Shiller's own table puts a month's average price and that month's
earnings on the first of the same month, so read as it stands it knows up to
four weeks of prices and up to five months of earnings ahead of time; this file
did read it that way until 2026-12-24. The last row can be the current estimate:
the latest close over the latest trailing earnings.

    python valuation.py            # build or refresh valuation.csv
    python valuation.py --check    # print the tail, download nothing
"""
from __future__ import annotations

import argparse
import io
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from cvs import save_feed

CSV = Path(__file__).with_name("valuation.csv")
PAGE = "https://shillerdata.com/"
# The download link carries a per-upload GUID, so it is read off the page on
# every run. The fixed copies still answer 200 but stopped updating: the Yale
# one ends 2023-09, an older shillerdata upload 2024-09 (both read 2026-11-28).
LINK = re.compile(r'href="((?:https:)?//img1\.wsimg\.com/[^"]*/ie_data\.xls[^"]*)"')
# Shiller adds a quarter's earnings once S&P has them, so the newest earnings
# month trails today by about three to five months (2026-11-28: September).
# Older than this means the workbook stopped updating, not a normal lag.
MAX_EARNINGS_AGE_DAYS = 183
# Months from a quarter's last month until its earnings may be used. Large filers
# owe a 10-Q within 40 days of the quarter and a 10-K within 60 days of the year,
# and S&P adds five hundred of them up over the weeks after that. Seen live: on
# 2026-11-28 the newest quarter in the workbook was September.
KNOWN_AFTER = {3: 3, 6: 3, 9: 3, 12: 4}


def parse(raw: pd.DataFrame, latest: pd.Series | None = None,
          today: pd.Timestamp | None = None) -> pd.DataFrame:
    """Shiller's Data sheet (first four columns, header rows dropped) to a P/E frame.

    `latest` is an optional daily close series; when given, its last close over
    the newest earnings is added as the current estimate.
    """
    d = raw.iloc[:, :4].copy()
    d.columns = ["date", "P", "D", "E"]
    # Dates are year.month decimals; October is 2026.1, so the month is read
    # off two decimals, not off the string. Note rows have no number here.
    num = pd.to_numeric(d["date"], errors="coerce")
    d, num = d[num.notna()], num[num.notna()]
    year = np.floor(num + 1e-9).astype(int)
    month = np.rint((num - year) * 100).astype(int)
    d.index = pd.to_datetime(pd.DataFrame({"year": year, "month": month, "day": 1}))
    price = pd.to_numeric(d["P"], errors="coerce")
    earnings = pd.to_numeric(d["E"], errors="coerce").dropna()
    if earnings.empty:
        raise RuntimeError("Shiller workbook has no earnings column values")

    today = pd.Timestamp.today().normalize() if today is None else today
    age = (today - earnings.index[-1]).days
    if age > MAX_EARNINGS_AGE_DAYS:
        raise RuntimeError(f"newest Shiller earnings are for {earnings.index[-1]:%Y-%m}, "
                           f"{age} days old - the workbook has stopped updating")

    known = earnings[earnings.index.month.isin(list(KNOWN_AFTER))]
    known.index = pd.DatetimeIndex([d + pd.DateOffset(months=KNOWN_AFTER[d.month])
                                    for d in known.index])
    ended = price.dropna()
    ended.index = ended.index + pd.DateOffset(months=1)
    pe = (ended / known.reindex(ended.index, method="ffill")).dropna()
    pe = pe[pe.index <= today]   # the month in progress has no average price yet
    if latest is not None and len(latest.dropna()):
        last = latest.dropna()
        when = last.index[-1].normalize()
        if when > pe.index[-1]:
            pe.loc[when] = float(last.iloc[-1]) / float(earnings.iloc[-1])

    out = pe.sort_index().to_frame("pe")
    out.index.name = "date"
    return out


def fetch(latest: pd.Series | None = None) -> pd.DataFrame:
    """The monthly P/E series, oldest first, indexed by date."""
    page = requests.get(PAGE, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    page.raise_for_status()
    found = LINK.search(page.text)
    if not found:
        raise RuntimeError(f"no ie_data.xls link on {PAGE} - the page layout changed")
    url = found.group(1)
    url = "https:" + url if url.startswith("//") else url
    book = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
    book.raise_for_status()
    # The first eight rows are titles and the column header.
    raw = pd.read_excel(io.BytesIO(book.content), sheet_name="Data", header=None,
                        skiprows=8, engine="calamine")
    return parse(raw, latest)


def load() -> pd.DataFrame:
    """The cached P/E history, or an empty frame if it was never built."""
    if not CSV.exists():
        return pd.DataFrame()
    return pd.read_csv(CSV, index_col=0, parse_dates=True)


def selftest() -> None:
    nan = float("nan")
    raw = pd.DataFrame([
        [2025.12, 6850.0, 79.0, 240.0],
        [2026.03, 6900.0, 80.0, 250.0],
        [2026.04, 7000.0, 80.0, 255.0],
        [2026.06, 7300.0, 81.0, 270.0],
        [2026.09, 7669.41, 81.99, 295.52],
        [2026.1, 7726.69, nan, nan],        # October, written as a float: not January
        [2026.11, 7619.38, nan, nan],
        [2026.12, 7400.0, nan, nan],        # a month in progress
        [nan, "Dec price is Dec 12th close", nan, nan],
    ])
    today = pd.Timestamp("2026-12-24")
    pe = parse(raw, today=today)["pe"]
    # A row is stamped the month after its price, and reads the newest quarter
    # whose reports were in by then: September's only from December.
    for stamp, price, earned in (("2026-04-01", 6900.0, 240.0), ("2026-05-01", 7000.0, 240.0),
                                 ("2026-07-01", 7300.0, 250.0), ("2026-10-01", 7669.41, 270.0),
                                 ("2026-11-01", 7726.69, 270.0), ("2026-12-01", 7619.38, 295.52)):
        assert abs(pe[stamp] - price / earned) < 1e-9, (stamp, pe[stamp])
    assert pd.Timestamp("2026-01-01") not in pe.index, "December's earnings are not out in January"
    assert pe.index[-1] == pd.Timestamp("2026-12-01"), "December is not over"
    assert pe.notna().all(), pe

    # Later months must not move a row that is already there.
    before = parse(raw.iloc[:5], today=today)["pe"]
    assert before.equals(pe.loc[before.index]), "a later month changed an earlier row"

    closes = pd.Series([7300.0, 7296.0], index=pd.to_datetime(["2026-12-22", "2026-12-23"]))
    live = parse(raw, latest=closes, today=today)
    assert live.index[-1] == pd.Timestamp("2026-12-23"), live
    assert abs(live["pe"].iloc[-1] - 7296.0 / 295.52) < 1e-9, "the last close over the newest earnings"

    try:
        parse(raw, today=pd.Timestamp("2027-06-01"))
    except RuntimeError as e:
        assert "stopped updating" in str(e)
    else:
        raise AssertionError("earnings nine months old must fail loudly")

    assert LINK.search('<a href="//img1.wsimg.com/blobby/go/x/downloads/y/ie_data.xls?ver=1">')
    print("selftest ok")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="print the tail, download nothing")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        selftest()
        return 0

    if a.check:
        frame = load()
        if frame.empty:
            print("valuation.csv does not exist yet - run without --check", file=sys.stderr)
            return 1
        print(frame.tail(10).to_string())
        return 0

    frame = fetch()
    try:
        save_feed(CSV, frame)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"wrote {CSV} - {len(frame)} months, {frame.index[0]:%Y-%m-%d} to {frame.index[-1]:%Y-%m-%d}")
    print(frame.tail(3).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
