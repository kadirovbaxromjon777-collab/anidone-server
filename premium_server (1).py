import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
from datetime import datetime, timedelta
from urllib.parse import parse_qsl

from aiogram import Bot
from aiogram.types import LabeledPrice
from aiohttp import web

BOT_TOKEN = (os.getenv("BOT_TOKEN") or "").strip()
UPDATE_SECRET = (os.getenv("UPDATE_SECRET") or "").strip()
PORT = int(os.getenv("PORT", 8080))
DB_PATH = os.getenv("PREMIUM_DB_PATH", "premium.sqlite3")

bot = Bot(token=BOT_TOKEN)

db = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute("""
    CREATE TABLE IF NOT EXISTS premium_users (
        user_id INTEGER PRIMARY KEY,
        premium_until TEXT NOT NULL,
        last_charge_id TEXT NOT NULL DEFAULT ''
    )
""")
db.commit()


def is_premium(user_id: int) -> tuple[bool, str]:
    row = db.execute(
        "SELECT premium_until FROM premium_users WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if not row:
        return False, ""
    until_dt = datetime.fromisoformat(row["premium_until"])
    if until_dt > datetime.now():
        return True, until_dt.strftime("%d.%m.%Y")
    return False, ""


def activate_premium(user_id: int, days: int, charge_id: str) -> str:
    row = db.execute(
        "SELECT premium_until FROM premium_users WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    now = datetime.now()
    if row:
        current = datetime.fromisoformat(row["premium_until"])
        base = current if current > now else now
    else:
        base = now
    new_until = base + timedelta(days=days)
    db.execute(
        """
        INSERT INTO premium_users (user_id, premium_until, last_charge_id)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            premium_until = excluded.premium_until,
            last_charge_id = excluded.last_charge_id
        """,
        (user_id, new_until.isoformat(), charge_id),
    )
    db.commit()
    return new_until.strftime("%d.%m.%Y")


def verify_init_data(init_data: str) -> int | None:
    if not init_data or not BOT_TOKEN:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        got_hash = pairs.pop("hash", "")
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not got_hash or not hmac.compare_digest(calc, got_hash):
            return None
        user_obj = json.loads(pairs.get("user", "{}"))
        return int(user_obj["id"])
    except Exception:
        return None


CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, x-secret",
}


async def options_handler(_request):
    return web.Response(status=204, headers=CORS_HEADERS)


async def health_handler(_request):
    return web.json_response({"status": "ok"}, headers=CORS_HEADERS)


async def status_handler(request):
    user_id = verify_init_data(request.query.get("d", ""))
    if user_id is None:
        raw_id = request.query.get("user_id", "")
        user_id = int(raw_id) if raw_id.isdigit() else 0
    active, until = is_premium(user_id) if user_id else (False, "")
    return web.json_response(
        {"is_premium": active, "until": until},
        headers=CORS_HEADERS,
    )


async def create_invoice_handler(request):
    try:
        data = await request.json()
    except Exception:
        data = {}

    plan = str(data.get("plan", "month")).lower()
    user_id = verify_init_data(str(data.get("initData", "")))
    if user_id is None:
        user_id = int(data.get("user_id") or 0)
    if not user_id:
        return web.json_response(
            {"error": "user_id topilmadi"},
            status=400,
            headers=CORS_HEADERS,
        )

    if plan in {"year", "1y", "365"}:
        title = "ANIDONE Premium (1 yil)"
        amount = 220
        plan_key = "year"
    else:
        title = "ANIDONE Premium (1 oy)"
        amount = 25
        plan_key = "month"

    invoice_link = await bot.create_invoice_link(
        title=title,
        description="Obunasiz, reklamasiz va 1080p sifatda anime tomosha qilish",
        payload=f"prem_{plan_key}_{user_id}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=title, amount=amount)],
    )
    return web.json_response(
        {"invoice_link": invoice_link, "url": invoice_link},
        headers=CORS_HEADERS,
    )


async def tg_update_handler(request):
    if UPDATE_SECRET and request.headers.get("x-secret") != UPDATE_SECRET:
        return web.json_response({"error": "forbidden"}, status=403)

    update = await request.json()

    pre = update.get("pre_checkout_query")
    if pre:
        await bot.answer_pre_checkout_query(pre["id"], ok=True)
        return web.json_response({"ok": True})

    msg = update.get("message") or {}
    sp = msg.get("successful_payment")
    if sp:
        payload = sp.get("invoice_payload", "")
        charge_id = sp.get("telegram_payment_charge_id", "")
        parts = payload.split("_")
        if len(parts) == 3 and parts[0] == "prem":
            plan_key = parts[1]
            user_id = int(parts[2])
            days = 365 if plan_key == "year" else 30
            until = activate_premium(user_id, days, charge_id)
            try:
                await bot.send_message(
                    chat_id=user_id,
                    text=(
                        f"👑 Tabriklaymiz! **ANIDONE Premium** ({until} gacha) "
                        "muvaffaqiyatli faollashtirildi!"
                    ),
                    parse_mode="Markdown",
                )
            except Exception:
                pass

    return web.json_response({"ok": True})


def create_app():
    app = web.Application()
    app.router.add_route("OPTIONS", "/{tail:.*}", options_handler)
    app.router.add_get("/", health_handler)
    app.router.add_get("/status", status_handler)
    app.router.add_get("/api/premium-status", status_handler)
    app.router.add_post("/invoice", create_invoice_handler)
    app.router.add_post("/create-invoice", create_invoice_handler)
    app.router.add_post("/api/create-invoice", create_invoice_handler)
    app.router.add_post("/tg-update", tg_update_handler)
    return app


if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=PORT)
