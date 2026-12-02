"""Local, read-only market comparison preview. It never connects to a database or broker."""
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse

import market as mk
from strategies import router

app = FastAPI(title="TradeWise comparison preview")
app.include_router(router, prefix="/api")
BUILD = Path(__file__).resolve().parents[1] / "frontend" / "build"


@app.get("/api/sessions")
async def sessions():
    return [{**mk.session_info(m), "state": mk.market_status(m)["state"], "reason": mk.market_status(m)["reason"]} for m in ("ASX", "US")]


@app.get("/")
async def home():
    return RedirectResponse("/analyse?mode=compare&ticker=BHP")


@app.get("/{path:path}")
async def website(path: str):
    if path.startswith("api/"):
        raise HTTPException(503, "The saved journal is not connected in this market-comparison preview.")
    target = (BUILD / path).resolve()
    if BUILD.resolve() not in target.parents:
        raise HTTPException(404, "Not found")
    return FileResponse(target if target.is_file() else BUILD / "index.html")
