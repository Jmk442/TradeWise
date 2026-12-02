import asyncio
import logging
import os
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import Annotated, Any, List, Literal, Optional
from zoneinfo import ZoneInfo

from bson import ObjectId
from dateutil import parser as dparser
from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_serializer, field_validator
from starlette.middleware.cors import CORSMiddleware

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

import market as mk  # noqa: E402
import feeds  # noqa: E402
import channels as chn  # noqa: E402
import calendar_data as cal  # noqa: E402
import learning  # noqa: E402
import strategies  # noqa: E402
from ai_assess import run_assessment  # noqa: E402

client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=10000)
db = client[os.environ["DB_NAME"]]
app = FastAPI()
api = APIRouter(prefix="/api")
logger = logging.getLogger("tradewise")
logging.basicConfig(level=logging.INFO)


@app.get("/health")
async def health():
    try:
        await asyncio.wait_for(db.command("ping"), timeout=5)
    except Exception:
        raise HTTPException(503, "Database connection is unavailable.")
    return {"status": "ok", "build_commit": os.environ.get("RENDER_GIT_COMMIT"),
            "ai_configured": bool(os.environ.get("OPENAI_API_KEY") or os.environ.get("EMERGENT_LLM_KEY"))}

PyObjectId = Annotated[str, BeforeValidator(lambda v: str(v) if isinstance(v, ObjectId) else v)]
Market = Literal["US", "ASX"]


def now_iso():
    return datetime.now(timezone.utc).isoformat()


class BaseDocument(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    id: Optional[PyObjectId] = Field(default=None, alias="_id")

    @classmethod
    def from_mongo(cls, doc):
        return cls.model_validate(doc) if doc else None

    def to_mongo(self):
        d = self.model_dump(by_alias=True, exclude={"id"})
        d.pop("_id", None)
        return d

    def out(self):
        return self.model_dump()


def oid(s):
    if not ObjectId.is_valid(s):
        raise HTTPException(404, "Not found")
    return ObjectId(s)


def data_error(e):
    raise HTTPException(422, str(e))


# ---------- Models ----------
class Source(BaseDocument):
    slug: str
    name: str
    url: str
    region: str = "US"
    feed_url: Optional[str] = None
    feed_type: str = "RSS"
    followed: bool = True
    note: str = "Candidate source. Not a verified profitable trader."
    created_at: str = Field(default_factory=now_iso)


class SourceIn(BaseModel):
    name: str
    url: str
    region: Literal["US", "AU", "Global"] = "US"
    feed_url: Optional[str] = None


class SetupIn(BaseModel):
    source_id: Optional[str] = None
    source_name: str
    ticker: str
    market: Market = "ASX"
    direction: Literal["long", "short"] = "long"
    reported_text: str
    entry: Optional[float] = None
    stop: Optional[float] = None
    target: Optional[float] = None
    exit: Optional[float] = None
    strategy: Optional[str] = None
    risks: Optional[str] = None
    source_url: Optional[str] = None
    published_at: Optional[str] = None
    origin: Literal["manual", "feed", "telegram", "discord"] = "manual"
    outcome: Literal["unknown", "win", "loss", "scratch"] = "unknown"


class Setup(BaseDocument, SetupIn):
    ext_key: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class OutcomeIn(BaseModel):
    outcome: Literal["unknown", "win", "loss", "scratch"]
    exit: Optional[float] = None


class LearningPlan(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)
    risk: str = Field(min_length=1, max_length=2000)
    review_on: date

    @field_validator("reason", "risk", mode="before")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_serializer("review_on")
    def serialize_review_on(self, value):
        return value.isoformat()


class TradeIn(BaseModel):
    kind: Literal["actual", "simulated", "hypothetical"]
    ticker: str
    market: Market = "ASX"
    direction: Literal["long", "short"] = "long"
    entry_price: float = Field(gt=0)
    entry_time: Optional[str] = None
    quantity: float = Field(gt=0)
    stop: Optional[float] = Field(default=None, gt=0)
    target: Optional[float] = Field(default=None, gt=0)
    status: Literal["open", "closed"] = "open"
    exit_price: Optional[float] = Field(default=None, gt=0)
    exit_time: Optional[str] = None
    notes: Optional[str] = None
    assessment_id: Optional[str] = None
    setup_id: Optional[str] = None
    fees: float = Field(default=0, ge=0)
    learning_id: Optional[str] = None
    learning_plan: Optional[LearningPlan] = None


class Trade(BaseDocument, TradeIn):
    symbol: str
    exchange: Optional[str] = None
    currency: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class TradeUpdate(BaseModel):
    status: Optional[Literal["open", "closed"]] = None
    exit_price: Optional[float] = Field(default=None, gt=0)
    exit_time: Optional[str] = None
    stop: Optional[float] = Field(default=None, gt=0)
    target: Optional[float] = Field(default=None, gt=0)
    notes: Optional[str] = None


class AssessIn(BaseModel):
    ticker: str
    market: Market = "ASX"
    direction: Literal["long", "short"] = "long"
    entry_price: Optional[float] = Field(default=None, gt=0)
    quantity: Optional[float] = Field(default=None, gt=0)
    buy_time: Optional[str] = None
    stop: Optional[float] = Field(default=None, gt=0)
    target: Optional[float] = Field(default=None, gt=0)
    notes: Optional[str] = None


class Assessment(BaseDocument):
    input: dict
    symbol: str
    quote: dict
    levels: dict
    news: list
    result: dict
    pnl_scenarios: list
    created_at: str = Field(default_factory=now_iso)


class HistoricalIn(BaseModel):
    ticker: str
    market: Market = "ASX"
    direction: Literal["long", "short"] = "long"
    decision_at: str
    entry_price: Optional[float] = Field(default=None, gt=0)
    quantity: float = Field(default=1, gt=0)
    stop: Optional[float] = Field(default=None, gt=0)
    target: Optional[float] = Field(default=None, gt=0)
    fees_per_side: float = Field(default=0, ge=0)
    slippage_pct: float = Field(default=0.05, ge=0, le=5)
    horizon: Literal["same_day", "5d", "20d"] = "same_day"


class ImportIn(BaseModel):
    text: str = Field(min_length=3, max_length=20000)
    platform: Literal["telegram", "discord"]


# ---------- Helpers ----------
def pnl(direction, entry, price, qty):
    if entry is None or price is None or qty is None:
        return None
    diff = (price - entry) if direction == "long" else (entry - price)
    return round(diff * qty, 2)


async def quotes_for(symbols):
    uniq = list(set(symbols))
    res = await asyncio.gather(*(mk.safe_quote(s) for s in uniq))
    return dict(zip(uniq, res))


def parse_dt(s, market):
    if not s:
        return None
    try:
        d = dparser.parse(s)
    except (ValueError, OverflowError):
        raise HTTPException(422, f"Could not read the date/time '{s}'.")
    if d.tzinfo is None:
        d = d.replace(tzinfo=ZoneInfo(mk.MARKETS[market]["tz"]))
    return d


def check_levels(direction, entry, stop, target):
    if not entry:
        return
    long = direction == "long"
    if stop and ((stop >= entry) if long else (stop <= entry)):
        raise HTTPException(422, f"For a {direction} trade the stop-loss should be {'below' if long else 'above'} the entry price.")
    if target and ((target <= entry) if long else (target >= entry)):
        raise HTTPException(422, f"For a {direction} trade the target should be {'above' if long else 'below'} the entry price.")


def iso_in_market(s, market):
    d = parse_dt(s, market)
    return d.isoformat() if d else None


# ---------- Market ----------
@api.get("/")
async def root():
    return {"app": "TradeWise", "orders": "TradeWise never executes orders."}


@api.get("/market/overview")
async def market_overview(market: Market = "ASX"):
    cfg = mk.MARKETS[market]
    status = mk.market_status(market)
    index = await mk.safe_quote(cfg["index"])
    try:
        _, intraday = await mk.chart(cfg["index"], "5d", "5m")
        fh = mk.first_hour(intraday, market)
    except mk.DataError:
        fh = None
    return {"status": status, "index": index, "index_name": cfg["index_name"], "fetched_at": now_iso(),
            "session": mk.session_info(market), "first_hour": fh,
            "events_note": "Economic and company events are listed in the calendar below."}


@api.get("/sessions")
async def sessions():
    return [{**mk.session_info(m), "state": mk.market_status(m)["state"], "reason": mk.market_status(m)["reason"]} for m in ("ASX", "US")]


@api.get("/quote/{ticker}")
async def get_quote(ticker: str, market: Market = "ASX"):
    try:
        return await mk.quote(mk.normalize(ticker, market))
    except mk.DataError as e:
        data_error(e)


@api.get("/chart/{ticker}")
async def get_chart(ticker: str, market: Market = "ASX", range: str = "3mo", interval: str = "1d"):
    if range not in {"1d", "5d", "1mo", "3mo", "6mo", "1y"} or interval not in {"5m", "15m", "1h", "1d"}:
        raise HTTPException(422, "Unsupported range/interval")
    try:
        meta, candles = await mk.chart(mk.normalize(ticker, market), range, interval)
    except mk.DataError as e:
        data_error(e)
    return {"currency": meta.get("currency"), "candles": candles, "source": mk.SOURCE_LABEL}


@api.get("/news/{ticker}")
async def get_news(ticker: str, market: Market = "ASX"):
    try:
        return await mk.news(mk.normalize(ticker, market))
    except mk.DataError as e:
        data_error(e)


# ---------- Analyse ----------
@api.post("/assess")
async def assess(body: AssessIn):
    check_levels(body.direction, body.entry_price, body.stop, body.target)
    try:
        symbol = mk.normalize(body.ticker, body.market)
        q = await mk.quote(symbol)
        _, daily = await mk.chart(symbol, "6mo", "1d", ttl=600)
    except mk.DataError as e:
        data_error(e)
    if q.get("instrument_type") not in (None, "EQUITY", "ETF"):
        raise HTTPException(422, f"{symbol} is not an equity ({q.get('instrument_type')}). TradeWise covers equities only.")
    levels = mk.indicators(daily)
    news, company_ev, econ = await asyncio.gather(mk.news(symbol), cal.company_events(symbol), cal.economic(body.market))
    context = {
        "market": body.market, "symbol": symbol, "name": q["name"], "currency": q["currency"],
        "latest_quote": {k: q[k] for k in ("price", "previous_close", "change_pct", "day_high", "day_low", "volume", "as_of")},
        "data_note": "Delayed free data; may lag the live market.",
        "indicators_6mo_daily": levels, "last_10_daily_closes": [c["c"] for c in daily[-10:]],
        "news": news, "user_trade": body.model_dump(),
        "scheduled_company_events": company_ev if company_ev is not None else "unavailable",
        "scheduled_economic_events_this_week": (econ or [])[:12] if econ is not None else "unavailable",
        "market_context": "ASX stock: do not apply US trader commentary without evidence." if body.market == "ASX" else "US equity.",
    }
    try:
        result = await run_assessment(context)
    except Exception as e:
        logger.exception("AI assessment failed")
        raise HTTPException(502, f"AI assessment unavailable right now ({type(e).__name__}). Market data was retrieved; try again.")
    entry = body.entry_price or q["price"]
    qty = body.quantity
    pnl_rows = []
    if qty:
        for label, price in (("At stop-loss", body.stop), ("At target", body.target)):
            if price:
                pnl_rows.append({"label": label, "price": price, "pnl": pnl(body.direction, entry, price, qty)})
        for s in result.get("scenarios", []):
            for edge in ("price_low", "price_high"):
                if isinstance(s.get(edge), (int, float)):
                    pnl_rows.append({"label": f"{s['name'].title()} {edge.split('_')[1]}", "price": s[edge],
                                     "pnl": pnl(body.direction, entry, s[edge], qty)})
    a = Assessment(input={**body.model_dump(), "entry_used": entry}, symbol=symbol,
                   quote={k: v for k, v in q.items() if k != "spark"}, levels=levels, news=news, result=result,
                   pnl_scenarios=pnl_rows)
    r = await db.assessments.insert_one(a.to_mongo())
    a.id = str(r.inserted_id)
    return a.out()


def compare_scenarios(a: dict, current):
    if not current:
        return None
    base = a["quote"]["price"]
    rows = []
    for s in a["result"].get("scenarios", []):
        lo, hi = s.get("price_low"), s.get("price_high")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
            pos = "within range" if lo <= current["price"] <= hi else ("above range" if current["price"] > hi else "below range")
        else:
            pos = "no price range was given"
        rows.append({"name": s.get("name"), "position": pos})
    return {"price_then": base, "price_now": current["price"], "as_of": current["as_of"],
            "change_pct": round((current["price"] / base - 1) * 100, 2), "scenarios": rows}


@api.get("/assessments")
async def list_assessments(market: Optional[Market] = None):
    q = {"input.market": market} if market else {}
    docs = await db.assessments.find(q).sort("created_at", -1).to_list(50)
    return [{"id": str(d["_id"]), "symbol": d["symbol"], "created_at": d["created_at"], "price": d["quote"]["price"],
             "currency": d["quote"].get("currency"), "bottom_line": d["result"].get("bottom_line"),
             "market": d["input"].get("market")} for d in docs]


@api.get("/assessments/{aid}")
async def get_assessment(aid: str):
    a = Assessment.from_mongo(await db.assessments.find_one({"_id": oid(aid)}))
    if not a:
        raise HTTPException(404, "Assessment not found")
    out = a.out()
    out["comparison"] = compare_scenarios(out, await mk.safe_quote(a.symbol))
    return out


@api.post("/historical")
async def historical(body: HistoricalIn):
    try:
        symbol = mk.normalize(body.ticker, body.market)
    except mk.DataError as e:
        data_error(e)
    cfg = mk.MARKETS[body.market]
    tz = ZoneInfo(cfg["tz"])
    dt = parse_dt(body.decision_at, body.market).astimezone(tz)
    now = datetime.now(tz)
    if dt > now:
        raise HTTPException(422, "Decision time is in the future. Use Analyse for future scenarios.")
    if dt < now - timedelta(days=730):
        raise HTTPException(422, "Only the last two years are supported.")
    notes = []
    try:
        _, before = await mk.chart(symbol, interval="1d", period1=(dt - timedelta(days=60)).timestamp(), period2=dt.timestamp(), ttl=3600)
        # A daily timestamp is its open, not the time its high/low/close became known.
        before = [c for c in before if datetime.fromtimestamp(c["t"], tz).date() < dt.date()]
        intraday = body.horizon == "same_day" and (now - dt).days <= 55
        if intraday:
            close_time = cfg["early"] if dt.date().isoformat() in cfg["early_close"] else cfg["close"]
            day_close = dt.replace(hour=close_time.hour, minute=close_time.minute, second=0)
            _, after = await mk.chart(symbol, interval="5m", period1=dt.timestamp(), period2=day_close.timestamp() + 60, ttl=3600)
            after = [c for c in after if dt.timestamp() - 1 <= c["t"] < day_close.timestamp() and c["t"] + 300 <= now.timestamp()]
            notes.append("Intraday 5-minute bars from the decision time to that day's close.")
        else:
            days = {"same_day": 1, "5d": 5, "20d": 20}[body.horizon]
            _, after = await mk.chart(symbol, interval="1d", period1=(dt - timedelta(days=1)).timestamp(),
                                       period2=(dt + timedelta(days=days * 2 + 4)).timestamp(), ttl=3600)
            after_open = dt.time() > cfg["open"]
            after = strategies.completed_bars(after, body.market, now)
            after = [c for c in after if (datetime.fromtimestamp(c["t"], tz).date() > dt.date()) or
                     (not after_open and datetime.fromtimestamp(c["t"], tz).date() == dt.date())][:days]
            if body.horizon == "same_day":
                notes.append("Intraday bars are only available for the last ~55 days, so daily bars were used.")
            notes.append("Daily bars: the path within each day is unknown." + (" Decision was after the open, so evaluation starts next session." if after_open else ""))
    except mk.DataError as e:
        data_error(e)
    if not after:
        raise HTTPException(422, "No price data after that time (market closed, holiday or no coverage).")
    entry = body.entry_price or after[0]["o"]
    check_levels(body.direction, entry, body.stop, body.target)
    if not body.entry_price:
        notes.append("No entry price given: used the first available open after the decision time.")
    hit, exit_price, exit_t = None, after[-1]["c"], after[-1]["t"]
    for c in after:
        price, reason, ambiguous = strategies.exit_for_bar(c, body.stop, body.target, body.direction)
        if price is not None:
            if ambiguous:
                notes.append("Stop and target were both inside the same bar; order is unknown, so the stop was assumed first (conservative).")
            if reason == "stop at opening gap":
                notes.append("Price opened through the stop; the opening price was used before slippage, rather than assuming a fill at the stop level.")
            hit = "stop" if reason.startswith("stop") else "target"
            exit_price, exit_t = price, c["t"]
            break
    gross = pnl(body.direction, entry, exit_price, body.quantity)
    fees = round(body.fees_per_side * 2, 2)
    slippage = round((entry + exit_price) * body.quantity * body.slippage_pct / 100, 2)
    info = mk.indicators(before) if before else {}
    return {
        "symbol": symbol, "currency": cfg["currency"], "decision_at": dt.isoformat(), "entry": entry,
        "entry_at": dt.isoformat() if body.entry_price else datetime.fromtimestamp(after[0]["t"], tz).isoformat(),
        "inputs": body.model_dump(mode="json"),
        "exit_price": exit_price, "exit_at": datetime.fromtimestamp(exit_t, tz).isoformat(), "exit_reason": hit or "end of window",
        "high": max(c["h"] for c in after), "low": min(c["l"] for c in after),
        "move_pct": round((after[-1]["c"] / entry - 1) * 100, 2),
        "gross_pnl": gross, "fees": fees, "slippage": slippage, "net_pnl": round(gross - fees - slippage, 2),
        "stop_reached": hit == "stop", "target_reached": hit == "target",
        "known_at_decision": {"prior_close": info.get("last_close"), "high_20d": info.get("high_20d"),
                              "low_20d": info.get("low_20d"), "sma_20": info.get("sma_20"),
                              "note": "Only data dated before the decision time is used here (no look-ahead)."},
        "candles": after, "notes": notes, "source": mk.SOURCE_LABEL,
    }


# ---------- Sources & Feeds ----------
async def ensure_sources():
    await db.sources.update_many({"slug": {"$in": feeds.RETIRED_SOURCE_SLUGS}},
                                 {"$set": {"followed": False, "archived": True}})
    for s in feeds.DEFAULT_SOURCES:
        if not await db.sources.find_one({"slug": s["slug"]}):
            await db.sources.insert_one(Source(**s).to_mongo())


@api.get("/sources")
async def list_sources():
    docs = await db.sources.find({"archived": {"$ne": True}}).sort("created_at", 1).to_list(100)
    return [Source.from_mongo(d).out() for d in docs]


@api.post("/sources")
async def add_source(body: SourceIn):
    slug = "".join(ch if ch.isalnum() else "-" for ch in body.name.lower()).strip("-")
    if await db.sources.find_one({"slug": slug}):
        raise HTTPException(409, "A source with that name already exists.")
    s = Source(slug=slug, name=body.name, url=body.url, region=body.region, feed_url=body.feed_url or None)
    r = await db.sources.insert_one(s.to_mongo())
    s.id = str(r.inserted_id)
    return s.out()


@api.patch("/sources/{sid}")
async def toggle_source(sid: str, followed: bool):
    r = await db.sources.update_one({"_id": oid(sid), "archived": {"$ne": True}}, {"$set": {"followed": followed}})
    if not r.matched_count:
        raise HTTPException(404, "Source not found")
    return {"ok": True}


@api.get("/feed")
async def feed():
    sources = [Source.from_mongo(d) for d in await db.sources.find({"followed": True, "archived": {"$ne": True}, "feed_url": {"$ne": None}}).to_list(100)]
    results = await asyncio.gather(*(feeds.fetch_feed(s.feed_url) for s in sources))
    items, errors = [], []
    for s, (its, err) in zip(sources, results):
        if err:
            errors.append({"source": s.name, "error": err})
        for it in its[:8]:
            items.append({**it, "source_id": s.id, "source_name": s.name, "feed_type": s.feed_type, "region": s.region})
    items.sort(key=lambda x: x.get("published") or "", reverse=True)
    return {"items": items, "errors": errors, "fetched_at": now_iso()}


@api.post("/import/parse")
async def import_parse(body: ImportIn):
    return {"candidates": feeds.parse_messages(body.text, body.platform)}


@api.post("/learning/sync")
async def sync_learning():
    return await learning.sync(db)


@api.get("/learning/ideas")
async def learning_ideas(market: Market = "ASX", limit: Annotated[int, Query(ge=1, le=30)] = 3):
    sources = await db.sources.find({"followed": True, "slug": {"$in": list(learning.SOURCES)}}).to_list(100)
    source_ids = [str(s["_id"]) for s in sources]
    docs = await db.learning_ideas.find({"market": market, "source_id": {"$in": source_ids}}).sort("published_at", -1).limit(limit).to_list(limit)
    quotes = await quotes_for([d["symbol"] for d in docs])
    async def history(symbol):
        try:
            _, candles = await mk.chart(symbol, "6mo", "1d", ttl=600)
            return symbol, candles
        except mk.DataError:
            return symbol, []
    histories = dict(await asyncio.gather(*(history(symbol) for symbol in quotes)))
    items = []
    now = datetime.now(timezone.utc)
    for doc in docs:
        q = quotes.get(doc["symbol"])
        currency = mk.MARKETS[market]["currency"]
        if q and q.get("currency") != currency:
            q = None
        if not doc.get("baseline") and q and q["price"] > 0:
            baseline = {"price": q["price"], "as_of": q["as_of"], "observed_at": now_iso()}
            await db.learning_ideas.update_one({"_id": doc["_id"], "baseline": None}, {"$set": {"baseline": baseline}})
            doc = await db.learning_ideas.find_one({"_id": doc["_id"]})
        published = learning.timestamp(doc.get("published_at"))
        items.append({**doc, "id": str(doc["_id"]), "_id": None, "currency": currency,
                      "latest_price": q["price"] if q else None, "latest_price_at": q["as_of"] if q else None,
                      "historical": not published or now - published > timedelta(days=7),
                      "lesson": learning.lesson(doc), "feedback": learning.feedback(doc, q),
                      "review": learning.market_review(doc, q, histories.get(doc["symbol"], []))})
    return {"items": items, "sources": [{"name": s["name"], "region": s["region"], "sync": s.get("learning_sync")} for s in sources]}


# ---------- Setups & Freshness ----------
def freshness(s: dict, q):
    now = datetime.now(timezone.utc)
    pub = None
    if s.get("published_at"):
        try:
            pub = dparser.parse(s["published_at"])
            pub = pub if pub.tzinfo else pub.replace(tzinfo=timezone.utc)
        except (ValueError, OverflowError):
            pub = None
    if not pub or not s.get("source_url"):
        return "Setup requires review", "Missing original link or published time."
    if pub > now + timedelta(minutes=5):
        return "Setup requires review", "Published time is in the future. Check the timestamp."
    age_h = (now - pub).total_seconds() / 3600
    if age_h > 72:
        return "Historical example only", f"Published {int(age_h // 24)} days ago."
    if not q:
        return "Awaiting current market data", "Latest price unavailable."
    p, long = q["price"], s.get("direction", "long") == "long"
    stop, target, entry = s.get("stop"), s.get("target"), s.get("entry")
    if stop and ((p <= stop) if long else (p >= stop)):
        return "Original conditions no longer observed", "Price is through the reported stop."
    if target and ((p >= target) if long else (p <= target)):
        return "Original conditions no longer observed", "Price already reached the reported target."
    if entry and abs(p / entry - 1) > 0.05:
        return "Original conditions no longer observed", "Price has moved more than 5% from the reported entry."
    if age_h > 24:
        return "Setup requires review", "Older than one trading day; conditions may have changed."
    return "Source verified", "Linked to the original post with a timestamp; price still near reported levels."


async def enrich_setups(docs):
    setups = [Setup.from_mongo(d).out() for d in docs]
    syms = {}
    for s in setups:
        try:
            syms[s["id"]] = mk.normalize(s["ticker"], s["market"])
        except mk.DataError:
            syms[s["id"]] = None
    qs = await quotes_for([v for v in syms.values() if v])
    for s in setups:
        q = qs.get(syms[s["id"]]) if syms[s["id"]] else None
        s["latest_price"] = q["price"] if q else None
        s["latest_price_at"] = q["as_of"] if q else None
        s["currency"] = q["currency"] if q else None
        s["status"], s["status_reason"] = freshness(s, q)
    return setups


@api.get("/setups")
async def list_setups(market: Optional[Market] = None, source_id: Optional[str] = None):
    q = {}
    if market:
        q["market"] = market
    if source_id:
        q["source_id"] = source_id
    docs = await db.setups.find(q).sort("created_at", -1).to_list(100)
    return await enrich_setups(docs)


@api.post("/setups")
async def create_setup(body: SetupIn):
    try:
        mk.normalize(body.ticker, body.market)
    except mk.DataError as e:
        data_error(e)
    if body.published_at:
        p = parse_dt(body.published_at, body.market)
        if p > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise HTTPException(422, "Published time can't be in the future.")
    s = Setup(**body.model_dump())
    s.ticker = s.ticker.upper().lstrip("$")
    r = await db.setups.insert_one(s.to_mongo())
    return (await enrich_setups([await db.setups.find_one({"_id": r.inserted_id})]))[0]


@api.patch("/setups/{sid}/outcome")
async def setup_outcome(sid: str, body: OutcomeIn):
    r = await db.setups.update_one({"_id": oid(sid)}, {"$set": body.model_dump(exclude_none=True)})
    if not r.matched_count:
        raise HTTPException(404, "Setup not found")
    return {"ok": True}


@api.delete("/setups/{sid}")
async def delete_setup(sid: str):
    r = await db.setups.delete_one({"_id": oid(sid)})
    if not r.deleted_count:
        raise HTTPException(404, "Setup not found")
    return {"ok": True}


@api.get("/sources/{sid}/scorecard")
async def scorecard(sid: str):
    src = Source.from_mongo(await db.sources.find_one({"_id": oid(sid)}))
    if not src:
        raise HTTPException(404, "Source not found")
    setups = [Setup.from_mongo(d) for d in await db.setups.find({"source_id": sid}).to_list(1000)]
    n = len(setups)

    def pct(cond):
        return round(sum(1 for s in setups if cond(s)) / n * 100) if n else None

    evaluable = [s for s in setups if s.entry and (s.exit or s.stop) and s.published_at and s.source_url and s.outcome != "unknown"]
    delays = []
    for s in setups:
        if s.published_at:
            try:
                p = dparser.parse(s.published_at)
                p = p if p.tzinfo else p.replace(tzinfo=timezone.utc)
                delays.append((dparser.parse(s.created_at) - p).total_seconds() / 3600)
            except (ValueError, OverflowError):
                pass
    stats = None
    if len(evaluable) >= 5:
        wins = sum(1 for s in evaluable if s.outcome == "win")
        losses = sum(1 for s in evaluable if s.outcome == "loss")
        stats = {"wins": wins, "losses": losses, "scratches": len(evaluable) - wins - losses,
                 "win_rate_pct": round(wins / len(evaluable) * 100)}
    return {
        "source": src.out(), "logged_setups": n, "evaluable_setups": len(evaluable), "min_for_stats": 5,
        "with_link_pct": pct(lambda s: bool(s.source_url)), "with_timestamp_pct": pct(lambda s: bool(s.published_at)),
        "with_entry_pct": pct(lambda s: s.entry is not None),
        "with_exit_pct": pct(lambda s: s.exit is not None or s.stop is not None),
        "losing_trades_recorded": sum(1 for s in setups if s.outcome == "loss"),
        "median_hours_to_log": round(sorted(delays)[len(delays) // 2], 1) if delays else None,
        "stats": stats,
        "note": "Based only on setups you logged. Not ranked by self-reported profit or popularity.",
    }


# ---------- Trades ----------
async def enrich_trades(docs):
    trades = [Trade.from_mongo(d).out() for d in docs]
    qs = await quotes_for([t["symbol"] for t in trades if t["status"] == "open"])
    aids = [ObjectId(t["assessment_id"]) for t in trades if t.get("assessment_id") and ObjectId.is_valid(t["assessment_id"])]
    amap = {str(a["_id"]): a for a in await db.assessments.find({"_id": {"$in": aids}}).to_list(500)}
    learning_ids = [t["learning_id"] for t in trades if t.get("learning_id")]
    ideas = {d["_id"]: d for d in await db.learning_ideas.find({"_id": {"$in": learning_ids}}).to_list(500)} if learning_ids else {}
    for t in trades:
        q = qs.get(t["symbol"]) if t["status"] == "open" else None
        t["latest_price"] = q["price"] if q else None
        t["latest_price_at"] = q["as_of"] if q else None
        t["unrealised_pnl"] = pnl(t["direction"], t["entry_price"], t["latest_price"], t["quantity"]) if t["status"] == "open" else None
        gross = pnl(t["direction"], t["entry_price"], t["exit_price"], t["quantity"]) if t["status"] == "closed" and t["exit_price"] else None
        t["realised_pnl"] = round(gross - (t.get("fees") or 0), 2) if gross is not None else None
        flags = []
        if t["status"] == "open" and q:
            long = t["direction"] == "long"
            if t.get("stop") and ((q["price"] <= t["stop"]) if long else (q["price"] >= t["stop"])):
                flags.append("Price is at or through your stop-loss.")
            if t.get("target") and ((q["price"] >= t["target"]) if long else (q["price"] <= t["target"])):
                flags.append("Price has reached your target.")
        if t["status"] == "open" and not q:
            flags.append("Latest price unavailable.")
        if t["kind"] == "actual" and not t.get("entry_time"):
            flags.append("Entry time not recorded.")
        a = amap.get(t.get("assessment_id") or "")
        if a:
            t["assessment"] = {"id": str(a["_id"]), "created_at": a["created_at"], "price": a["quote"]["price"],
                               "bottom_line": a["result"].get("bottom_line")}
            ref = q["price"] if q else t.get("exit_price")
            if ref:
                t["assessment"]["change_since_pct"] = round((ref / a["quote"]["price"] - 1) * 100, 2)
                if abs(t["assessment"]["change_since_pct"]) >= 5 and t["status"] == "open":
                    flags.append(f"Moved {t['assessment']['change_since_pct']}% since your assessment.")
        t["needs_review"] = flags
        idea = ideas.get(t.get("learning_id"))
        if idea:
            t["learning"] = {"source_name": idea["source_name"], "source_url": idea["source_url"],
                             "published_at": idea["published_at"], "stance": idea["stance"],
                             "headline": idea["headline"], "source_kind": idea["source_kind"]}
            plan = t.get("learning_plan") or {}
            review_on = plan.get("review_on")
            if review_on and review_on <= datetime.now(ZoneInfo(mk.MARKETS[t["market"]]["tz"])).date().isoformat():
                flags.append("Your practice review date has arrived. Compare the result with your original reasoning.")
    return trades


@api.get("/trades")
async def list_trades(market: Optional[Market] = None, kind: Optional[str] = None):
    q = {}
    if market:
        q["market"] = market
    if kind:
        q["kind"] = kind
    return await enrich_trades(await db.trades.find(q).sort("created_at", -1).to_list(500))


@api.post("/trades")
async def create_trade(body: TradeIn):
    if body.learning_id:
        idea = await db.learning_ideas.find_one({"_id": body.learning_id})
        if not idea:
            raise HTTPException(404, "Learning idea not found.")
        if body.kind != "simulated" or not body.learning_plan:
            raise HTTPException(422, "Learning ideas need a practice trade with your reasoning, risk and review date.")
        if body.market != idea["market"] or body.ticker.upper().removesuffix(".AX") != idea["ticker"]:
            raise HTTPException(422, "The practice stock and market must match the original learning idea.")
        if not body.entry_time:
            raise HTTPException(422, "Record when you made this practice decision.")
    if body.status == "closed" and not (body.exit_price and body.exit_time):
        raise HTTPException(422, "A closed trade needs an actual exit price and exit time.")
    check_levels(body.direction, body.entry_price, body.stop, body.target)
    body.entry_time = iso_in_market(body.entry_time, body.market)
    body.exit_time = iso_in_market(body.exit_time, body.market)
    try:
        symbol = mk.normalize(body.ticker, body.market)
    except mk.DataError as e:
        data_error(e)
    q = await mk.safe_quote(symbol)
    if q is None:
        try:
            await mk.quote(symbol)
        except mk.DataError as e:
            if "No market data" in str(e):
                data_error(e)
    t = Trade(**body.model_dump(), symbol=symbol, exchange=q["exchange"] if q else None,
              currency=q["currency"] if q else mk.MARKETS[body.market]["currency"])
    t.ticker = t.ticker.upper().lstrip("$")
    r = await db.trades.insert_one(t.to_mongo())
    return (await enrich_trades([await db.trades.find_one({"_id": r.inserted_id})]))[0]


@api.patch("/trades/{tid}")
async def update_trade(tid: str, body: TradeUpdate):
    cur = await db.trades.find_one({"_id": oid(tid)})
    if not cur:
        raise HTTPException(404, "Trade not found")
    upd = body.model_dump(exclude_none=True)
    if "exit_time" in upd:
        upd["exit_time"] = iso_in_market(upd["exit_time"], cur.get("market", "ASX"))
    merged = {**cur, **upd}
    if merged.get("status") == "closed" and not (merged.get("exit_price") and merged.get("exit_time")):
        raise HTTPException(422, "Closing a trade needs the actual exit price and exit time.")
    await db.trades.update_one({"_id": cur["_id"]}, {"$set": upd})
    return (await enrich_trades([await db.trades.find_one({"_id": cur["_id"]})]))[0]


@api.delete("/trades/{tid}")
async def delete_trade(tid: str):
    r = await db.trades.delete_one({"_id": oid(tid)})
    if not r.deleted_count:
        raise HTTPException(404, "Trade not found")
    await db.alerts.delete_many({"ref_id": tid})
    return {"ok": True}


# ---------- Watchlist ----------
class WatchIn(BaseModel):
    ticker: str
    market: Market = "ASX"
    note: Optional[str] = None
    alert_above: Optional[float] = Field(default=None, gt=0)
    alert_below: Optional[float] = Field(default=None, gt=0)


class WatchItem(BaseDocument, WatchIn):
    symbol: str
    name: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class WatchUpdate(BaseModel):
    note: Optional[str] = None
    alert_above: Optional[float] = Field(default=None, gt=0)
    alert_below: Optional[float] = Field(default=None, gt=0)
    clear_above: bool = False
    clear_below: bool = False


def check_watch_levels(above, below, price):
    if above and price and above <= price:
        raise HTTPException(422, f"'Alert if rises to' must be above the current price ({price}).")
    if below and price and below >= price:
        raise HTTPException(422, f"'Alert if falls to' must be below the current price ({price}).")


async def next_event(symbol):
    evs = await cal.company_events(symbol) or []
    now = datetime.now(timezone.utc)
    upcoming = sorted((e for e in evs if dparser.parse(e["date"]) >= now - timedelta(days=1)), key=lambda e: e["date"])
    return upcoming[0] if upcoming else None


@api.get("/watchlist")
async def list_watch(market: Market = "ASX"):
    items = [WatchItem.from_mongo(d).out() for d in await db.watchlist.find({"market": market}).sort("created_at", 1).to_list(200)]
    qs = await quotes_for([i["symbol"] for i in items])
    evs = await asyncio.gather(*(next_event(i["symbol"]) for i in items))
    for i, ev in zip(items, evs):
        q = qs.get(i["symbol"])
        i.update(price=q["price"] if q else None, change_pct=q["change_pct"] if q else None, as_of=q["as_of"] if q else None,
                 currency=q["currency"] if q else mk.MARKETS[market]["currency"], next_event=ev)
    return items


@api.post("/watchlist")
async def add_watch(body: WatchIn):
    try:
        symbol = mk.normalize(body.ticker, body.market)
        q = await mk.quote(symbol)
    except mk.DataError as e:
        data_error(e)
    if q.get("instrument_type") not in (None, "EQUITY", "ETF"):
        raise HTTPException(422, f"{symbol} is not an equity.")
    if await db.watchlist.find_one({"symbol": symbol}):
        raise HTTPException(409, f"{body.ticker.upper()} is already on your watchlist.")
    check_watch_levels(body.alert_above, body.alert_below, q["price"])
    w = WatchItem(**body.model_dump(), symbol=symbol, name=q["name"])
    w.ticker = w.ticker.upper().lstrip("$").replace(".AX", "")
    r = await db.watchlist.insert_one(w.to_mongo())
    w.id = str(r.inserted_id)
    return w.out()


@api.patch("/watchlist/{wid}")
async def update_watch(wid: str, body: WatchUpdate):
    upd = body.model_dump(exclude_none=True, exclude={"clear_above", "clear_below"})
    if body.clear_above:
        upd["alert_above"] = None
    if body.clear_below:
        upd["alert_below"] = None
    cur = await db.watchlist.find_one({"_id": oid(wid)})
    if not cur:
        raise HTTPException(404, "Watchlist item not found")
    q = await mk.safe_quote(cur["symbol"])
    check_watch_levels(body.alert_above, body.alert_below, q["price"] if q else None)
    r = await db.watchlist.update_one({"_id": oid(wid)}, {"$set": upd})
    if not r.matched_count:
        raise HTTPException(404, "Watchlist item not found")
    return WatchItem.from_mongo(await db.watchlist.find_one({"_id": oid(wid)})).out()


@api.delete("/watchlist/{wid}")
async def delete_watch(wid: str):
    r = await db.watchlist.delete_one({"_id": oid(wid)})
    if not r.deleted_count:
        raise HTTPException(404, "Watchlist item not found")
    await db.alerts.delete_many({"ref_id": wid})
    return {"ok": True}


# ---------- Alerts ----------
class Alert(BaseDocument):
    key: str
    ref_type: str
    ref_id: str
    ticker: str
    market: str
    label: str
    level: float
    direction: str
    price: float
    currency: Optional[str] = None
    price_as_of: Optional[str] = None
    triggered_at: str = Field(default_factory=now_iso)
    seen: bool = False


async def check_alerts():
    rules = []
    for t in await db.trades.find({"status": "open", "kind": {"$in": ["actual", "simulated"]}}).to_list(500):
        long = t.get("direction", "long") == "long"
        kind = "Practice" if t["kind"] == "simulated" else "Actual"
        if t.get("stop"):
            rules.append((f"trade:{t['_id']}:stop:{t['stop']}", "trade", str(t["_id"]), t, f"{kind} trade hit stop-loss", t["stop"], "below" if long else "above"))
        if t.get("target"):
            rules.append((f"trade:{t['_id']}:target:{t['target']}", "trade", str(t["_id"]), t, f"{kind} trade hit target", t["target"], "above" if long else "below"))
    for w in await db.watchlist.find().to_list(500):
        if w.get("alert_above"):
            rules.append((f"watch:{w['_id']}:above:{w['alert_above']}", "watch", str(w["_id"]), w, "Watchlist: rose to your level", w["alert_above"], "above"))
        if w.get("alert_below"):
            rules.append((f"watch:{w['_id']}:below:{w['alert_below']}", "watch", str(w["_id"]), w, "Watchlist: fell to your level", w["alert_below"], "below"))
    if not rules:
        return 0
    existing = {d["key"] for d in await db.alerts.find({"key": {"$in": [r[0] for r in rules]}}, {"key": 1}).to_list(2000)}
    rules = [r for r in rules if r[0] not in existing]
    qs = await quotes_for([r[3]["symbol"] for r in rules])
    n = 0
    for key, rtype, rid, doc, label, level, direction in rules:
        q = qs.get(doc["symbol"])
        if not q:
            continue
        if (q["price"] >= level) if direction == "above" else (q["price"] <= level):
            a = Alert(key=key, ref_type=rtype, ref_id=rid, ticker=doc["ticker"], market=doc["market"], label=label, level=level,
                      direction=direction, price=q["price"], currency=q["currency"], price_as_of=q["as_of"])
            r = await db.alerts.update_one({"key": key}, {"$setOnInsert": a.to_mongo()}, upsert=True)
            n += 1 if r.upserted_id else 0
    return n


@api.get("/alerts")
async def list_alerts():
    docs = await db.alerts.find().sort("triggered_at", -1).to_list(50)
    return {"alerts": [Alert.from_mongo(d).out() for d in docs], "unseen": await db.alerts.count_documents({"seen": False}),
            "note": "Checked every 2 minutes against delayed prices. Confirm with your broker's live price."}


@api.post("/alerts/check")
async def run_alert_check():
    return {"new": await check_alerts()}


@api.post("/alerts/seen")
async def alerts_seen():
    await db.alerts.update_many({"seen": False}, {"$set": {"seen": True}})
    return {"ok": True}


# ---------- Live channels ----------
class ChannelIn(BaseModel):
    platform: Literal["telegram", "discord"]
    mode: Literal["public", "bot"] = "public"
    handle: str = Field(min_length=2, max_length=100)
    name: str = Field(min_length=1, max_length=80)
    market: Market


class Channel(BaseDocument, ChannelIn):
    source_id: Optional[str] = None
    active: bool = True
    last_message_id: int = 0
    tg_offset: int = 0
    last_checked: Optional[str] = None
    last_error: Optional[str] = None
    imported_count: int = 0
    created_at: str = Field(default_factory=now_iso)


async def fetch_channel(ch: Channel):
    if ch.platform == "telegram" and ch.mode == "public":
        return await chn.telegram_public(ch.handle), None
    if ch.platform == "telegram":
        return await chn.telegram_bot(ch.handle, ch.tg_offset)
    return await chn.discord_messages(ch.handle, str(ch.last_message_id) if ch.last_message_id else None), None


async def sync_channel(ch: Channel):
    upd = {"last_checked": now_iso()}
    try:
        msgs, offset = await fetch_channel(ch)
    except chn.ChannelError as e:
        await db.channels.update_one({"_id": oid(ch.id)}, {"$set": {**upd, "last_error": str(e)}})
        return {"imported": 0, "error": str(e)}
    if offset is not None:
        upd["tg_offset"] = offset
    new = sorted((m for m in msgs if m["id"] > ch.last_message_id), key=lambda m: m["id"])[-30:]
    n = 0
    for m in new:
        for c in feeds.parse_messages(m["text"], ch.platform)[:3]:
            try:
                mk.normalize(c["ticker"], ch.market)
            except mk.DataError:
                continue
            key = f"{ch.id}:{m['id']}:{c['ticker']}"
            if await db.setups.find_one({"ext_key": key}):
                continue
            s = Setup(source_id=ch.source_id, source_name=ch.name, ticker=c["ticker"].replace(".AX", ""), market=ch.market,
                      direction=c["direction"], reported_text=m["text"][:600], entry=c["entry"], stop=c["stop"], target=c["target"],
                      exit=c["exit"], source_url=m["link"], published_at=m["published_at"], origin=ch.platform, ext_key=key)
            await db.setups.insert_one(s.to_mongo())
            n += 1
    if new:
        upd["last_message_id"] = new[-1]["id"]
    await db.channels.update_one({"_id": oid(ch.id)}, {"$set": {**upd, "last_error": None}, "$inc": {"imported_count": n}})
    return {"imported": n, "messages_checked": len(new), "error": None}


@api.get("/channels")
async def list_channels():
    docs = await db.channels.find().sort("created_at", 1).to_list(100)
    return {"channels": [Channel.from_mongo(d).out() for d in docs], "tokens": chn.tokens_status()}


@api.post("/channels")
async def add_channel(body: ChannelIn):
    if body.platform == "discord":
        body.mode = "bot"
    body.handle = body.handle.strip().rstrip("/").split("/")[-1].lstrip("@")
    if body.platform == "telegram" and body.mode == "public":
        body.handle = body.handle.lower()
    if await db.channels.find_one({"platform": body.platform, "mode": body.mode, "handle": body.handle}):
        raise HTTPException(409, "That channel is already connected.")
    tokens = chn.tokens_status()
    if body.mode == "bot" and not tokens["telegram_bot" if body.platform == "telegram" else "discord_bot"]:
        raise HTTPException(422, f"{body.platform.title()} bot token isn't set up yet. Public Telegram channels work without one.")
    ch = Channel(**body.model_dump())
    try:
        await fetch_channel(ch)
    except chn.ChannelError as e:
        data_error(e)
    url = f"https://t.me/{body.handle}" if body.platform == "telegram" and body.mode == "public" else f"{body.platform}:{body.handle}"
    src = Source(slug=f"{body.platform}-{body.handle.lower()}", name=body.name, url=url,
                 region="AU" if body.market == "ASX" else "US", feed_type=body.platform.title())
    existing = await db.sources.find_one({"slug": src.slug})
    if existing:
        await db.sources.update_one({"_id": existing["_id"]}, {"$set": {"name": body.name, "region": src.region, "followed": True}})
    ch.source_id = str(existing["_id"]) if existing else str((await db.sources.insert_one(src.to_mongo())).inserted_id)
    r = await db.channels.insert_one(ch.to_mongo())
    ch.id = str(r.inserted_id)
    result = await sync_channel(ch)
    return {**Channel.from_mongo(await db.channels.find_one({"_id": r.inserted_id})).out(), "sync": result}


@api.post("/channels/{cid}/sync")
async def sync_one(cid: str):
    ch = Channel.from_mongo(await db.channels.find_one({"_id": oid(cid)}))
    if not ch:
        raise HTTPException(404, "Channel not found")
    return await sync_channel(ch)


@api.patch("/channels/{cid}")
async def toggle_channel(cid: str, active: bool):
    r = await db.channels.update_one({"_id": oid(cid)}, {"$set": {"active": active}})
    if not r.matched_count:
        raise HTTPException(404, "Channel not found")
    return {"ok": True}


@api.delete("/channels/{cid}")
async def delete_channel(cid: str):
    ch = await db.channels.find_one_and_delete({"_id": oid(cid)})
    if not ch:
        raise HTTPException(404, "Channel not found")
    if ch.get("source_id") and not await db.channels.find_one({"source_id": ch["source_id"]}):
        await db.sources.delete_one({"_id": oid(ch["source_id"]), "feed_type": {"$in": ["Telegram", "Discord"]}})
    return {"ok": True}


# ---------- Calendar ----------
@api.get("/calendar")
async def calendar(market: Market = "ASX"):
    syms = {d["symbol"] for d in await db.watchlist.find({"market": market}).to_list(200)}
    syms |= {d["symbol"] for d in await db.trades.find({"market": market, "status": "open"}).to_list(500)}
    econ, comp = await asyncio.gather(cal.economic(market), asyncio.gather(*(cal.company_events(s) for s in syms)))
    now = datetime.now(timezone.utc)
    company = sorted((e for evs in comp if evs for e in evs if now - timedelta(days=1) <= dparser.parse(e["date"]) <= now + timedelta(days=45)),
                     key=lambda e: e["date"])
    for e in company:
        e["ticker"] = e["symbol"].replace(".AX", "")
    holidays = mk.market_status(market)["upcoming"]
    return {"economic": econ or [], "economic_available": econ is not None, "company": company, "holidays": holidays,
            "company_coverage": len(syms), "fetched_at": now_iso(),
            "sources": "Economic: ForexFactory weekly calendar (this week only). Company dates: Yahoo Finance (may be estimates)."}


# ---------- Background ----------
async def learning_loop():
    while True:
        try:
            await learning.sync(db)
        except Exception:
            logger.exception("learning source sync error")
        await asyncio.sleep(600)


async def background_loop():
    while True:
        try:
            await check_alerts()
        except Exception:
            logger.exception("alert check error")
        for d in await db.channels.find({"active": True}).to_list(100):
            try:
                await sync_channel(Channel.from_mongo(d))
            except Exception:
                logger.exception("channel sync error %s", d.get("name"))
        await asyncio.sleep(120)


# ---------- Today ----------
@api.get("/today")
async def today(market: Market = "ASX"):
    overview, setups, trades, trend, watch = await asyncio.gather(
        market_overview(market), list_setups(market=market), list_trades(market=market), mk.trending(market), list_watch(market))
    followed_docs = await db.sources.find({"followed": True, "archived": {"$ne": True}}).to_list(100)
    followed = {str(d["_id"]) for d in followed_docs}
    watching = [s for s in setups if s["status"] == "Source verified" and (not s.get("source_id") or s["source_id"] in followed)][:3]
    positions = [t for t in trades if t["kind"] == "actual" and t["status"] == "open"]
    review = [t for t in trades if t["needs_review"]]
    reviewing = []
    seen = set()
    for w in watch:
        seen.add(w["ticker"])
        ev = w.get("next_event")
        reviewing.append({"ticker": w["ticker"], "why": "On your watchlist" + (f" · {w['note']}" if w.get("note") else ""),
                          "freshness": w["as_of"], "price": w["price"], "change_pct": w["change_pct"], "watch": True,
                          "uncertainty": f"Next: {ev['title']} {ev['date'][:10]}" if ev else "No upcoming company event found.",})
    for s in watching:
        if s["ticker"] not in seen:
            seen.add(s["ticker"])
            reviewing.append({"ticker": s["ticker"], "why": f"Mentioned in a {s['source_name']} setup", "freshness": s["published_at"],
                              "uncertainty": "A trader's setup is an idea, not a confirmed opportunity.", "price": s["latest_price"]})
    tq = await quotes_for([mk.normalize(t, market) for t in trend])
    for t in trend:
        sym = mk.normalize(t, market)
        tk = sym.replace(".AX", "")
        q = tq.get(sym)
        if tk in seen or not q or q.get("instrument_type") not in ("EQUITY", "ETF"):
            continue
        seen.add(tk)
        reviewing.append({"ticker": tk, "why": "Trending in Yahoo Finance searches (attention, not quality)",
                          "freshness": q["as_of"], "price": q["price"], "change_pct": q["change_pct"],
                          "uncertainty": "Search popularity says nothing about direction. Check news before acting."})
    has_au = any(d.get("region") in ("AU", "Global") for d in followed_docs)
    note = None if has_au or market != "ASX" else "Your followed sources mainly cover US stocks. Their commentary is not shown as applicable to ASX."
    return {"overview": overview, "watching": watching, "reviewing": reviewing[:max(5, len(watch) + 2)], "positions": positions,
            "needs_review": review, "us_sources_note": note}


api.include_router(strategies.router)
app.include_router(api)
app.add_middleware(CORSMiddleware, allow_credentials=True, allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
                   allow_origin_regex=os.environ.get("CORS_ORIGIN_REGEX"),
                   allow_methods=["*"], allow_headers=["*"])


@app.on_event("startup")
async def startup():
    await ensure_sources()
    await db.alerts.create_index("key", unique=True)
    await db.setups.create_index("ext_key", sparse=True)
    await db.learning_ideas.create_index([("market", 1), ("source_id", 1), ("published_at", -1)])
    app.state.bg = asyncio.create_task(background_loop())
    app.state.learning_bg = asyncio.create_task(learning_loop())


@app.on_event("shutdown")
async def shutdown_db_client():
    tasks = [getattr(app.state, name, None) for name in ("bg", "learning_bg")]
    for task in tasks:
        if task:
            task.cancel()
    await asyncio.gather(*(task for task in tasks if task), return_exceptions=True)
    client.close()
