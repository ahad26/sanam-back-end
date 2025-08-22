# SANAM Backend (FastAPI)

Tiny backend for **SANAM — Stock Analysis & News Aggregation Manager**.

## Endpoints
- `GET /health`
- `GET /tickers?q=query`
- `GET /news?symbol=AAPL&limit=100&from_date=YYYY-MM-DD&to_date=YYYY-MM-DD`
- `GET /proxy?url=`

## Local Run
```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt

export NEWSAPI_KEY=your_newsapi_key
export FINNHUB_KEY=your_finnhub_token
export ALLOWED_ORIGINS=http://localhost:5500,http://127.0.0.1:5500

uvicorn app.main:app --reload
```
Then set SANAM (front-end) **API Base URL** to `http://localhost:8000`.

## Deploy on Render
- Build: `pip install -r requirements.txt`
- Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Env vars: `NEWSAPI_KEY` (opt), `FINNHUB_KEY` (opt), `ALLOWED_ORIGINS`
