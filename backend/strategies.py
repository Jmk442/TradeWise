"""Transparent, long-only practice comparisons using completed daily bars."""
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

import market as mk

router = APIRouter()
METHOD_VERSION = "daily-long-v1"
RULES = [
    {"id": "breakout", "name": "20-session breakout", "rule": "A completed close above the previous 20 sessions' highs triggers an entry at the next available open. Exit at your stop, target, or the test end.",
     "lesson": "Breakouts look for strength. A move can quickly reverse, and the next open can be far from the signal price."},
    {"id": "crossover", "name": "20/50 average crossover", "rule": "When the 20-session average crosses above the 50-session average at a completed close, enter at the next open. Exit after the reverse cross, at your stop or target, or at the test end.",
     "lesson": "Averages follow trends with a delay. Sideways prices can produce repeated losing trades."},
    {"id": "hold", "name": "Buy and hold", "rule": "Enter at the first open in the test window and exit at its final close. No stop or target. Use the same starting cash and cost assumptions.",
     "lesson": "This benchmark shows whether active decisions added value compared with simply holding the same stock."},
    {"id": "cash", "name": "Stay in cash", "rule": "Do not trade. Cash earns no interest in this comparison.",
     "lesson": "Choosing to wait preserves the starting cash in this model. Compare the opportunities and losses avoided."},
]
REFERENCES = [
    {"title": "StockCharts: price channels and 20-session breakouts", "url": "https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/price-channels"},
    {"title": "Fidelity: moving averages and crossover signals", "url": "https://www.fidelity.com/learning-center/trading-investing/technical-analysis/technical-indicator-guide/sma"},
    {"title": "CME: using moving averages", "url": "https://www.cmegroup.com/education/courses/technical-analysis/understanding-moving-averages"},
    {"title": "Investor.gov: order types and execution prices", "url": "https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins-14"},
]


class ComparisonIn(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    ticker: str = Field(min_length=1, max_length=12)
    market: Literal["ASX", "US"] = "ASX"
    start_date: date
    end_date: date
    capital: float = Field(default=5000, ge=1, le=10_000_000)
    fees_per_side: float = Field(default=0, ge=0, le=1000)
    slippage_pct: float = Field(default=0.05, ge=0, le=5)
    stop_pct: float = Field(default=5, gt=0, lt=100)
    target_pct: float = Field(default=10, gt=0, le=1000)

    @model_validator(mode="after")
    def valid_dates(self):
        today = datetime.now(ZoneInfo(mk.MARKETS[self.market]["tz"])).date()
        if not today - timedelta(days=730) <= self.start_date <= self.end_date <= today:
            raise ValueError("Choose dates in the last two years, with the end on or after the start and no future dates.")
        return self


def completed_bars(candles, market, now=None):
    """Exclude partial sessions and reject corrupt or duplicate OHLC bars."""
    tz = ZoneInfo(mk.MARKETS[market]["tz"])
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    result, seen = [], {}
    for c in sorted(candles, key=lambda b: b["t"]):
        day = datetime.fromtimestamp(c["t"], tz).date()
        cfg = mk.MARKETS[market]
        close = cfg["early"] if day.isoformat() in cfg["early_close"] else cfg["close"]
        finished = datetime.combine(day, close, tzinfo=tz) + timedelta(minutes=30)
        if finished > now:
            continue
        values = [c[k] for k in ("o", "h", "l", "c")]
        if not all(math.isfinite(v) and v > 0 for v in values) or c["h"] < max(values) or c["l"] > min(values):
            raise mk.DataError("The provider returned inconsistent price bars. This comparison cannot be calculated.")
        if day in seen:
            # Yahoo can append its latest quote to a daily session already present.
            # Count identical OHLC once; a volume update cannot affect these price-only rules.
            if all(c[k] == seen[day][k] for k in ("o", "h", "l", "c")):
                continue
            raise mk.DataError("Duplicate daily bars disagree on prices. Try the comparison again later.")
        seen[day] = c
        result.append({**c, "date": day.isoformat()})
    return result


def exit_for_bar(bar, stop, target, direction="long"):
    """Model known opening gaps first; otherwise assume stop first on an ambiguous bar."""
    long = direction == "long"
    if stop and ((bar["o"] <= stop) if long else (bar["o"] >= stop)):
        return bar["o"], "stop at opening gap", False
    if target and ((bar["o"] >= target) if long else (bar["o"] <= target)):
        return target, "target", False
    stop_hit = bool(stop and ((bar["l"] <= stop) if long else (bar["h"] >= stop)))
    target_hit = bool(target and ((bar["h"] >= target) if long else (bar["l"] <= target)))
    if stop_hit:
        return stop, "stop", target_hit
    if target_hit:
        return target, "target", False
    return None, None, False


def signal(candles, i, strategy):
    """At open i, only bars ending at i-1 may influence a decision."""
    if strategy == "breakout" and i >= 21:
        return candles[i - 1]["c"] > max(c["h"] for c in candles[i - 21:i - 1]), False
    if strategy == "crossover" and i >= 51:
        def avg(end, length):
            return sum(c["c"] for c in candles[end - length:end]) / length
        fast, slow = avg(i, 20), avg(i, 50)
        old_fast, old_slow = avg(i - 1, 20), avg(i - 1, 50)
        return fast > slow and old_fast <= old_slow, fast < slow and old_fast >= old_slow
    return False, False


def run_strategy(candles, indices, body, method):
    cash, position, trades, equity = body.capital, None, [], []
    slip = body.slippage_pct / 100
    fee = body.fees_per_side
    held_days, ambiguous_count = 0, 0

    def close(raw_price, bar, reason, ambiguous=False):
        nonlocal cash, position, ambiguous_count
        fill = round(raw_price * (1 - slip), 4)
        proceeds = round(position["quantity"] * fill - fee, 2)
        cash = round(cash + proceeds, 2)
        trades.append({**position, "exit_date": bar["date"], "exit_price": fill,
            "exit_reference_price": raw_price, "exit_reason": reason,
            "gross_pnl": round((raw_price - position["entry_reference_price"]) * position["quantity"], 2),
            "net_pnl": round(proceeds - position["entry_cost"], 2), "fees": round(fee * 2, 2),
            "slippage": round(((position["entry_price"] - position["entry_reference_price"]) + raw_price - fill) * position["quantity"], 2),
            "ambiguous_bar": ambiguous})
        ambiguous_count += int(ambiguous)
        position = None

    for step, i in enumerate(indices):
        bar = candles[i]
        enter, leave = signal(candles, i, method)
        exited = False
        if position:
            held_days += 1
            # A standing protective order can trigger before a signal-based market exit.
            opening_price, opening_reason, _ = exit_for_bar({**bar, "l": bar["o"], "h": bar["o"]}, position["stop"], position["target"])
            if opening_price is not None:
                close(opening_price, bar, opening_reason)
                exited = True
            elif leave:
                close(bar["o"], bar, "reverse crossover at next open")
                exited = True
        if position is None and not exited and (enter or method == "hold" and step == 0):
            fill = round(bar["o"] * (1 + slip), 4)
            qty = math.floor(max(0, cash - fee) / fill) if fill else 0
            if qty > 0:
                cost = round(qty * fill + fee, 2)
                if cost <= cash:
                    cash = round(cash - cost, 2)
                    position = {"quantity": qty, "signal_date": candles[i - 1]["date"] if method != "hold" else None,
                        "entry_date": bar["date"], "entry_price": fill, "entry_reference_price": bar["o"], "entry_cost": cost,
                        "stop": round(fill * (1 - body.stop_pct / 100), 4) if method != "hold" else None,
                        "target": round(fill * (1 + body.target_pct / 100), 4) if method != "hold" else None}
                    held_days += 1
        if position:
            price, reason, ambiguous = exit_for_bar(bar, position["stop"], position["target"])
            if price is not None:
                close(price, bar, reason, ambiguous)
        if step == len(indices) - 1 and position:
            close(bar["c"], bar, "end of test window")
        value = cash + (position["quantity"] * bar["c"] if position else 0)
        equity.append({"date": bar["date"], "t": bar["t"], "value": round(value, 2), "return_pct": round((value / body.capital - 1) * 100, 4)})
    peak, drawdown = body.capital, 0
    for point in equity:
        peak = max(peak, point["value"])
        drawdown = max(drawdown, (peak - point["value"]) / peak * 100)
    return {"id": method, "ending_cash": round(cash, 2), "net_pnl": round(cash - body.capital, 2),
        "return_pct": round((cash / body.capital - 1) * 100, 2), "max_drawdown_pct": round(drawdown, 2),
        "trade_count": len(trades), "winning_trades": sum(t["net_pnl"] > 0 for t in trades),
        "fees": round(sum(t["fees"] for t in trades), 2), "slippage": round(sum(t["slippage"] for t in trades), 2),
        "exposure_pct": round(held_days / len(indices) * 100, 2), "ambiguous_bars": ambiguous_count,
        "trades": trades, "equity": equity}


def compare(candles, body):
    indices = [i for i, c in enumerate(candles) if body.start_date.isoformat() <= c["date"] <= body.end_date.isoformat()]
    if len(indices) < 2:
        raise mk.DataError("Choose a window containing at least two completed trading sessions.")
    if indices[0] < 51:
        raise mk.DataError("At least 51 earlier daily bars are needed so both strategies use the same warmed-up data.")
    rows = [{**rule, **run_strategy(candles, indices, body, rule["id"])} for rule in RULES]
    held_return = next(r["return_pct"] for r in rows if r["id"] == "hold")
    for row in rows:
        row["vs_hold_pct_points"] = round(row["return_pct"] - held_return, 2)
        if not row["trade_count"]:
            row["review"] = "Cash stayed unchanged in this sample. The trading rule did not open an affordable position." if row["id"] != "cash" else "Waiting avoided trading gains, losses and fees. Interest is excluded. Compare this with what the stock did."
        else:
            difference = "ahead of" if row["vs_hold_pct_points"] > 0 else "behind" if row["vs_hold_pct_points"] < 0 else "level with"
            row["review"] = (f"This method finished {difference} holding by {abs(row['vs_hold_pct_points']):.2f} percentage points after modeled costs. "
                             f"Inspect its {row['trade_count']} trade(s) and {row['max_drawdown_pct']:.2f}% fall from a closing peak before deciding what you learned.")
    return {"strategies": rows, "candles": [candles[i] for i in indices],
            "actual_start": candles[indices[0]]["date"], "actual_end": candles[indices[-1]]["date"],
            "sessions": len(indices)}


@router.post("/strategies/compare")
async def comparison(body: ComparisonIn):
    try:
        symbol = mk.normalize(body.ticker, body.market)
        tz = ZoneInfo(mk.MARKETS[body.market]["tz"])
        start = datetime.combine(body.start_date - timedelta(days=200), datetime.min.time(), tzinfo=tz)
        end = datetime.combine(body.end_date + timedelta(days=1), datetime.min.time(), tzinfo=tz)
        meta, candles = await mk.chart(symbol, interval="1d", period1=start.timestamp(), period2=end.timestamp(), ttl=600)
        if meta.get("currency") != mk.MARKETS[body.market]["currency"]:
            raise mk.DataError("The provider's currency does not match the selected market.")
        result = compare(completed_bars(candles, body.market), body)
        quote = await mk.safe_quote(symbol)
        if quote and quote.get("currency") != meta["currency"]:
            quote = None
    except mk.DataError as error:
        raise HTTPException(422, str(error))
    return {**result, "symbol": symbol, "ticker": symbol.removesuffix('.AX') if body.market == 'ASX' else symbol,
        "market": body.market, "currency": meta["currency"], "quote": quote, "source": mk.SOURCE_LABEL,
        "fetched_at": datetime.now(timezone.utc).isoformat(), "method_version": METHOD_VERSION,
        "inputs": body.model_dump(mode="json"), "references": REFERENCES,
        "assumptions": [
            "Completed daily bars only. Signals at a close are filled at the next available session open, with adverse slippage on each side.",
            "Repeated provider updates with identical open, high, low and close count as one session. Conflicting prices stop the calculation.",
            "Whole shares, one long position per strategy, no borrowing. Available cash is reinvested after costs. Stops and targets apply to the two active strategies only.",
            "Opening gaps through a stop use the worse opening price. A gap above a target uses the target price before costs. Within a bar touching both levels, the stop is assumed first.",
            "These are TradeWise's fixed educational variants, not a reproduction of a publisher's proprietary strategy or an optimized recommendation.",
            "Prices and fills are different: fills are modeled, liquidity and execution queues are unknown. Dividends, interest, taxes, FX and independently verified corporate-action adjustments are excluded.",
            "Drawdown uses daily closing account values, so intraday losses can be larger. A profitable stock and period do not establish a repeatable edge.",
        ]}
