import pytest
from httpx import ASGITransport, AsyncClient

from memory_service.api.app import app


@pytest.mark.anyio
async def test_health_reports_process_status_without_external_services() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
