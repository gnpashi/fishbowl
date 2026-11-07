"""Admin API: the control surface for experiments.

Listens only on 127.0.0.1 of the lab VM and is never attached to the network
that agent containers live on. The web UI is a client of this API.
"""

from fastapi import FastAPI

from lab import __version__

app = FastAPI(title="Fishbowl Admin API", version=__version__)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "admin", "version": __version__}
