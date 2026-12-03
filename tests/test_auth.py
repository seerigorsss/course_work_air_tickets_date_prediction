"""Регистрация, аутентификация и разграничение прав доступа."""
import uuid


async def test_register_and_me(client):
    email = f"new_{uuid.uuid4().hex[:8]}@example.com"
    r = await client.post("/api/auth/register", json={
        "email": email.upper(), "password": "secret1", "first_name": "Анна", "last_name": "Иванова-Петрова",
        "date_of_birth": "1999-01-31", "nationality": "ru",
    })
    assert r.status_code == 201
    token = r.json()["access_token"]
    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == email  # e-mail нормализуется к нижнему регистру
    assert me.json()["nationality"] == "RU"


async def test_duplicate_email_rejected(client):
    payload = {"email": f"dup_{uuid.uuid4().hex[:8]}@example.com", "password": "secret1", "first_name": "Иван",
               "last_name": "Иванов", "date_of_birth": "1990-01-01", "nationality": "RU"}
    assert (await client.post("/api/auth/register", json=payload)).status_code == 201
    r = await client.post("/api/auth/register", json=payload)
    assert r.status_code == 409
    assert "уже зарегистрирован" in r.json()["detail"]


async def test_register_validation(client):
    r = await client.post("/api/auth/register", json={
        "email": "not-an-email", "password": "123", "first_name": "Ив4н", "last_name": "",
        "date_of_birth": "2999-01-01", "nationality": "RUS",
    })
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "validation_error"
    assert any("дата рождения" in e for e in body["errors"])
    assert any("имя" in e for e in body["errors"])


async def test_login(client, buyer):
    r = await client.post("/api/auth/login", json={"email": "demo@example.com", "password": "demo123"})
    assert r.status_code == 200 and r.json()["role"] == "buyer"
    r = await client.post("/api/auth/login", json={"email": "demo@example.com", "password": "wrong"})
    assert r.status_code == 401


async def test_access_control(client, buyer, admin):
    assert (await client.get("/api/bookings")).status_code == 401
    assert (await client.get("/api/bookings", headers={"Authorization": "Bearer garbage"})).status_code == 401
    # покупатель не имеет доступа к администрированию, администратор — к бронированиям
    assert (await client.get("/api/admin/summary", headers=buyer)).status_code == 403
    assert (await client.get("/api/bookings", headers=admin)).status_code == 403
    assert (await client.get("/api/admin/summary", headers=admin)).status_code == 200
    r = await client.post("/api/auth/admin/login", json={"login": "admin", "password": "bad"})
    assert r.status_code == 401
