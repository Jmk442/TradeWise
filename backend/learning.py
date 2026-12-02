"""Text-source imports and explanations for the practice journal."""

import asyncio
import hashlib
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from dateutil import parser as dparser

import feeds
import market as mk

SOURCES = {s["slug"]: s for s in feeds.DEFAULT_SOURCES if s["feed_type"] == "RSS"}
RECOMMENDATION = re.compile(r"^(BUY|HOLD|SELL)\s*[–—-]\s*(.+)\(([A-Z0-9]{2,6})\s*\)\s*$")
_sync_lock = asyncio.Lock()


def timestamp(value):
    try:
        parsed = dparser.parse(value)
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def bull_ideas(html, item):
    soup = BeautifulSoup(html, "html.parser")
    content = soup.select_one(".entry-content") or soup.find("article")
    if content is None:
        return []
    author = None
    result = []
    for heading in content.find_all(["h2", "h3", "h4"]):
        label = heading.get_text(" ", strip=True)
        if heading.name == "h2":
            author = label if "," in label else None
        match = RECOMMENDATION.fullmatch(label)
        if not match:
            continue
        stance, company, ticker = match.groups()
        paragraphs = []
        for sibling in heading.next_siblings:
            if getattr(sibling, "name", None) in ("h2", "h3", "h4"):
                break
            if getattr(sibling, "name", None) == "p":
                text = sibling.get_text(" ", strip=True)
                if text:
                    paragraphs.append(text)
        excerpt = " ".join(paragraphs)[:450]
        result.append({"ticker": ticker, "market": "ASX", "company": company.strip(),
                       "stance": stance.lower(), "analyst": author, "excerpt": excerpt,
                       "source_url": item["link"], "published_at": item["published"],
                       "headline": item["title"], "source_kind": "Broker opinion"})
    return result


def stocktitan_idea(item):
    url = urlparse(item.get("link") or "")
    match = re.fullmatch(r"/news/([A-Z][A-Z0-9.-]{0,9})/[^/]+\.html", url.path)
    if url.scheme != "https" or url.hostname != "www.stocktitan.net" or not match:
        return None
    return {"ticker": match[1], "market": "US", "company": None, "stance": "watch",
            "analyst": None, "excerpt": item.get("summary", "")[:450],
            "source_url": item["link"], "published_at": item["published"],
            "headline": item["title"], "source_kind": "Company announcement"}


def idea_key(source_id, idea):
    identity = [str(source_id), idea["source_url"], idea["ticker"], idea["stance"], idea.get("analyst") or ""]
    return hashlib.sha256("\n".join(identity).encode()).hexdigest()


async def sync(db, force=False):
    """Persist each source idea once, preserving its first observed price."""
    if _sync_lock.locked():
        return {"imported": 0, "running": True}
    async with _sync_lock:
        imported = 0
        for source in await db.sources.find({"followed": True}).to_list(100):
            config = SOURCES.get(source["slug"])
            # Import only verified publisher routes. Custom feeds retain the existing feed UI.
            if not config or source.get("feed_url") != config["feed_url"]:
                continue
            previous = timestamp((source.get("learning_sync") or {}).get("attempted_at"))
            now = datetime.now(timezone.utc)
            if not force and previous and now - previous < timedelta(minutes=10):
                continue
            status = {"attempted_at": now.isoformat(), "error": None, "imported": 0,
                      "succeeded_at": (source.get("learning_sync") or {}).get("succeeded_at")}
            try:
                items, error = await feeds.fetch_feed(config["feed_url"])
                if error:
                    raise ValueError(error)
                candidates = []
                for item in items[:20]:
                    published = timestamp(item.get("published"))
                    if not published or not now - timedelta(days=14) <= published <= now + timedelta(minutes=5):
                        continue
                    if source["slug"] == "the-bull-share-tips":
                        # Weekly articles have the tickers and analyst headings omitted by RSS excerpts.
                        if len(candidates) >= 54:
                            break
                        link = urlparse(item.get("link") or "")
                        if link.scheme != "https" or link.hostname != "thebull.com.au" or not link.path.startswith("/18-share-tips/"):
                            continue
                        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                            response = await client.get(item["link"], headers={"User-Agent": "TradeWise/1.0 RSS reader"})
                        response.raise_for_status()
                        if len(response.content) > 2_000_000:
                            raise ValueError("Publisher article exceeded the import size limit.")
                        parsed = bull_ideas(response.text, item)
                        if not parsed:
                            raise ValueError("Publisher format changed; stock recommendations could not be read.")
                        candidates.extend(parsed)
                    else:
                        candidate = stocktitan_idea(item)
                        if candidate:
                            candidates.append(candidate)
                for idea in candidates:
                    key = idea_key(source["_id"], idea)
                    if await db.learning_ideas.find_one({"_id": key}):
                        continue
                    symbol = mk.normalize(idea["ticker"], idea["market"])
                    quote = await mk.safe_quote(symbol)
                    if quote and (quote.get("currency") != mk.MARKETS[idea["market"]]["currency"] or quote["price"] <= 0):
                        quote = None
                    snapshot = {"price": quote["price"], "as_of": quote["as_of"], "observed_at": datetime.now(timezone.utc).isoformat()} if quote else None
                    doc = {**idea, "_id": key, "source_id": str(source["_id"]), "source_name": source["name"],
                           "symbol": symbol, "first_seen_at": datetime.now(timezone.utc).isoformat(),
                           "baseline": snapshot}
                    # MongoDB's unique _id makes simultaneous workers and retries idempotent.
                    result = await db.learning_ideas.update_one({"_id": key}, {"$setOnInsert": doc}, upsert=True)
                    status["imported"] += int(result.upserted_id is not None)
                status["succeeded_at"] = datetime.now(timezone.utc).isoformat()
            except (httpx.HTTPError, ValueError, mk.DataError):
                status["error"] = "This source could not be imported. Existing ideas are retained; try again later."
            imported += status["imported"]
            await db.sources.update_one({"_id": source["_id"]}, {"$set": {"learning_sync": status}})
        return {"imported": imported, "running": False}


def feedback(idea, quote):
    """Compare observations without inventing fills, past decisions or trade profits."""
    baseline = idea.get("baseline")
    if not baseline or not quote:
        return {"change_pct": None, "message": "A price observation is missing. Compare the original article with the company's announcements while prices are unavailable."}
    first_time, last_time = timestamp(baseline.get("as_of")), timestamp(quote.get("as_of"))
    if not first_time or not last_time or last_time <= first_time:
        return {"change_pct": None, "message": "Waiting for a newer market price. The next session will give you another observation to compare."}
    change = round((quote["price"] / baseline["price"] - 1) * 100, 2)
    movement = "risen" if change > 0 else "fallen" if change < 0 else "stayed at the same level"
    return {"change_pct": change,
            "message": f"The quoted price has {movement} since this app first observed the idea. Look for new announcements and changes in market conditions, then compare them with your original reasoning. A price move alone cannot establish its cause."}


def market_review(idea, quote, candles):
    """Explain deterministic market checks and identify missing evidence."""
    observations = []
    missing = []
    if not idea.get("source_url") or timestamp(idea.get("published_at")) is None:
        missing.append("A dated original source is needed to check the idea.")
    if quote is None:
        missing.append("Current market data is unavailable for this stock.")
    else:
        quoted_at = timestamp(quote.get("as_of"))
        now = datetime.now(timezone.utc)
        if not quoted_at or quoted_at > now + timedelta(minutes=5) or now - quoted_at > timedelta(days=7):
            missing.append("The quote's timestamp needs checking before using it for a practice decision.")
        observations.append({"observation": f"The latest delayed quote is {quote['price']} {quote.get('currency', '')}.",
                             "meaning": "This is an observed quote. Use its timestamp to judge how current it is."})
    if len(candles) < 20:
        missing.append("At least 20 daily price bars are needed to compare this stock's recent range and average.")
    else:
        levels = mk.indicators(candles)
        observations.append({"observation": f"The last 20 daily bars ranged from {levels['low_20d']} to {levels['high_20d']}.",
                             "meaning": "Check how close the price is to this recent range. A previous high or low can be crossed."})
        if quote:
            position = "above" if quote["price"] > levels["sma_20"] else "below" if quote["price"] < levels["sma_20"] else "at"
            observations.append({"observation": f"The quote is {position} the 20-bar average of {levels['sma_20']}.",
                                 "meaning": "This describes recent price behaviour. Check the company's news before interpreting the move."})
        if levels.get("atr_14") is not None:
            observations.append({"observation": f"The recent average daily trading range is {levels['atr_14']}.",
                                 "meaning": "Larger normal moves can make a tight practice stop easy to reach. Compare the possible loss with your practice position size."})
    return {"status": "ready" if not missing else "needs_data", "checked_at": datetime.now(timezone.utc).isoformat(),
            "observations": observations, "missing": missing,
            "conclusion": "Market checks are available. Read the source's reasoning, compare these observations, and write what evidence would change your view." if not missing else "Complete the missing checks before making a practice decision."}


def lesson(idea):
    opinion = idea["source_kind"] == "Broker opinion"
    return {
        "why": "An analyst published a view on this ASX stock." if opinion else "The company published an announcement mentioning this US stock.",
        "look_for": ["Read the original source and check its date and who wrote it.",
                     "Identify what changed: earnings, cash flow, debt, a contract or guidance.",
                     "Check price, trading volume and the bid/ask spread before deciding whether the idea still makes sense.",
                     "Write what would prove your view wrong and how much a practice loss would be."],
        "source_context": "Buy, Hold and Sell describe the analyst's published opinion. Check the research horizon before applying it to a short-term trade." if opinion else "This is the company's own statement. Compare its claims with filings and later results.",
        "next_step": "Write your own explanation, risk and review date, then choose whether to make a practice trade.",
    }
