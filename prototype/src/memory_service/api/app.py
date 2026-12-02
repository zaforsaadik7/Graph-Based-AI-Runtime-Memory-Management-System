"""Minimal service shell; memory behavior is added in later modules."""

from fastapi import FastAPI

app = FastAPI(
    title="Graph-Based AI Runtime Memory Service",
    version="0.1.0",
    description="Research prototype API. Memory endpoints are added in later modules.",
)


@app.get("/health", tags=["operations"])
def health_check() -> dict[str, str]:
    """Report that the HTTP process is responsive without touching external services."""
    return {"status": "ok"}
