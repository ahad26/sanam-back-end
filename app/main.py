import os
import re
import asyncio
from typing import List, Optional
from datetime import datetime, timedelta, timezone

import httpx
import feedparser
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# ------------------ Config ------------------
NEWSAPI_KEY = os.getenv("NEWSAPI_KEY", "").strip()
FINNHUB_KEY = os.getenv("FINNHUB_KEY", "").strip()
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
YAHOO_REGION = os.getenv("YAHOO_REGION", "US")
YAHOO_LANG = os.getenv("YAHOO_LANG", "en-US")

app = FastAPI(title="SANAM Backend", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS if ALLOWED_ORIGINS else ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ------------------ Models ------------------
class NewsItem(BaseModel):
    title: str
    url: str
    published_at: Optional[str] = None  # ISO8601
    source: Optional[str] = None
    summary: Optional[str] = ""
    sentiment: Optional[float] = None  # -1..1

class Ticker(BaseModel):
    symbol: str
    name: str

# ------------------ Helpers ------------------
def iso(dt: Optional[datetime]) -> Optional[str]:
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()

def parse_date(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
            return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None

POS_WORDS = set("""
beat beats beating bullish upgrade upgrades upgraded record records surge surges surging jump jumps jumped rise rises rising
profit profits profitable growth grow grows growing win wins winning strong strengthen strengthens strengthened
""".split())
NEG_WORDS = set("""
miss misses missed bearish downgrade downgrades downgraded cut cuts cutting fall falls fell drop drops dropped decline declines declining
loss losses lawsuit probe investigation recall recalls weaken weakens weakened
""".split())

def tiny_sentiment(text: str) -> float:
    if not text:
        return 0.0
    tokens = re.findall(r"[a-zA-Z']+", text.lower())
    if not tokens:
        return 0.0
    score = sum(1 for t in tokens if t in POS_WORDS) - sum(1 for t in tokens if t in NEG_WORDS)
    return max(-1.0, min(1.0, score / max(3, len(tokens)//10 or 1)))

def dedupe(items: List[NewsItem]) -> List[NewsItem]:
    seen: set[str] = set()
    out: List[NewsItem] = []
    for it in items:
        key = (it.url or "").split("?")[0].rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out

# ------------------ Providers ------------------
async def news_from_newsapi(symbol: str, name: Optional[str], dt_from: Optional[datetime], dt_to: Optional[datetime], client: httpx.AsyncClient) -> List[NewsItem]:
    if not NEWSAPI_KEY:
        return []
    url = "https://newsapi.org/v2/everything"
    q = symbol if not name else f'{symbol} OR "{name}"'
    params = {
        "q": q,
        "language": "en",
        "sortBy": "publishedAt",
        "pageSize": 100,
        "apiKey": NEWSAPI_KEY,
    }
    if dt_from:
        params["from"] = iso(dt_from)
    if dt_to:
        params["to"] = iso(dt_to)
    try:
        r = await client.get(url, params=params)
        r.raise_for_status()
        data = r.json()
        items: List[NewsItem] = []
        for a in data.get("articles", []):
            title = a.get("title") or ""
            summary = a.get("description") or ""
            items.append(NewsItem(
                title=title,
                url=a.get("url") or "",
                published_at=a.get("publishedAt"),
                source=(a.get("source") or {}).get("name"),
                summary=summary,
                sentiment=tiny_sentiment(f"{title}. {summary}".strip(". ")),
            ))
        return items
    except httpx.HTTPError:
        return []

async def news_from_finnhub(symbol: str, dt_from: Optional[datetime], dt_to: Optional[datetime], client: httpx.AsyncClient) -> List[NewsItem]:
    if not FINNHUB_KEY:
        return []
    url = "https://finnhub.io/api/v1/company-news"
    f = (dt_from or (datetime.now(timezone.utc) - timedelta(days=7))).date().isoformat()
    t = (dt_to or datetime.now(timezone.utc)).date().isoformat()
    params = {"symbol": symbol, "from": f, "to": t, "token": FINNHUB_KEY}
    try:
        r = await client.get(url, params=params)
        r.raise_for_status()
        data = r.json()
        out: List[NewsItem] = []
        for a in data or []:
            title = a.get("headline") or ""
            summary = a.get("summary") or ""
            ts = a.get("datetime")
            published = iso(datetime.fromtimestamp(ts, tz=timezone.utc)) if ts else None
            out.append(NewsItem(
                title=title,
                url=a.get("url") or "",
                published_at=published,
                source=a.get("source"),
                summary=summary,
                sentiment=tiny_sentiment(f"{title}. {summary}".strip(". ")),
            ))
        return out
    except httpx.HTTPError:
        return []

async def news_from_yahoo(symbol: str, client: httpx.AsyncClient) -> List[NewsItem]:
    rss = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={symbol}&region=US&lang=en-US"
    try:
        r = await client.get(rss)
        r.raise_for_status()
        feed = feedparser.parse(r.content)
        out: List[NewsItem] = []
        for e in feed.entries:
            title = getattr(e, "title", "") or ""
            link = getattr(e, "link", "") or ""
            summary = getattr(e, "summary", "") or ""
            published = None
            if getattr(e, "published_parsed", None):
                published = iso(datetime(*e.published_parsed[:6], tzinfo=timezone.utc))
            out.append(NewsItem(
                title=title,
                url=link,
                published_at=published,
                source="Yahoo Finance",
                summary=summary,
                sentiment=tiny_sentiment(f"{title}. {summary}".strip(". ")),
            ))
        return out
    except httpx.HTTPError:
        return []

async def get_company_name(symbol: str, client: httpx.AsyncClient) -> Optional[str]:
    if not FINNHUB_KEY:
        return None
    url = "https://finnhub.io/api/v1/stock/profile2"
    params = {"symbol": symbol, "token": FINNHUB_KEY}
    try:
        r = await client.get(url, params=params)
        if r.status_code == 200:
            data = r.json()
            return data.get("name") or data.get("ticker")
    except httpx.RequestError:
        pass
    return None

# ------------------ Endpoints ------------------
@app.get("/health")
async def health():
    return {"ok": True, "providers": {"newsapi": bool(NEWSAPI_KEY), "finnhub": bool(FINNHUB_KEY)}, "time": iso(datetime.now(timezone.utc))}

@app.get("/tickers")
async def tickers(q: str = Query(..., min_length=1, max_length=50)):
    if FINNHUB_KEY:
        async with httpx.AsyncClient(timeout=8) as client:
            try:
                r = await client.get("https://finnhub.io/api/v1/search", params={"q": q, "token": FINNHUB_KEY})
                r.raise_for_status()
                data = r.json()
                results = []
                for x in (data.get("result") or []):
                    sym = x.get("symbol")
                    desc = x.get("description") or sym or ""
                    if sym:
                        results.append({"symbol": sym, "name": desc})
                seen = set()
                uniq = []
                for t in results:
                    if t["symbol"] not in seen:
                        seen.add(t["symbol"])
                        uniq.append(t)
                return uniq[:25]
            except httpx.HTTPError:
                pass
    commons = [
        ("AAPL","Apple Inc."), ("NVDA","NVIDIA Corp."), ("MSFT","Microsoft Corp."), ("AMZN","Amazon.com, Inc."),
        ("GOOGL","Alphabet Inc. (Class A)"), ("META","Meta Platforms, Inc."), ("TSLA","Tesla, Inc."),
        ("AMD","Advanced Micro Devices, Inc."), ("INTC","Intel Corporation")
    ]
    ql = q.lower()
    out = [{"symbol": s, "name": n} for s,n in commons if s.lower().startswith(ql) or n.lower().startswith(ql)]
    if not out:
        out = [{"symbol": q.upper(), "name": q.upper()}]
    return out

@app.get("/news")
async def news(symbol: str, limit: int = 100, from_date: Optional[str] = None, to_date: Optional[str] = None):
    symbol = symbol.upper().strip()
    if not symbol:
        raise HTTPException(400, "symbol is required")
    dt_from = parse_date(from_date) if from_date else None
    dt_to = parse_date(to_date) if to_date else None
    async with httpx.AsyncClient(timeout=12, follow_redirects=True) as client:
        company_name = await get_company_name(symbol, client)
        results = await asyncio.gather(
            news_from_yahoo(symbol, client),
            news_from_finnhub(symbol, dt_from, dt_to, client),
            news_from_newsapi(symbol, company_name, dt_from, dt_to, client),
            return_exceptions=True,
        )
    combined: List[NewsItem] = []
    for res in results:
        if isinstance(res, Exception):
            continue
        combined.extend(res)
    # Filter by time range if provided
    if dt_from or dt_to:
        filtered: List[NewsItem] = []
        for it in combined:
            if not it.published_at:
                continue
            d = parse_date(it.published_at)
            if not d:
                continue
            if dt_from and d < dt_from: 
                continue
            if dt_to and d > dt_to:
                continue
            filtered.append(it)
        combined = filtered
    # Dedupe & sort
    combined = dedupe(combined)
    def _key(it: NewsItem):
        d = parse_date(it.published_at)
        return d or datetime.fromtimestamp(0, tz=timezone.utc)
    combined.sort(key=_key, reverse=True)
    return combined[: max(1, min(1000, limit)) ]

@app.get("/proxy")
async def proxy(url: str):
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=True) as client:
            r = await client.get(url)
        if r.status_code != 200:
            raise HTTPException(r.status_code, "Upstream fetch failed")
        media = r.headers.get("content-type", "application/octet-stream")
        return Response(content=r.content, media_type=media)
    except httpx.RequestError as e:
        raise HTTPException(502, f"Proxy error: {e}")
