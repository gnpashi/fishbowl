"""Agent Gateway: the only endpoint an agent container can reach.

It will proxy LLM calls (with budget enforcement), broker messages between
agents and accept reports. Provider API keys live here, never in agents.
"""

from fastapi import FastAPI

from lab import __version__

app = FastAPI(title="Fishbowl Agent Gateway", version=__version__)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "gateway", "version": __version__}
