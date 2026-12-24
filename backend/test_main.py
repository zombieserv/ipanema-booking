import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from time import monotonic

import httpx
import pytest
from fastapi.testclient import TestClient

import main

WEEK = [{"weekday": d, "start": "09:00", "end": "18:00"} for d in range(7)]


@pytest.fixture
def hooks(tmp_path, monkeypatch):
    sent = []

    def post(url, content, **_):
        sent.append(content)
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(main, "DB", str(tmp_path / "test.db"))
    monkeypatch.setattr(main.httpx, "post", post)
    monkeypatch.setattr(main.time, "sleep", lambda _: None)
    with TestClient(main.app):  # создаёт схему
        yield sent


def login(phone, **extra):
    c = TestClient(main.app)
    body = {"phone": phone, "code": "0000", "first_name": "Имя", "last_name": "Фамилия"} | extra
    r = c.post("/api/auth", json=body)
    assert r.status_code == 200, r.text
    return c


def make_admin(capacity, phone="+77010000000", days=WEEK):
    c = login(phone, as_admin=True)
    r = c.put("/api/schedule", json={"days": days, "capacity": capacity, "tz": "Asia/Almaty"})
    assert r.status_code == 200, r.text
    return c, r.json()["slug"]


def slots(slug):
    return TestClient(main.app).get(f"/api/calendar/{slug}").json()["slots"]


def book(c, slug, start):
    return c.post(f"/api/calendar/{slug}/bookings", json={"start": start})


def test_parallel_bookings_never_exceed_capacity(hooks):
    _, slug = make_admin(3)
    start = slots(slug)[-1]["start"]
    clients = [login(f"+7702000000{i}") for i in range(10)]
    with ThreadPoolExecutor(10) as pool:
        codes = list(pool.map(lambda c: book(c, slug, start).status_code, clients))
    assert sorted(codes) == [201] * 3 + [409] * 7
    assert len(hooks) == 3


def test_cancel_frees_place_and_is_owner_only(hooks):
    _, slug = make_admin(1)
    start = slots(slug)[-1]["start"]
    a, b = login("+77020000001"), login("+77020000002")
    booking = book(a, slug, start).json()["id"]
    assert slots(slug)[-1]["free"] == 0
    assert b.delete(f"/api/my/bookings/{booking}").status_code == 404
    assert a.delete(f"/api/my/bookings/{booking}").status_code == 204
    assert book(b, slug, start).status_code == 201


def test_same_client_cannot_take_two_places(hooks):
    _, slug = make_admin(5)
    start = slots(slug)[-1]["start"]
    c = login("8 (702) 000-00-01")
    assert book(c, slug, start).status_code == 201
    assert book(login("+77020000001"), slug, start).status_code == 409


def test_client_sees_bookings_of_all_admins(hooks):
    c = login("+77020000001")
    for phone in ("+77010000001", "+77010000002"):
        _, slug = make_admin(1, phone)
        assert book(c, slug, slots(slug)[-1]["start"]).status_code == 201
    assert len(c.get("/api/my/bookings").json()) == 2


def test_shifted_schedule_does_not_double_book(hooks):
    admin, slug = make_admin(1)
    start = slots(slug)[-1]["start"]  # 17:00
    assert book(login("+77020000001"), slug, start).status_code == 201
    shifted = [d | {"start": "09:30", "end": "18:30"} for d in WEEK]
    admin.put("/api/schedule", json={"days": shifted, "capacity": 1, "tz": "Asia/Almaty"})
    assert [s["free"] for s in slots(slug)[-2:]] == [0, 0]  # 16:30 и 17:30


def test_webhook_failure_keeps_booking(hooks, monkeypatch):
    def down(*_, **__):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(main.httpx, "post", down)
    admin, slug = make_admin(1)
    assert book(login("+77020000001"), slug, slots(slug)[-1]["start"]).status_code == 201
    item = admin.get("/api/admin/bookings").json()[0]
    assert item["webhook"] == "failed"
    assert item["payload"]["client"]["phone"] == "+77020000001"


def test_rejects_bad_input(hooks):
    c = TestClient(main.app)
    assert c.post("/api/auth", json={"phone": "+77020000001", "code": "1111"}).status_code == 400
    assert c.post("/api/auth", json={"phone": "123", "code": "0000"}).status_code == 422
    _, slug = make_admin(1)
    client = login("+77020000001")
    assert book(client, slug, "2020-01-01T09:00").status_code == 409
    assert client.get("/api/admin/bookings").status_code == 403
    assert c.get("/api/my/bookings").status_code == 401


def test_undelivered_webhook_is_resent_on_restart(hooks, monkeypatch):
    working_post = main.httpx.post

    def down(*_, **__):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(main.httpx, "post", down)
    admin, slug = make_admin(1)
    book(login("+77020000001"), slug, slots(slug)[-1]["start"])

    def status():
        return admin.get("/api/admin/bookings").json()[0]["webhook"]

    assert status() == "failed"
    monkeypatch.setattr(main.httpx, "post", working_post)
    with TestClient(main.app):  # перезапуск сервера, отправка идёт в фоновом потоке
        deadline = monotonic() + 5
        while status() != "sent" and monotonic() < deadline:
            pass
    assert status() == "sent"
    assert len(hooks) == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"days": []},
        {"days": [{"weekday": 0, "start": "09:00", "end": "09:59"}]},
        {"days": [{"weekday": 0, "start": "18:00", "end": "09:00"}]},
        {"days": [WEEK[0], WEEK[0]]},
        {"days": [WEEK[0] | {"weekday": 7}]},
        {"days": [WEEK[0] | {"end": "24:00"}]},
        {"capacity": 0},
        {"tz": "Mars/Base"},
    ],
)
def test_rejects_invalid_schedule(hooks, patch):
    c = login("+77010000000", as_admin=True)
    body = {"days": WEEK, "capacity": 1, "tz": "Asia/Almaty"} | patch
    assert c.put("/api/schedule", json=body).status_code == 422
    assert c.get("/api/me").json()["slug"] is None


def test_link_survives_schedule_change(hooks):
    c, slug = make_admin(1)
    r = c.put("/api/schedule", json={"days": WEEK[:1], "capacity": 5, "tz": "Asia/Almaty"})
    assert r.json()["slug"] == slug


def test_logout_revokes_session(hooks):
    c = login("+77020000001")
    token = c.cookies["session"]
    assert c.post("/api/logout").status_code == 200
    stolen = TestClient(main.app, cookies={"session": token})  # старый токен больше не действует
    assert stolen.get("/api/my/bookings").status_code == 401


def freeze(monkeypatch, moment):
    fixed = datetime.fromisoformat(moment)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz)

    monkeypatch.setattr(main, "datetime", Frozen)


def test_timezone_is_fixed_after_first_save(hooks):
    admin, slug = make_admin(1)  # Asia/Almaty
    admin.put("/api/schedule", json={"days": WEEK, "capacity": 2, "tz": "Europe/Moscow"})
    calendar = admin.get(f"/api/calendar/{slug}").json()
    assert (calendar["tz"], calendar["capacity"]) == ("Asia/Almaty", 2)


def test_dst_gap_is_not_sold_twice(hooks, monkeypatch):
    freeze(monkeypatch, "2027-03-27T12:00+01:00")  # ночью 28 марта часы: 02:00 -> 03:00
    admin = login("+77010000000", as_admin=True)

    def save(start):
        days = [{"weekday": 6, "start": start, "end": "05:00"}]
        body = {"days": days, "capacity": 1, "tz": "Europe/Berlin"}
        return admin.put("/api/schedule", json=body).json()["slug"]

    def night(slug):
        return {s["start"][11:]: s["free"] for s in slots(slug) if s["start"] < "2027-03-29"}

    slug = save("00:30")
    assert night(slug) == {"00:30": 1, "01:30": 1, "03:30": 1}
    client = login("+77020000001")
    assert book(client, slug, "2027-03-28T01:30").status_code == 201  # идёт до 03:30
    save("00:00")
    assert night(slug) == {"00:00": 1, "01:00": 0, "03:00": 0, "04:00": 1}
    assert book(client, slug, "2027-03-28T03:00").json()["detail"] == "Вы уже записаны на это время"


def test_shifted_group_counts_simultaneous_clients(hooks):
    admin, slug = make_admin(2)
    day = slots(slug)[-1]["start"][:10]
    for i, hour in enumerate(("09:00", "10:00", "13:00", "13:00")):
        assert book(login(f"+7702000000{i}"), slug, f"{day}T{hour}").status_code == 201
    shifted = [d | {"start": "09:30"} for d in WEEK]
    admin.put("/api/schedule", json={"days": shifted, "capacity": 2, "tz": "Asia/Almaty"})
    free = {s["start"][11:]: s["free"] for s in slots(slug) if s["start"][:10] == day}
    assert free["09:30"] == 1  # два клиента подряд, одновременно только один
    assert (free["12:30"], free["13:30"], free["14:30"]) == (0, 0, 2)


def test_session_expires_on_server(hooks, monkeypatch):
    token = login("+77020000001").cookies["session"]
    c = TestClient(main.app, cookies={"session": token})
    assert c.get("/api/my/bookings").status_code == 200
    later = time.time() + 31 * 86400
    monkeypatch.setattr(main.time, "time", lambda: later)
    assert c.get("/api/my/bookings").status_code == 401
