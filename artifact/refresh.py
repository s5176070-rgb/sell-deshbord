"""Draw the shareable page from today's model output.

`template.html` is the design, and the only one of the two edited by hand.
`page.html` is drawn from it on every run and stays out of git. Everything that
depends on the data is a {{name}} in the template: `values` fills them, and a
name left over on either side stops the run.

The page used to be its own template, rewritten in place by one pattern per
number. What no pattern knew about stayed as it was: six charts ended on
2026-09-04 under a later date, the sell signal could not have come on, and the
debt card denied being in a score that three of its factors were in.

The numbers are read, not worked out: rates, signal, base and the list of
factors come from score_meta.json, so this page and the live one agree.

Geometry is the published page's own, recovered from its SVG:
  history chart  viewBox 860x200, 130 points, floor y=176.4, span 152.8
  six charts     viewBox 380x110, 250 points, floor y=104.0, span 98.0
  context cards  viewBox 260x70,   60 points, floor y=66.0,  span 62.0
  ring gauge     r=80, circumference 502.65, dial full scale 40%
  band bars      floor y=150, the tallest 129.9 high

Run from the repository root, after check.py has written today's row:

    python check.py
    python artifact/refresh.py

Safe to run twice. serve.py runs both for the button on the page.
"""
import csv
import json
import math
import re
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).parent
PROJECT = HERE.parent
TEMPLATE = HERE / "template.html"
PAGE = HERE / "page.html"

sys.path.insert(0, str(PROJECT))
import pandas as pd  # noqa: E402
import cvs  # noqa: E402
import premarket as pm  # noqa: E402

HISTORY = dict(w=860.0, n=130, floor=176.4, span=152.8)
CHART = dict(w=380.0, n=250, floor=104.0, span=98.0)
CARD = dict(w=260.0, n=60, floor=66.0, span=62.0)
CIRC, DIAL = 502.65, 40.0
BAR_FILL = ["#aba593", "#8a8373", "#625c4e", "#3b3730"]
# The live page's words (web/app.js), so one reading has one name on both.
REGIME_WORD = {"NORMAL": "רגיל", "WATCH": "מעקב",
               "ELEVATED": "לחץ מוגבר", "CRITICAL": "לחץ קריטי"}
UP = '<path d="M4 18 L10 12 L14 16 L20 8"/><path d="M14 8 H20 V14"/>'
DOWN = '<path d="M4 9 L10 15 L14 11 L20 18"/><path d="M14 18 H20 V12"/>'
TICKERS = ["^GSPC", "^VIX", "RSP", "SPY", "XLP", "XLY"]
# What the plain-language line may say is in the score, by factor prefix.
FAMILIES = [("תנודתיות", ("vix_", "vvix_", "vol_", "realized_vol")),
            ("מגמה", ("off_high", "below_", "rut_", "sox_", "djt_")),
            ("רוחב השוק", ("breadth_", "narrow_", "rsp_", "divergence")),
            ("אשראי", ("credit_",)), ("חוב פדרלי", ("debt_",)),
            ("יחס put/call", ("puts_",)), ("מכפיל רווח", ("pe_",)),
            ("מעבר לנכסים בטוחים", ("defensive", "xlp_", "xlu_", "bond", "gold_", "dollar_")),
            ("ריבית", ("curve_", "rates_", "yield_", "short_rate", "long_yield", "term_premium")),
            ("עונתיות", ("seasonal",))]


def plot(series, geom, also=()):
    """Points on one of the page's scales. `also` shares the scale without being drawn."""
    lo, hi = min([*series, *also]), max([*series, *also])
    step, span = geom["w"] / (geom["n"] - 1), (hi - lo) or 1.0
    assert len(series) == geom["n"], f"{len(series)} readings where the chart needs {geom['n']}"

    def y(v):
        return round(geom["floor"] - (v - lo) / span * geom["span"], 1)

    return " ".join(f"{i * step:.1f},{y(v)}" for i, v in enumerate(series)), y


def pct(x, places=2):
    """A signed percentage with the mark that keeps it readable inside RTL."""
    return f"‎{x:+.{places}f}%"


def picked(factors, prefixes):
    return [f for f in factors if f.startswith(prefixes)]


def years(skipped):
    """2000, 2001, 2002 as 2000–2002; anything with a gap in it as a list."""
    if len(skipped) > 1 and skipped[-1] - skipped[0] == len(skipped) - 1:
        return f"{skipped[0]}–{skipped[-1]}"
    return ", ".join(map(str, skipped))


def bars(evidence, mss):
    """The four band bars, and which of them today's score is in."""
    scale = 129.9 / max(e["rate"] for e in evidence)
    out, here = [], None
    for i, ((lo, hi), e, name) in enumerate(zip(cvs.BUCKETS, evidence, REGIME_WORD, strict=True)):
        x, height = 40 + 180 * i, round(e["rate"] * scale, 1)
        top = round(150 - height, 1)
        inside = top <= 84     # room for the figure inside the bar
        label = f"{lo}–{hi - 1}" if hi < 101 else f"{lo}+"
        out.append(f'      <rect x="{x}" y="{top}" width="140" height="{height}" rx="8" fill="{BAR_FILL[i]}"/>')
        if lo <= mss < hi:
            here = (label, e["rate"])
            pill = top - 20.6 - (0 if inside else 18)
            out.append(f'      <rect x="{x + 25}" y="{pill:.1f}" width="90" height="20" rx="10" fill="#2a2823"/>\n'
                       f'      <text x="{x + 70}" y="{pill + 14.5:.1f}" text-anchor="middle" font-family="Rubik,sans-serif" '
                       'font-size="11.5" font-weight="700" fill="#fff">היום כאן</text>')
        out.append(f'      <text x="{x + 70}" y="{98 if inside else top - 13.7:.1f}" text-anchor="middle" '
                   'font-family="Rubik,sans-serif" font-size="15" font-weight="700" '
                   f'fill="{"#fff" if inside else "#2a2823"}">{e["rate"]}%</text>')
        out.append(f'      <text x="{x + 70}" y="168" text-anchor="middle" font-family="Rubik,sans-serif" '
                   f'font-size="12.5" fill="#6e6a5a">{label} · {REGIME_WORD[name]}</text>\n')
    return "\n".join(out), here


def six_charts(px, breadth, factors):
    """The charts of what stands behind the score, each on its last 250 sessions."""
    spx, vix = px["^GSPC"], px["^VIX"]
    rsp, xlp, xly = px["RSP"] / px["SPY"], px["XLP"] / spx, px["XLY"] / px["XLP"]
    out = {}
    for name, line, mean, prefixes, also in [
            ("spx", spx, spx.rolling(200).mean(), ("below_200",), ()),
            ("rsp", rsp, rsp.rolling(100).mean(), ("narrow_",), ()),
            ("vix", vix, vix.rolling(20).mean(), ("vix_", "vol_of_vol"), (20.0,)),
            ("xlp", xlp, xlp.ewm(span=20).mean(), ("xlp_", "defensive"), ()),
            ("xly", xly, xly.rolling(50).mean(), ("risk_off_",), ()),
            ("breadth", breadth["s5fi"], breadth["s5th"], ("breadth_",), ())]:
        a, b = (s.dropna().tail(CHART["n"]).tolist() for s in (line, mean))
        out[f"{name}_line"], y = plot(a, CHART, also=[*b, *also])
        out[f"{name}_mean"], _ = plot(b, CHART, also=[*a, *also])
        out[f"{name}_tag"] = "" if picked(factors, prefixes) else " · השנה לא בציון"
        if name == "vix":
            out["vix_20"] = y(20.0)
    return out


def is_open(quote, now):
    """The clock knows the hours and not the holidays; on one, SPY prints nothing."""
    printed = pd.Timestamp(quote["SPY_at"]).tz_convert("America/New_York").date()
    return pm.market_session(now) == "מסחר רגיל" and printed == now.tz_convert("America/New_York").date()


def opening(raw, quote, now):
    """The strip about the next open: futures only when they are before one."""
    spx = raw["^GSPC"].dropna()
    move, last = pct((spx.iloc[-1] / spx.iloc[-2] - 1) * 100), spx.index[-1].date()
    if is_open(quote, now):
        head, second = f"{now:%d.%m}, המסחר פתוח", f"כרגע {move}"
    else:
        second = f"סגירה אחרונה {move} · {last:%d.%m}"
        if now.weekday() >= 5:
            head = f"{now.date() + timedelta(days=7 - now.weekday()):%d.%m}, סוף שבוע"
        elif last == now.date():
            head = f"{last:%d.%m}, המסחר ננעל"
        else:
            head = f"{now:%d.%m}, טרם נפתח"
    fut = float(quote["ES=F"]) * 100
    at = pd.Timestamp(quote["ES=F_at"]).tz_convert("Asia/Jerusalem")
    if pm.is_gap(at):
        label, _ = pm.bucket_of(fut)
        name, _, span = label.partition(", ")
        row = pm.table(offline=True).set_index("מה קרה לפני הפתיחה").loc[label]
        chip = f"חוזי S&P {pct(fut)} · {at:%H:%M}"
        note = (f"חוזי S&P בשעה {at:%H:%M} ב-{at:%d.%m}: {pct(fut)}, בקטגוריית {name} ({span}). "
                f"במדגם {int(row['ימים']):,} ימים: ‎{row['ירד 2%+ באותו יום']}% נסגרו בירידה של 2% ומעלה, "
                f"ו-{row['נפילה של 5% ב-20 יום']}% לוו בנפילה של 5% בתוך 20 מפגשים. זו השוואה לפערי פתיחה "
                "היסטוריים; החוזים עדיין אינם פער הפתיחה בפועל. הפרימרקט לא נכנס לציון.")
    else:
        chip = "חוזי S&P · אין עדיין קריאה"
        note = (f"הציטוט האחרון של החוזים הוא מ-{at:%d.%m} בשעה {at:%H:%M}, ולא מהשעות שלפני הפתיחה. לכן אין "
                "עדיין פער פתיחה, ואין קטגוריה היסטורית להציג. הפרימרקט לא נכנס לציון.")
    return {"open_head": f"פתיחת המסחר · {head}", "last_move": second, "futures": chip, "futures_note": note}


def values(score, meta, raw, fear, debt, breadth, quote, now):
    """Every {{name}} in the template. `score` is score.csv as rows of text."""
    today, factors = score[-1], meta["factors"]
    chance, mss, regime = float(today["chance_pct"]), float(today["percentile"]), today["regime"]
    day, base = date.fromisoformat(today["date"]), round(meta["baseline_rate"], 1)
    assert meta["data_as_of"] == today["date"], "score.csv and score_meta.json disagree"
    trend = mss - float(score[-6]["percentile"])
    rising = trend >= 0

    window = [float(r["chance_pct"]) for r in score[-HISTORY["n"]:]]
    start = date.fromisoformat(score[-HISTORY["n"]]["date"])
    history, y = plot(window, HISTORY)
    angle = math.radians(base / DIAL * 360)          # the dial starts at twelve o'clock
    inner, outer = [(100 + r * math.sin(angle), 100 - r * math.cos(angle)) for r in (70, 91)]
    drawn, (band, rate) = bars(meta["evidence"], mss)

    # Both sentences name the regime, and a score of 67 reading ELEVATED is only
    # explicable if the page says 65 is where it would let go.
    exit_at = meta["bands"].get(regime, {}).get("exit")
    held = f" מצב {regime} נשמר עד ירידה מתחת ל-{exit_at}." if exit_at else ""
    because = (f" מצב {regime} נשמר בגלל סף היציאה {exit_at}."
               if exit_at and mss < meta["bands"][regime]["enter"] else "")

    said = (f"כל {len(factors)} הגורמים דיווחו" if not meta["missing_factors"] else
            f"{len(factors) - len(meta['missing_factors'])} מתוך {len(factors)} גורמים דיווחו")
    for late in meta["late_inputs"]:
        said += f", {late['label']} מעודכן רק עד {date.fromisoformat(late['as_of']):%d.%m}"
    skipped = f" (בלי {years(meta['skipped_years'])})" if meta["skipped_years"] else ""

    flag = meta["flag"]
    if meta["signal"]:
        signal = {"signal": "איתות לחץ גבוה פעיל", "signal_style": "background:#3b3730;color:#ffffff",
                  "signal_icon": '<path d="M12 7 V13"/><path d="M12 16.5 V16.6"/>',
                  "plain_signal": f"איתות לחץ גבוה פעיל: הציון הגיע ל-{flag} ומעלה ב-2 מתוך 3 הימים האחרונים. "
                                  "אחרי ימים כאלה נפילה של 5% הגיעה בעבר לעתים קרובות מהרגיל. זו אינה הוראת מכירה."}
    else:
        signal = {"signal": "אין איתות לחץ גבוה", "signal_style": "background:#eceadf",
                  "signal_icon": '<path d="M8 12 L11 15 L16 9"/>',
                  "plain_signal": f"אין כרגע איתות לחץ גבוה. הוא נדלק כשהציון מגיע ל-{flag} ומעלה "
                                  "ב-2 מתוך 3 הימים האחרונים."}

    moods = [f for _, f in fear[-CARD["n"]:]]
    fear_line, fear_y = plot(moods, CARD)
    mood = next(w for top, w in ((25, "פחד קיצוני"), (45, "פחד"), (55, "ניטרלי"), (75, "תאווה"),
                                 (101, "תאווה קיצונית")) if moods[-1] < top)
    moved = "עלה" if moods[-1] > moods[-2] else "ירד" if moods[-1] < moods[-2] else "לא זז"
    owed = (debt["total"] / 1e12).tolist()
    debt_line, debt_y = plot(owed[-CARD["n"]:], CARD)
    grown, in_debt = round((owed[-1] - owed[-64]) * 1000), picked(factors, ("debt_",))
    above, in_breadth = breadth["s5fi"], picked(factors, ("breadth_",))
    s5fi_line, s5fi_y = plot(above.tail(CARD["n"]).tolist(), CARD)

    spx, vix = raw["^GSPC"].dropna(), raw["^VIX"].dropna()
    spx_move, vix_move = ((s.iloc[-1] / s.iloc[-2] - 1) * 100 for s in (spx, vix))
    families = [name for name, prefixes in FAMILIES if picked(factors, prefixes)]
    settled = raw[raw.index <= today["date"]].dropna()

    return {
        "subtitle": f"{len(factors)} מדדי שוק שנבחרו לשנת {day.year}, מול היסטוריה מ-"
                    f"{meta['walk_forward_from'][:4]}{skipped}",
        "date": f"{day:%d.%m.%Y}", "regime": f"{regime} · {REGIME_WORD[regime]}",
        "chance": chance, "mss": mss, "base": base, "arc": round(chance / DIAL * CIRC, 1),
        "base_tick": f'x1="{inner[0]:.1f}" y1="{inner[1]:.1f}" x2="{outer[0]:.1f}" y2="{outer[1]:.1f}"',
        "trend_icon": UP if rising else DOWN,
        "trend": f'{"עולה" if rising else "יורד"} 5 ימים · ‎{trend:+.1f}',
        "market_icon": UP if spx_move >= 0 else DOWN,
        "market": f'{"שוק פתוח" if is_open(quote, now) else "המסחר ננעל"}: S&amp;P '
                  f"{pct(spx_move)} · VIX {vix.iloc[-1]:.2f} ({pct(vix_move, 1)})",
        "reported": said,
        "history": history, "history_y": y(window[-1]), "history_hi": max(window), "history_lo": min(window),
        "history_from": f"{start:%d.%m.%Y}", "history_start": f"{start:%d.%m}",
        "base_y": y(base), "base_label_y": f"{y(base) + 11.4:.1f}",
        "bars": drawn,
        "band_note": f"היום הציון ב-{band}: ברמה הזו שיעור הנפילות ההיסטורי הוא {rate}%.{held}",
        "fear_line": fear_line, "fear_y": fear_y(moods[-1]), "fear_now": f"{moods[-1]:.0f} · {mood}",
        "fear_note": f"הסנטימנט {moved} ל-{moods[-1]:.1f}: {mood}. נתון {fear[-1][0]:%d.%m}; "
                     "לא נכנס לציון — רק להקשר.",
        "debt_line": debt_line, "debt_y": debt_y(owed[-1]), "debt_now": f"{owed[-1]:.2f} טריליון $",
        "debt_note": f'{"עלייה" if grown >= 0 else "ירידה"} של כ-{abs(grown):,} מיליארד $ ב-3 החודשים האחרונים. '
                     + (f"{len(in_debt)} גורמי חוב נכנסים השנה לציון." if in_debt else
                        "לא נכנס השנה לציון — רק להקשר."),
        "s5fi_line": s5fi_line, "s5fi_y": s5fi_y(above.iloc[-1]), "s5fi_now": f"{above.iloc[-1]:.1f}% מעל ממוצע 50",
        "s5fi_note": f"כמה מ-500 המניות מעל ממוצע 50 הימים שלהן, נכון ל-{above.index[-1]:%d.%m}. נע בין "
                     f"{above.tail(64).min():.0f}% ל-{above.tail(64).max():.0f}% ברבעון. "
                     + (f"{len(in_breadth)} גורמי רוחב נכנסים השנה לציון." if in_breadth else
                        "לא נכנס השנה לציון."),
        "plain_model": f"בכל ינואר המודל בוחר מחדש את המדדים שהקדימו נפילות בעבר, והשנה הם {len(factors)}: "
                       f"{', '.join(families)}. הוא ממצע אותם לציון אחד בין 0 ל-100.",
        "plain_reading": f"הציון {mss}, והמגמה מול חמש תצפיות אחורה {'עולה' if rising else 'יורדת'}.{because} "
                         f"ההסתברות שמפרסם המודל היא {chance}%.",
        **signal, **opening(raw, quote, now), **six_charts(settled, breadth, factors),
    }


def fill(template, filled):
    """The template with every name replaced, or an error naming what does not match."""
    names = set(re.findall(r"\{\{(\w+)\}\}", template))
    assert names == set(filled), f"template and values differ on {sorted(names ^ set(filled))}"
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(filled[m[1]]), template)


def rows(name):
    with open(PROJECT / name, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def main():
    score = rows("score.csv")
    meta = json.loads((PROJECT / "score_meta.json").read_text(encoding="utf-8"))
    if "evidence" not in meta:
        raise SystemExit("score_meta.json is from an older stress.py - run check.py first")
    now = pd.Timestamp.now(tz="Asia/Jerusalem")
    # The model's own price source. 250 sessions on the charts and 200 before
    # them for the longest average.
    raw, _ = cvs.download(TICKERS, f"{now - pd.Timedelta(days=700):%Y-%m-%d}")
    feeds = {n: pd.read_csv(PROJECT / f"{n}.csv", index_col=0, parse_dates=True) for n in ("debt", "breadth")}
    fear = [(date.fromisoformat(r["date"]), float(r["fear_greed"])) for r in rows("fear.csv")]
    filled = values(score, meta, raw, fear, feeds["debt"], feeds["breadth"], pm.live(), now)
    cvs.write_atomic(PAGE, fill(TEMPLATE.read_text(encoding="utf-8"), filled))
    print(f"{filled['date']} chance {filled['chance']} mss {filled['mss']} {filled['regime']} | "
          f"base {filled['base']} | {filled['reported']} | signal {'ON' if meta['signal'] else 'off'}")
    print(f"{filled['market']} | {filled['futures']}")


if __name__ == "__main__":
    main()
