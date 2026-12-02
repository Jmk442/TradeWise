"""Exercise source import and practice flow with an isolated in-memory database.

Install test extras with pip install -r backend/tests/requirements.txt.
"""
import asyncio
import importlib.util
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from mongomock_motor import AsyncMongoMockClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import learning

ARTICLE = '''<article><div class="entry-content"><h2>Alex Example, Research Firm</h2>
<h4>BUY – Example Mining (BHP)</h4><p>Rising copper output is the analyst's stated reason.</p>
<h4>HOLD – Example Bank (CBA)</h4><p>Watch funding costs and margins.</p>
<h2>Pat Example, Other Firm</h2><h4>SELL – Example Mining (BHP)</h4><p>This analyst sees valuation risk.</p>
</div></article>'''


def quote(symbol):
    return {"symbol": symbol, "price": 40.0, "as_of": datetime.now(timezone.utc).isoformat(),
            "currency": "AUD" if symbol.endswith('.AX') else "USD", "exchange": "ASX"}


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv('MONGO_URL', 'mongodb://127.0.0.1:27017')
    monkeypatch.setenv('DB_NAME', 'tradewise_unit_tests')
    fake_ai = types.ModuleType('ai_assess')
    fake_ai.run_assessment = None
    monkeypatch.setitem(sys.modules, 'ai_assess', fake_ai)
    spec = importlib.util.spec_from_file_location('learning_test_server', Path(__file__).resolve().parents[1] / 'server.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.client.close()
    module.db = AsyncMongoMockClient().tradewise_unit_tests
    async def no_history(*args, **kwargs):
        raise learning.mk.DataError("History unavailable in this fixture")
    monkeypatch.setattr(learning.mk, 'chart', no_history)
    learning._sync_lock = asyncio.Lock()
    return module


def test_parser_keeps_opinions_and_analysts_separate():
    item = {'link': 'https://thebull.com.au/18-share-tips/example/', 'published': '2026-12-01T00:00:00+00:00', 'title': 'Weekly ideas'}
    ideas = learning.bull_ideas(ARTICLE, item)
    assert [(x['ticker'], x['stance']) for x in ideas] == [('BHP', 'buy'), ('CBA', 'hold'), ('BHP', 'sell')]
    assert ideas[2]['analyst'] == 'Pat Example, Other Firm'
    assert all('entry' not in x and 'stop' not in x and 'target' not in x for x in ideas)
    assert learning.idea_key('source', ideas[0]) != learning.idea_key('source', ideas[2])


def test_news_requires_publisher_ticker_and_keeps_direction_unknown():
    item = {'link': 'https://www.stocktitan.net/news/AAPL/example.html', 'title': 'Apple announcement', 'published': '2026-12-01T00:00:00Z'}
    assert learning.stocktitan_idea(item)['stance'] == 'watch'
    assert learning.stocktitan_idea(item)['market'] == 'US'
    assert learning.stocktitan_idea({**item, 'link': 'https://other.example/news/AAPL/example.html'}) is None
    assert learning.stocktitan_idea({**item, 'link': 'https://www.stocktitan.net/news/no-ticker/'}) is None


def test_feedback_waits_for_a_newer_price_and_never_backdates_entry():
    idea = {'baseline': {'price': 100, 'as_of': '2026-12-01T01:00:00Z'}}
    assert learning.feedback(idea, None)['change_pct'] is None
    assert learning.feedback(idea, {'price': 110, 'as_of': '2026-12-01T00:59:00Z'})['change_pct'] is None
    assert learning.feedback(idea, {'price': 110, 'as_of': '2026-12-01T02:00:00Z'})['change_pct'] == 10
    assert learning.timestamp('2026-12-01') is None


def test_market_review_explains_supplied_data_and_flags_missing_or_stale_quotes():
    now = datetime.now(timezone.utc)
    idea = {'source_url': 'https://example.com/article', 'published_at': now.isoformat()}
    bars = [{'t': int((now - timedelta(days=25 - i)).timestamp()), 'o': 30 + i,
             'h': 32 + i, 'l': 29 + i, 'c': 31 + i, 'v': 1000} for i in range(25)]
    review = learning.market_review(idea, quote('BHP.AX'), bars)
    assert review['status'] == 'ready'
    assert any('below the 20-bar average' in o['observation'] for o in review['observations'])
    assert any('34 to 56' in o['observation'] for o in review['observations'])
    assert learning.market_review(idea, None, [])['status'] == 'needs_data'
    old_quote = {**quote('BHP.AX'), 'as_of': (now - timedelta(days=10)).isoformat()}
    assert learning.market_review(idea, old_quote, bars)['status'] == 'needs_data'
    assert learning.market_review(idea, {**old_quote, 'as_of': None}, bars)['status'] == 'needs_data'


def test_idea_endpoint_starts_with_three_and_validates_the_requested_limit(server, monkeypatch):
    async def run():
        await server.ensure_sources()
        source = await server.db.sources.find_one({'slug': 'stocktitan-news'})
        for i in range(5):
            await server.db.learning_ideas.insert_one({'_id': f'idea-{i}', 'ticker': 'AAPL', 'market': 'US', 'symbol': 'AAPL',
                'source_id': str(source['_id']), 'source_kind': 'Company announcement',
                'published_at': datetime.now(timezone.utc).isoformat(), 'baseline': None})
        async def safe_quote(symbol):
            return quote(symbol)
        monkeypatch.setattr(learning.mk, 'safe_quote', safe_quote)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url='http://test') as client:
            assert len((await client.get('/api/learning/ideas?market=US')).json()['items']) == 3
            assert len((await client.get('/api/learning/ideas?market=US&limit=6')).json()['items']) == 5
            assert (await client.get('/api/learning/ideas?limit=0')).status_code == 422
            assert (await client.get('/api/learning/ideas?limit=31')).status_code == 422
    asyncio.run(run())


def test_import_retry_failure_and_practice_flow(server, monkeypatch):
    async def run():
        await server.ensure_sources()
        now = datetime.now(timezone.utc).isoformat()
        item = {'link': 'https://www.stocktitan.net/news/AAPL/example.html', 'title': 'Apple announces earnings', 'published': now, 'summary': ''}
        async def fetch(url):
            return ([item], None) if 'stocktitan' in url else ([], None)
        async def safe_quote(symbol):
            return quote(symbol)
        monkeypatch.setattr(learning.feeds, 'fetch_feed', fetch)
        monkeypatch.setattr(learning.mk, 'safe_quote', safe_quote)
        first = await learning.sync(server.db)
        assert first['imported'] == 1
        original = await server.db.learning_ideas.find_one({})
        assert await server.db.learning_ideas.count_documents({}) == 1
        await learning.sync(server.db, force=True)
        assert await server.db.learning_ideas.count_documents({}) == 1
        assert (await server.db.learning_ideas.find_one({}))['baseline'] == original['baseline']
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            assert (await client.get('/api/learning/ideas?market=ASX')).json()['items'] == []
            response = await client.get('/api/learning/ideas?market=US')
            assert response.status_code == 200
            idea = response.json()['items'][0]
            assert idea['ticker'] == 'AAPL'
            body = {'learning_id': idea['id'], 'kind': 'simulated', 'ticker': 'AAPL', 'market': 'US',
                    'entry_price': 40, 'quantity': 2, 'entry_time': now,
                    'learning_plan': {'reason': 'I will compare the earnings with expectations.',
                                      'risk': 'Margins could fall even if sales increase.',
                                      'review_on': datetime.now().date().isoformat()}}
            assert (await client.post('/api/trades', json={**body, 'kind': 'actual'})).status_code == 422
            assert (await client.post('/api/trades', json={**body, 'ticker': 'MSFT'})).status_code == 422
            assert (await client.post('/api/trades', json={**body, 'learning_plan': None})).status_code == 422
            saved = await client.post('/api/trades', json=body)
            assert saved.status_code == 200, saved.text
            trade = saved.json()
            assert trade['kind'] == 'simulated'
            assert trade['learning']['source_url'] == item['link']
            assert isinstance(trade['learning_plan']['review_on'], str)
            assert trade['unrealised_pnl'] == 0
            closed = await client.patch('/api/trades/' + trade['id'], json={'status': 'closed', 'exit_price': 45, 'exit_time': now})
            assert closed.status_code == 200
            assert closed.json()['realised_pnl'] == 10
            # Ordinary callers and legacy records continue to work without learning fields.
            ordinary = {k: v for k, v in body.items() if k not in ('learning_id', 'learning_plan')}
            assert (await client.post('/api/trades', json=ordinary)).status_code == 200
        async def failing(url):
            return [], 'Feed unavailable'
        monkeypatch.setattr(learning.feeds, 'fetch_feed', failing)
        await learning.sync(server.db, force=True)
        assert await server.db.learning_ideas.count_documents({}) == 1
        source = await server.db.sources.find_one({'slug': 'stocktitan-news'})
        assert source['learning_sync']['error']
        assert source['learning_sync']['succeeded_at']
    asyncio.run(run())


def test_unfollow_hides_ideas_and_missing_baseline_recovers(server, monkeypatch):
    async def run():
        await server.ensure_sources()
        source = await server.db.sources.find_one({'slug': 'stocktitan-news'})
        await server.db.learning_ideas.insert_one({'_id': 'test-idea', 'ticker': 'AAPL', 'market': 'US', 'symbol': 'AAPL',
            'source_id': str(source['_id']), 'source_name': source['name'], 'source_kind': 'Company announcement',
            'stance': 'watch', 'published_at': datetime.now(timezone.utc).isoformat(), 'baseline': None})
        async def safe_quote(symbol):
            return quote(symbol)
        monkeypatch.setattr(learning.mk, 'safe_quote', safe_quote)
        result = await server.learning_ideas('US')
        assert result['items'][0]['baseline']['price'] == 40
        await server.db.sources.update_one({'_id': source['_id']}, {'$set': {'followed': False}})
        assert (await server.learning_ideas('US'))['items'] == []
        assert await server.db.learning_ideas.count_documents({}) == 1
    asyncio.run(run())


def test_asx_imports_keep_conflicting_analysts_and_skip_bad_dates(server, monkeypatch):
    async def run():
        await server.ensure_sources()
        item = {'link': 'https://thebull.com.au/18-share-tips/example/',
                'title': 'Weekly share ideas', 'published': datetime.now(timezone.utc).isoformat()}
        stale = {**item, 'link': 'https://thebull.com.au/18-share-tips/old/',
                 'published': (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()}
        future = {**item, 'published': (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}
        async def fetch(url):
            return ([item, stale, future, {**item, 'published': None}], None) if 'thebull' in url else ([], None)
        requests = []
        class PublicArticle:
            def __init__(self, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def get(self, url, **kwargs):
                requests.append(url)
                return httpx.Response(200, text=ARTICLE, request=httpx.Request('GET', url))
        async def safe_quote(symbol):
            await asyncio.sleep(0)
            return quote(symbol)
        monkeypatch.setattr(learning.feeds, 'fetch_feed', fetch)
        monkeypatch.setattr(learning.httpx, 'AsyncClient', PublicArticle)
        monkeypatch.setattr(learning.mk, 'safe_quote', safe_quote)
        results = await asyncio.gather(learning.sync(server.db), learning.sync(server.db))
        assert sum(r['imported'] for r in results) == 3
        assert requests == [item['link']]
        rows = (await server.learning_ideas('ASX'))['items']
        assert len(rows) == 3
        assert all(r['symbol'].endswith('.AX') and r['currency'] == 'AUD' for r in rows)
        assert len({r['id'] for r in rows}) == 3
        assert (await server.learning_ideas('US'))['items'] == []
    asyncio.run(run())


def test_existing_video_sources_are_retired_and_only_smb_is_seeded(server, monkeypatch):
    async def run():
        ids = []
        for slug in ('tradertv-live', 'bear-bull-traders'):
            record = server.Source(slug=slug, name=slug, url='https://example.com/', region='US',
                                   feed_url='https://example.com/videos.xml', feed_type='YouTube').to_mongo()
            ids.append((await server.db.sources.insert_one(record)).inserted_id)
        await server.ensure_sources()
        await server.ensure_sources()
        active = await server.list_sources()
        assert {s['slug'] for s in active} == {'the-bull-share-tips', 'stocktitan-news', 'smb-capital'}
        assert [s['slug'] for s in active if s['feed_type'] == 'YouTube'] == ['smb-capital']
        for source_id in ids:
            source = await server.db.sources.find_one({'_id': source_id})
            assert source['archived'] is True and source['followed'] is False
            with pytest.raises(server.HTTPException) as error:
                await server.toggle_source(str(source_id), True)
            assert error.value.status_code == 404
        requested = []
        async def fetch(url):
            requested.append(url)
            return [], None
        monkeypatch.setattr(server.feeds, 'fetch_feed', fetch)
        await server.feed()
        assert len(requested) == 3
        assert 'https://example.com/videos.xml' not in requested
    asyncio.run(run())


def test_historical_check_excludes_decision_day_close_and_models_a_stop_gap(server, monkeypatch):
    async def run():
        tz = server.ZoneInfo('America/New_York')
        day = datetime.now(tz).date() - timedelta(days=30)
        decision = datetime.combine(day, datetime.min.time(), tzinfo=tz).replace(hour=11)
        def bar(when, price):
            return {'t': int(when.timestamp()), 'o': price, 'h': price + 2, 'l': price - 2, 'c': price, 'v': 100}
        prior = bar(decision - timedelta(days=1), 100)
        not_yet_known = bar(decision.replace(hour=9, minute=30), 900)
        subsequent = bar((decision + timedelta(days=1)).replace(hour=9, minute=30), 80)
        calls = 0
        async def chart(*args, **kwargs):
            nonlocal calls
            calls += 1
            return {}, [prior, not_yet_known] if calls == 1 else [subsequent]
        monkeypatch.setattr(server.mk, 'chart', chart)
        body = server.HistoricalIn(ticker='AAPL', market='US', decision_at=decision.isoformat(),
            entry_price=100, quantity=1, stop=95, target=110, horizon='5d', slippage_pct=0)
        result = await server.historical(body)
        assert result['known_at_decision']['prior_close'] is None  # fewer than five earlier bars; never 900
        assert result['exit_price'] == 80 and result['net_pnl'] == -20
        assert any('opened through the stop' in note for note in result['notes'])
    asyncio.run(run())
