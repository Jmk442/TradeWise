"""Verify accounting, causality and execution assumptions without live provider calls."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import strategies as st


def bars(prices):
    day = datetime.now(timezone.utc).date() - timedelta(days=300)
    result = []
    for value in prices:
        while day.weekday() > 4:
            day += timedelta(days=1)
        t = datetime.combine(day, datetime.min.time(), tzinfo=ZoneInfo('America/New_York')).replace(hour=9, minute=30)
        result.append({'date': day.isoformat(), 't': int(t.timestamp()), 'o': value, 'h': value + 1, 'l': value - 1, 'c': value, 'v': 10000})
        day += timedelta(days=1)
    return result


def inputs(candles, **kwargs):
    return st.ComparisonIn(ticker='TEST', market='US', start_date=candles[51]['date'], end_date=candles[-1]['date'], **kwargs)


def test_next_open_execution_and_future_bars_cannot_change_a_finished_comparison():
    candles = bars([100] * 51 + [102, 120, 123])
    body = inputs(candles, slippage_pct=0, stop_pct=50, target_pct=50)
    result = st.compare(candles, body)
    breakout = result['strategies'][0]
    assert breakout['trades'][0]['signal_date'] == candles[51]['date']
    assert breakout['trades'][0]['entry_date'] == candles[52]['date']
    assert breakout['trades'][0]['entry_price'] == 120  # never the already observed signal close of 102
    future = bars([100] * 51 + [102, 120, 123, 900, 1, 1000])
    assert st.compare(future, body) == result


def test_whole_share_cash_account_reconciles_both_fees_and_slippage():
    candles = bars([10] * 52 + [11])
    body = inputs(candles, capital=1000, fees_per_side=2, slippage_pct=1)
    hold = next(r for r in st.compare(candles, body)['strategies'] if r['id'] == 'hold')
    assert hold['trades'][0]['quantity'] == 98
    assert hold['ending_cash'] == 1073.42
    assert hold['net_pnl'] == 73.42
    assert hold['fees'] == 4
    assert hold['slippage'] == 20.58
    assert hold['net_pnl'] == round(sum(t['gross_pnl'] - t['fees'] - t['slippage'] for t in hold['trades']), 2)
    assert hold['max_drawdown_pct'] > 0  # entry costs are a real fall from starting cash


def test_stops_model_opening_gaps_and_uncertain_intrabar_sequence():
    assert st.exit_for_bar({'o': 80, 'h': 100, 'l': 75}, 95, 110) == (80, 'stop at opening gap', False)
    assert st.exit_for_bar({'o': 100, 'h': 115, 'l': 90}, 95, 110) == (95, 'stop', True)
    assert st.exit_for_bar({'o': 115, 'h': 120, 'l': 90}, 95, 110) == (110, 'target', False)
    assert st.exit_for_bar({'o': 120, 'h': 125, 'l': 90}, 110, 95, 'short') == (120, 'stop at opening gap', False)


def test_cash_and_no_signal_do_not_invent_trades():
    candles = bars([100] * 60)
    rows = st.compare(candles, inputs(candles))['strategies']
    for name in ('breakout', 'crossover', 'cash'):
        row = next(r for r in rows if r['id'] == name)
        assert row['trade_count'] == 0 and row['net_pnl'] == 0
        assert row['ending_cash'] == 5000 and row['exposure_pct'] == 0
    assert all(0 <= r['exposure_pct'] <= 100 for r in rows)


def test_daily_session_is_unavailable_until_completed_and_bad_bars_fail():
    tz = ZoneInfo('America/New_York')
    current = {'t': int(datetime(2026, 12, 3, 9, 30, tzinfo=tz).timestamp()), 'o': 100, 'h': 105, 'l': 95, 'c': 103, 'v': 100}
    assert st.completed_bars([current], 'US', datetime(2026, 12, 3, 14, tzinfo=tz)) == []
    assert len(st.completed_bars([current], 'US', datetime(2026, 12, 3, 16, 31, tzinfo=tz))) == 1
    with pytest.raises(st.mk.DataError, match='inconsistent'):
        st.completed_bars([{**current, 'h': 99}], 'US', datetime(2026, 12, 4, tzinfo=tz))
    assert len(st.completed_bars([current, {**current, 't': current['t'] + 18000, 'v': 99}], 'US', datetime(2026, 12, 4, tzinfo=tz))) == 1
    with pytest.raises(st.mk.DataError, match='Duplicate'):
        st.completed_bars([current, {**current, 'c': 102}], 'US', datetime(2026, 12, 4, tzinfo=tz))


def test_insufficient_warmup_and_invalid_money_do_not_produce_a_result():
    candles = bars([100] * 60)
    with pytest.raises(st.mk.DataError, match='51 earlier'):
        st.compare(candles, st.ComparisonIn(ticker='TEST', start_date=candles[1]['date'], end_date=candles[-1]['date']))
    with pytest.raises(ValidationError):
        inputs(candles, capital=float('nan'))


def test_read_only_api_reports_provenance_and_rejects_currency_mismatch(monkeypatch):
    candles = bars([100] * 60)
    async def chart(*args, **kwargs):
        assert kwargs['period1'] < candles[0]['t'] + 200 * 86400
        return {'currency': 'USD'}, candles
    async def quote(symbol):
        return None
    monkeypatch.setattr(st.mk, 'chart', chart)
    monkeypatch.setattr(st.mk, 'safe_quote', quote)
    app = FastAPI(); app.include_router(st.router, prefix='/api')
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            body = inputs(candles).model_dump(mode='json')
            response = await client.post('/api/strategies/compare', json=body)
            assert response.status_code == 200, response.text
            assert response.json()['method_version'] == 'daily-long-v1'
            assert len(response.json()['strategies']) == 4
            response = await client.post('/api/strategies/compare', json={**body, 'market': 'ASX'})
            assert response.status_code == 422 and 'currency' in response.json()['detail']
    asyncio.run(run())
