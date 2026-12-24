import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import httpx
from fastapi import BackgroundTasks, Cookie, Depends, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator

ROOT = Path(__file__).parent
DIST = ROOT.parent / "frontend" / "dist"
DB = os.getenv("DB_PATH", str(ROOT / "app.db"))
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "http://127.0.0.1:8347/api/mock-webhook")
TEST_CODE = "0000"
SLOT = timedelta(minutes=60)
HORIZON_DAYS = 14
SESSION_SECONDS = 30 * 86400
log = logging.getLogger("uvicorn.error")

# Время записи (starts_at) хранится как локальное время бизнеса: YYYY-MM-DDTHH:MM.
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    phone TEXT NOT NULL UNIQUE,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    business TEXT NOT NULL DEFAULT '',
    slug TEXT UNIQUE,
    days TEXT NOT NULL DEFAULT '[]',
    capacity INTEGER NOT NULL DEFAULT 1,
    tz TEXT NOT NULL DEFAULT 'UTC'
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    admin_id INTEGER NOT NULL REFERENCES users(id),
    client_id INTEGER NOT NULL REFERENCES users(id),
    starts_at TEXT NOT NULL,
    cancelled INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS bookings_admin ON bookings(admin_id, starts_at);
CREATE INDEX IF NOT EXISTS bookings_client ON bookings(client_id);
CREATE TABLE IF NOT EXISTS webhooks (
    booking_id INTEGER PRIMARY KEY REFERENCES bookings(id),
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
);
"""


def connect():
    # isolation_level=None: автокоммит, транзакции открываем явно
    con = sqlite3.connect(DB, timeout=10, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def get_db():
    with closing(connect()) as con:
        yield con


Db = Annotated[sqlite3.Connection, Depends(get_db)]


# --- Webhook: событие пишется в одной транзакции с записью, отправляется в фоне ---

def deliver(booking_id: int):
    with closing(connect()) as con:
        payload = con.execute(
            "SELECT payload FROM webhooks WHERE booking_id = ?", (booking_id,)
        ).fetchone()["payload"]
        for attempt in range(3):
            if attempt:
                time.sleep(attempt)
            try:
                httpx.post(
                    WEBHOOK_URL,
                    content=payload,
                    headers={"Content-Type": "application/json"},
                    timeout=5,
                ).raise_for_status()
                status = "sent"
                break
            except httpx.HTTPError as e:
                log.warning("webhook %s, попытка %s: %s", booking_id, attempt + 1, e)
                status = "failed"
        con.execute("UPDATE webhooks SET status = ? WHERE booking_id = ?", (status, booking_id))


def resend_undelivered():
    # ponytail: повтор только при старте сервера; для продакшена нужен периодический воркер
    with closing(connect()) as con:
        ids = [r[0] for r in con.execute("SELECT booking_id FROM webhooks WHERE status != 'sent'")]
    for booking_id in ids:
        deliver(booking_id)


@asynccontextmanager
async def lifespan(_):
    with closing(connect()) as con:
        con.execute("PRAGMA journal_mode = WAL")
        con.executescript(SCHEMA)
    threading.Thread(target=resend_undelivered, daemon=True).start()
    yield


app = FastAPI(title="Онлайн-запись", lifespan=lifespan)


# --- Авторизация ---

def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits[0] == "8":
        digits = "7" + digits[1:]
    if not 10 <= len(digits) <= 15:
        raise ValueError("Некорректный номер телефона")
    return "+" + digits


Name = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]


class AuthIn(BaseModel):
    phone: Annotated[str, AfterValidator(normalize_phone)]
    code: str
    first_name: Name = ""
    last_name: Name = ""
    business: Name = ""
    as_admin: bool = False


def optional_user(db: Db, session: Annotated[str | None, Cookie()] = None):
    return db.execute(
        """SELECT u.* FROM users u JOIN sessions s ON s.user_id = u.id
           WHERE s.token = ? AND s.expires_at > ?""",
        (session, time.time()),
    ).fetchone()


def current_user(user: Annotated[sqlite3.Row | None, Depends(optional_user)]):
    if user is None:
        raise HTTPException(401, "Войдите по номеру телефона")
    return user


def current_admin(user: Annotated[sqlite3.Row, Depends(current_user)]):
    if not user["is_admin"]:
        raise HTTPException(403, "Доступно только администратору")
    return user


User = Annotated[sqlite3.Row, Depends(current_user)]
Admin = Annotated[sqlite3.Row, Depends(current_admin)]


def user_json(u):
    keys = ("phone", "first_name", "last_name", "business", "slug", "capacity", "tz")
    return {k: u[k] for k in keys} | {"is_admin": bool(u["is_admin"]), "days": json.loads(u["days"])}


@app.post("/api/auth")
def auth(body: AuthIn, db: Db, response: Response):
    """Вход по телефону. Если переданы имя и фамилия, то заодно и регистрация."""
    if body.code != TEST_CODE:
        raise HTTPException(400, "Неверный код подтверждения")
    if body.first_name and body.last_name:
        db.execute(
            """INSERT INTO users (phone, first_name, last_name, business, is_admin)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (phone) DO UPDATE SET
                   first_name = excluded.first_name,
                   last_name = excluded.last_name,
                   business = CASE WHEN excluded.business = '' THEN business ELSE excluded.business END,
                   is_admin = max(is_admin, excluded.is_admin)""",
            (body.phone, body.first_name, body.last_name, body.business, body.as_admin),
        )
    elif body.as_admin:
        raise HTTPException(400, "Укажите имя и фамилию")
    user = db.execute("SELECT * FROM users WHERE phone = ?", (body.phone,)).fetchone()
    if user is None:
        raise HTTPException(404, "Этот номер ещё не зарегистрирован")
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires_at <= ?", (time.time(),))
    db.execute(
        "INSERT INTO sessions VALUES (?, ?, ?)", (token, user["id"], time.time() + SESSION_SECONDS)
    )
    response.set_cookie("session", token, httponly=True, samesite="lax", max_age=SESSION_SECONDS)
    return user_json(user)


@app.post("/api/logout")
def logout(db: Db, response: Response, session: Annotated[str | None, Cookie()] = None):
    db.execute("DELETE FROM sessions WHERE token = ?", (session,))
    response.delete_cookie("session")


@app.get("/api/me")
def me(user: Annotated[sqlite3.Row | None, Depends(optional_user)]):
    return user and user_json(user)


# --- Расписание ---

HHMM = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


def check_tz(name: str) -> str:
    try:
        ZoneInfo(name)
    except Exception:
        raise ValueError("Неизвестный часовой пояс")
    return name


class Day(BaseModel):
    weekday: int = Field(ge=0, le=6)  # 0 = понедельник
    start: HHMM
    end: HHMM

    @model_validator(mode="after")
    def fits_a_slot(self):
        if at(self.start) + SLOT > at(self.end):
            raise ValueError("Рабочий день должен длиться не менее 60 минут")
        return self


class ScheduleIn(BaseModel):
    days: list[Day] = Field(min_length=1, max_length=7)
    capacity: int = Field(ge=1, le=1000)  # 1 = индивидуальный формат
    tz: Annotated[str, AfterValidator(check_tz)]

    @model_validator(mode="after")
    def unique_days(self):
        if len({d.weekday for d in self.days}) != len(self.days):
            raise ValueError("Дни недели не должны повторяться")
        return self


def at(hhmm: str, day: str = "2000-01-01") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}")


def now_in(tz: str) -> datetime:
    return datetime.now(ZoneInfo(tz)).replace(tzinfo=None)


def to_utc(local: datetime, tz: str) -> datetime:
    return local.replace(tzinfo=ZoneInfo(tz)).astimezone(UTC)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


def free_slots(db, admin) -> dict[str, int]:
    """Будущие слоты администратора: {время начала: свободных мест}."""
    tz = admin["tz"]
    now = now_in(tz)
    # Пересечения считаем в UTC: в ночь перевода часов разница местного времени обманывает.
    # Запас в два слота нужен по той же причине.
    booked = [
        to_utc(datetime.fromisoformat(r[0]), tz)
        for r in db.execute(
            "SELECT starts_at FROM bookings WHERE admin_id = ? AND NOT cancelled AND starts_at > ?",
            (admin["id"], iso(now - 2 * SLOT)),
        )
    ]

    def busiest(start):
        """Максимум одновременных клиентов в течение слота (после смены расписания слоты
        могут пересекаться со старыми записями частично)."""
        overlap = [b for b in booked if abs(b - start) < SLOT]
        moments = [start] + [b for b in overlap if b > start]
        return max(sum(b <= m < b + SLOT for b in overlap) for m in moments)

    hours = {d["weekday"]: d for d in json.loads(admin["days"])}
    slots = {}
    for offset in range(HORIZON_DAYS):
        day = now.date() + timedelta(days=offset)
        if not (h := hours.get(day.weekday())):
            continue
        t, end = at(h["start"], day.isoformat()), at(h["end"], day.isoformat())
        while t + SLOT <= end:
            start = to_utc(t, tz)
            # При переводе часов вперёд часть местного времени не существует: такие слоты пропускаем
            exists = start.astimezone(ZoneInfo(tz)).replace(tzinfo=None) == t
            if exists and t > now:
                slots[iso(t)] = max(0, admin["capacity"] - busiest(start))
            t += SLOT
    return slots


@app.put("/api/schedule")
def save_schedule(body: ScheduleIn, admin: Admin, db: Db):
    # Пояс фиксируется при первом сохранении (пока нет ссылки): записи хранят местное время,
    # и смена пояса сдвинула бы уже подтверждённые.
    db.execute(
        """UPDATE users SET days = ?, capacity = ?, tz = CASE WHEN slug IS NULL THEN ? ELSE tz END,
               slug = coalesce(slug, ?) WHERE id = ?""",
        (
            json.dumps([d.model_dump() for d in body.days]),
            body.capacity,
            body.tz,
            secrets.token_urlsafe(6),
            admin["id"],
        ),
    )
    return user_json(db.execute("SELECT * FROM users WHERE id = ?", (admin["id"],)).fetchone())


def admin_by_slug(db, slug):
    admin = db.execute("SELECT * FROM users WHERE slug = ?", (slug,)).fetchone()
    if admin is None:
        raise HTTPException(404, "Календарь не найден")
    return admin


@app.get("/api/calendar/{slug}")
def calendar(slug: str, db: Db):
    admin = admin_by_slug(db, slug)
    return {
        "name": f"{admin['first_name']} {admin['last_name']}",
        "business": admin["business"],
        "capacity": admin["capacity"],
        "tz": admin["tz"],
        "slots": [{"start": s, "free": n} for s, n in free_slots(db, admin).items()],
    }


# --- Записи ---

class BookingIn(BaseModel):
    start: str


@app.post("/api/calendar/{slug}/bookings", status_code=201)
def book(slug: str, body: BookingIn, user: User, db: Db, tasks: BackgroundTasks):
    # BEGIN IMMEDIATE берёт блокировку записи до чтения, поэтому проверка мест
    # и вставка атомарны: параллельный запрос ждёт и видит уже новое число мест.
    db.execute("BEGIN IMMEDIATE")
    try:
        admin = admin_by_slug(db, slug)
        slots = free_slots(db, admin)
        if body.start not in slots:
            raise HTTPException(409, "Это время недоступно, выберите другое")
        start = to_utc(datetime.fromisoformat(body.start), admin["tz"])
        own = db.execute(
            "SELECT starts_at FROM bookings WHERE admin_id = ? AND client_id = ? AND NOT cancelled",
            (admin["id"], user["id"]),
        )
        if any(
            abs(to_utc(datetime.fromisoformat(r[0]), admin["tz"]) - start) < SLOT for r in own
        ):
            raise HTTPException(409, "Вы уже записаны на это время")
        if slots[body.start] < 1:
            raise HTTPException(409, "Свободных мест не осталось, выберите другое время")
        booking_id = db.execute(
            "INSERT INTO bookings (admin_id, client_id, starts_at) VALUES (?, ?, ?)",
            (admin["id"], user["id"], body.start),
        ).lastrowid
        payload = {
            "event": "booking.created",
            "booking_id": booking_id,  # ключ идемпотентности для получателя
            "starts_at": start.astimezone(ZoneInfo(admin["tz"])).isoformat(),
            "duration_minutes": 60,
            "admin": {k: admin[k] for k in ("first_name", "last_name", "phone", "business")},
            "client": {k: user[k] for k in ("first_name", "last_name", "phone")},
        }
        db.execute(
            "INSERT INTO webhooks (booking_id, payload) VALUES (?, ?)",
            (booking_id, json.dumps(payload, ensure_ascii=False)),
        )
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    tasks.add_task(deliver, booking_id)
    return {"id": booking_id, "start": body.start}


@app.get("/api/my/bookings")
def my_bookings(user: User, db: Db):
    rows = db.execute(
        """SELECT b.id, b.starts_at AS start, b.cancelled, a.first_name || ' ' || a.last_name AS name,
                  a.business, a.slug, a.tz
           FROM bookings b JOIN users a ON a.id = b.admin_id
           WHERE b.client_id = ? ORDER BY b.starts_at DESC""",
        (user["id"],),
    )
    return [
        dict(r) | {"cancelled": bool(r["cancelled"]), "past": r["start"] <= iso(now_in(r["tz"]))}
        for r in rows
    ]


@app.delete("/api/my/bookings/{booking_id}", status_code=204)
def cancel(booking_id: int, user: User, db: Db):
    b = db.execute(
        """SELECT b.starts_at, a.tz FROM bookings b JOIN users a ON a.id = b.admin_id
           WHERE b.id = ? AND b.client_id = ? AND NOT b.cancelled""",
        (booking_id, user["id"]),
    ).fetchone()
    if b is None:
        raise HTTPException(404, "Запись не найдена")
    if b["starts_at"] <= iso(now_in(b["tz"])):
        raise HTTPException(409, "Прошедшую запись отменить нельзя")
    db.execute("UPDATE bookings SET cancelled = 1 WHERE id = ?", (booking_id,))


@app.get("/api/admin/bookings")
def admin_bookings(admin: Admin, db: Db):
    rows = db.execute(
        """SELECT b.id, b.starts_at AS start, c.first_name || ' ' || c.last_name AS name, c.phone,
                  w.status AS webhook, w.payload
           FROM bookings b JOIN users c ON c.id = b.client_id JOIN webhooks w ON w.booking_id = b.id
           WHERE b.admin_id = ? AND NOT b.cancelled AND b.starts_at > ? ORDER BY b.starts_at""",
        (admin["id"], iso(now_in(admin["tz"]) - SLOT)),
    )
    return [dict(r) | {"payload": json.loads(r["payload"])} for r in rows]


@app.post("/api/mock-webhook")
def mock_webhook(payload: dict):
    """Локальная имитация внешней системы: печатает событие в консоль сервера."""
    log.info("MOCK WEBHOOK: %s", json.dumps(payload, ensure_ascii=False))
    return {"ok": True}


# --- Собранный фронтенд ---

app.mount("/assets", StaticFiles(directory=DIST / "assets", check_dir=False))


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    if path.startswith("api/"):
        raise HTTPException(404, "Не найдено")
    if not (DIST / "index.html").exists():
        raise HTTPException(503, "Фронтенд не собран: выполните npm run build в папке frontend")
    return FileResponse(DIST / "index.html")
