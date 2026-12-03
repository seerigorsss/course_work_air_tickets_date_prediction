"""Резервное копирование и восстановление БД (требуются pg_dump и pg_restore)."""
import pytest

from app.errors import ServiceUnavailableError
from app.services import backup_service


async def test_backup_restore_cycle(client, admin):
    # утилиты ищутся так же, как в приложении (PG_BIN_DIR, каталог версии сервера, PATH)
    major = await backup_service.server_major_version()
    try:
        backup_service._tool("pg_dump", major)
        backup_service._tool("pg_restore", major)
    except ServiceUnavailableError:
        pytest.skip("утилиты pg_dump/pg_restore не найдены")
    r = await client.post("/api/admin/backups", headers=admin)
    assert r.status_code == 201, r.text
    name = r.json()["name"]
    assert r.json()["size_bytes"] > 0 and not r.json()["automatic"]
    assert any(b["name"] == name for b in (await client.get("/api/admin/backups", headers=admin)).json())

    # изменение после копии…
    created = await client.post("/api/admin/aircompanies", headers=admin,
                                json={"iata_code": "QQ", "name": "После копии", "country": "Россия"})
    assert created.status_code == 201
    # …исчезает после восстановления
    r = await client.post(f"/api/admin/backups/{name}/restore", headers=admin)
    assert r.status_code == 200, r.text
    page = (await client.get("/api/admin/aircompanies", params={"q": "После копии"}, headers=admin)).json()
    assert page["total"] == 0
    # приложение продолжает работать после восстановления
    assert (await client.get("/api/cities")).status_code == 200

    download = await client.get(f"/api/admin/backups/{name}/download", headers=admin)
    assert download.status_code == 200 and len(download.content) > 0
    assert (await client.get("/api/admin/backups/..%2Fetc%2Fpasswd/download", headers=admin)).status_code in (404, 422)
    assert (await client.delete(f"/api/admin/backups/{name}", headers=admin)).status_code == 200
