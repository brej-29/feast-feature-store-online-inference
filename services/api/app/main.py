"""HTTP API: score purchases, replay real card thefts, show the evidence."""

import hmac
import json
import logging
import os
import random
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

import joblib
import pandas as pd
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from pydantic import BaseModel, Field

from freshness.features import DAY
from pipelines.refresh import write
from services.activity import ActivityWriter
from services.scoring import Scorer, category_name
from services.store import open_store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("fraud.api")

ROOT = Path(__file__).resolve().parents[3]
MODEL_PATH = Path(os.getenv("MODEL_PATH", ROOT / "models" / "fraud.joblib"))
DEMO_PATH = ROOT / "demo" / "cards.json"
RESULTS_DIR = ROOT / "results"
# Demo replays write to the store. A fixed pool of slots bounds how much.
DEMO_SLOTS = 20

LATENCY = Histogram(
    "score_seconds", "Time to score one purchase.", ["stage"],
    buckets=[0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 1],
)
DECISIONS = Counter("decisions_total", "Purchases scored.", ["decision", "mode"])
FEED_LAG = Gauge("feed_lag_seconds", "How far behind the live feed was at the last score.")


class State:
    scorer: Scorer
    writer: Optional[ActivityWriter] = None
    slots = [threading.Lock() for _ in range(DEMO_SLOTS)]


state = State()


@asynccontextmanager
async def lifespan(_: FastAPI):  # type: ignore[no-untyped-def]
    # Models are trusted files committed to this repo; joblib can execute code,
    # so never point MODEL_PATH at something you did not build.
    bundle = joblib.load(MODEL_PATH)
    store = None
    try:
        store = open_store()
        state.writer = ActivityWriter(store)
    except Exception:  # noqa: BLE001
        logger.exception("store unavailable; scoring from the purchase alone")
    state.scorer = Scorer(store, bundle)
    yield


app = FastAPI(
    title="Fraud scoring with measured freshness",
    version="1.0.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)


def require_key(x_api_key: Optional[str] = Header(default=None)) -> None:
    expected = os.getenv("API_KEY")
    if expected and not hmac.compare_digest(x_api_key or "", expected):
        raise HTTPException(401, "Missing or wrong X-API-Key header")


class Purchase(BaseModel):
    card: str = Field(min_length=1, max_length=64)
    category: str = Field(max_length=64)
    amount: float = Field(ge=0, le=1e7, allow_inf_nan=False)
    timestamp: Optional[datetime] = Field(
        default=None, description="When the purchase happened. Defaults to now."
    )


def _seconds(moment: Optional[datetime]) -> int:
    moment = moment or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


@app.middleware("http")
async def log_requests(request: Request, call_next):  # type: ignore[no-untyped-def]
    began = time.perf_counter()
    response = await call_next(request)
    elapsed = (time.perf_counter() - began) * 1000
    logger.info(
        "%s %s %s %.1fms", request.method, request.url.path, response.status_code, elapsed
    )
    return response


@app.get("/health")
def health() -> Dict[str, Any]:
    return {"status": "ok", "store": state.writer is not None}


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/model")
def model() -> Dict[str, Any]:
    bundle = state.scorer.bundle
    return {
        "version": bundle["version"],
        "trained_at": bundle["trained_at"],
        "categories": bundle["categories"],
        "models": {
            name: {"decline_above": m["decline"], "review_above": m["review"], "test": m["test"]}
            for name, m in bundle["models"].items()
        },
    }


@lru_cache
def _results() -> Dict[str, Any]:
    return {p.stem: json.loads(p.read_text()) for p in sorted(RESULTS_DIR.glob("*.json"))}


@app.get("/api/results")
def results() -> Dict[str, Any]:
    """The audit results behind every number on the site."""
    return _results()


@app.post("/api/score", dependencies=[Depends(require_key)])
def score(purchase: Purchase) -> Dict[str, Any]:
    result = state.scorer.score(
        purchase.card, purchase.category, purchase.amount, _seconds(purchase.timestamp)
    )
    for stage, ms in result["timing_ms"].items():
        LATENCY.labels(stage).observe(ms / 1000)
    DECISIONS.labels(result["decision"], result["mode"]).inc()
    if result["freshness"]["feed_lag_seconds"] is not None:
        FEED_LAG.set(result["freshness"]["feed_lag_seconds"])
    return result


@lru_cache
def _demo_cards() -> List[Dict[str, Any]]:
    return json.loads(DEMO_PATH.read_text()) if DEMO_PATH.exists() else []


@app.get("/api/demo/cards")
def demo_cards() -> List[Dict[str, Any]]:
    return [
        {k: c[k] for k in ("id", "title", "summary", "kind")} | {"purchases": len(c["purchases"])}
        for c in _demo_cards()
    ]


@app.post("/api/demo/replay/{card_id}")
def demo_replay(card_id: str) -> Dict[str, Any]:
    """Run a real card's purchases through the store, scored live and nightly.

    Both columns read the same stored row. "nightly" ignores everything since
    midnight and uses the model trained for that.
    """
    case = next((c for c in _demo_cards() if c["id"] == card_id), None)
    if case is None:
        raise HTTPException(404, "No such demo card")
    if state.writer is None:
        raise HTTPException(503, "The feature store is not available")

    slot = random.randrange(DEMO_SLOTS)
    with state.slots[slot]:
        try:
            return {"card": card_id, "kind": case["kind"], "steps": _replay(case, slot)}
        except Exception as exc:  # noqa: BLE001
            logger.exception("replay_failed")
            raise HTTPException(503, "The feature store did not respond") from exc


def _replay(case: Dict[str, Any], slot: int) -> List[Dict[str, Any]]:
    assert state.writer is not None and state.scorer._store is not None
    key, beat = f"demo-{slot}", f"demo-{slot}-feed"
    state.writer.replace(key, (case["prior_ts"], case["prior_amounts"]))
    steps, midnight = [], None
    for buy in case["purchases"]:
        ts = buy["ts"]
        if ts // DAY * DAY != midnight:
            midnight = ts // DAY * DAY
            write(state.scorer._store, _demo_profile(case, midnight, key, beat))
        state.writer.heartbeat(ts, beat)
        stored = state.scorer.fetch(key, buy["category"], beat)
        if stored.error:
            raise RuntimeError(stored.error)
        views = {
            mode: state.scorer.score(
                key, buy["category"], buy["amount"], ts, stored=stored, mode=mode
            )
            for mode in ("nightly", "live")
        }
        keep = ("decision", "fraud_probability", "reasons", "features")
        steps.append(
            {**buy, "category_name": category_name(buy["category"]), **{mode: {k: v[k] for k in keep} for mode, v in views.items()}}
        )
        state.writer.apply([{"card": key, "ts": ts, "amount": buy["amount"]}])
    return steps


def _demo_profile(
    case: Dict[str, Any], midnight: int, key: str, beat: str
) -> Dict[str, pd.DataFrame]:
    snap = case["profiles"][str(midnight)]
    stamp = pd.Timestamp(midnight, unit="s", tz="UTC")
    empty = {"count_30d": 0, "mean_30d": None, "std_30d": None}
    categories = {b["category"] for b in case["purchases"]}
    return {
        "card_profile": pd.DataFrame(
            [
                {"card": key, **(snap["card"] or empty), "as_of": midnight},
                {"card": beat, "count_30d": 0, "mean_30d": 0.0, "std_30d": 0.0, "as_of": midnight},
            ]
        ).assign(event_timestamp=stamp),
        "card_category_profile": pd.DataFrame(
            [
                {"card": key, "category": c, "count_30d": 0, "mean_30d": None, "as_of": midnight}
                | snap["categories"].get(c, {})
                for c in sorted(categories)
            ]
        ).assign(event_timestamp=stamp),
    }


if (ROOT / "frontend").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "frontend", html=True), name="frontend")
