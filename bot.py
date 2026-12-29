"""Telegram-бот с нейросетью, подпиской и встроенным локальным сервером.

Меню — постоянная клавиатура внизу экрана. Пользователь выбирает модель из
списка LLM_MODELS (.env) и характер ответов; общение идёт через
OpenAI-совместимый API. Дополнительно есть инструменты (кости, монетка,
факты, цитаты, курсы ЦБ, калькулятор, напоминания, экспорт истории, отзывы).

Тарифы: бесплатный «Старт» с суточным лимитом вопросов и платные «Плюс» и
«Про» на 30 дней (звёзды Telegram или подарочные купоны).

Вместе с ботом поднимается локальный веб-сервер (127.0.0.1:8080) — админ-панель
и JSON API со статистикой, пользователями, купонами, рассылкой и подписками.
Доступ к API защищён токеном из web_token.txt. Данные пользователей — users.json.
"""

from __future__ import annotations

import ast
import asyncio
import html
import json
import logging
import os
import random
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
)
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("neuro-bot")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://text.pollinations.ai/openai").rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
DEFAULT_MODEL = os.getenv("LLM_MODEL", "openai").strip() or "openai"
# Набор моделей по умолчанию. У бесплатного Pollinations сейчас доступны
# openai-fast и его алиас openai; остальные модели — только с ключом своего провайдера.
DEFAULT_MODELS = ["openai-fast", "openai"]
MODELS = [m.strip() for m in os.getenv("LLM_MODELS", "").split(",") if m.strip()] or DEFAULT_MODELS
if DEFAULT_MODEL not in MODELS:
    MODELS.insert(0, DEFAULT_MODEL)
MAX_HISTORY = int(os.getenv("MAX_HISTORY_MESSAGES", "20"))
REQUEST_TIMEOUT = int(os.getenv("LLM_TIMEOUT_SECONDS", "90"))
# Через сколько секунд штатно остановить polling (0 — работать бесконечно).
# Нужно для бесплатного запуска на GitHub Actions: там работа ограничена 6 часами.
BOT_MAX_RUNTIME_SECONDS = int(os.getenv("BOT_MAX_RUNTIME_SECONDS", "0") or 0)
# Telegram id администраторов бота (кому доступны /coupon и /coupons), через запятую
ADMIN_IDS = {
    int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.strip().isdigit()
}

# Встроенный веб-сервер (админ-панель и API), слушает только localhost.
WEB_HOST = os.getenv("WEB_HOST", "127.0.0.1").strip() or "127.0.0.1"
WEB_PORT = int(os.getenv("WEB_PORT", "8080"))
# Папка данных (users.json, coupons.json, reminders.json, feedback.json, web_token.txt).
# По умолчанию — папка скрипта; в контейнере задаётся DATA_DIR=/data.
DATA_DIR = Path(os.getenv("DATA_DIR", "").strip() or str(Path(__file__).resolve().parent))
WEB_TOKEN_FILE = DATA_DIR / "web_token.txt"

# Подписи кнопок нижней клавиатуры (по ним же ловим нажатия)
BTN_NEW_CHAT = "💬 Новый диалог"
BTN_MODEL = "🧠 Модель"
BTN_ROLE = "🎭 Характер"
BTN_STATS = "📊 Статистика"
BTN_SUB = "💎 Подписка"
BTN_HELP = "❓ Помощь"
BTN_TOOLS = "🧰 Инструменты"
BTN_ASK = "🚀 Спросить нейросеть"

# Роли: ключ -> (название для меню, системный промпт)
ROLES: dict[str, tuple[str, str]] = {
    "assistant": (
        "🧑‍💼 Обычный помощник",
        "Ты — дружелюбный и грамотный помощник. Отвечаешь на русском языке, кратко и по делу.",
    ),
    "coder": (
        "👨‍💻 Программист",
        "Ты — опытный программист. Отвечаешь на русском языке, даёшь рабочий код и короткие пояснения к нему.",
    ),
    "teacher": (
        "🎓 Учитель",
        "Ты — терпеливый учитель. Объясняешь простыми словами, по шагам, с примерами и проверочным вопросом в конце.",
    ),
    "writer": (
        "✍️ Писатель",
        "Ты — талантливый писатель и редактор. Пишешь живо и образно, а тексты редактируешь бережно к авторскому стилю.",
    ),
}


@dataclass(frozen=True)
class Plan:
    """Тариф подписки."""

    key: str
    emoji: str
    title: str
    price_stars: int  # цена в звёздах за период (0 — бесплатно)
    days: int  # срок действия после оплаты (0 — бессрочно)
    daily_limit: int | None  # вопросов в день (None — без лимита)
    note: str  # короткое описание для меню


PLANS: dict[str, Plan] = {
    "free": Plan("free", "🆓", "Старт", 0, 0, 15, "15 вопросов в день · базовые модели"),
    "plus": Plan("plus", "⭐", "Плюс", 149, 30, 200, "200 вопросов в день · модели «Плюс»"),
    "pro": Plan("pro", "💎", "Про", 399, 30, None, "безлимит вопросов · все модели"),
}

# Уровни доступа к моделям: free < plus < pro.
# Модели, которых нет в словаре, доступны на бесплатном тарифе.
PLAN_ORDER = {"free": 0, "plus": 1, "pro": 2}
MODEL_MIN_PLAN: dict[str, str] = {
    "openai-fast": "free",
    "openai": "free",
    "llama3.1": "free",
    "gpt-4o-mini": "plus",
    "deepseek-chat": "plus",
    "gpt-4o": "pro",
    "gpt-4.1-mini": "pro",
    "deepseek-reasoner": "pro",
}

ROLES_TEXT = "🎭 <b>Характер ответов</b>\n\nВыберите стиль общения:"
HELP_TEXT = (
    "❓ <b>Помощь</b>\n\n"
    "• Напишите любой вопрос обычным сообщением — нейросеть ответит.\n"
    "• <b>💬 Новый диалог</b> — забыть историю и начать с чистого листа.\n"
    "• <b>🧠 Модель</b> — выбрать нейросеть; часть моделей открывается на тарифах "
    "⭐ Плюс и 💎 Про (в меню отмечены 🔒).\n"
    "• <b>🎭 Характер</b> — стиль ответов: помощник, программист, учитель, писатель.\n"
    "• <b>📊 Статистика</b> — модель, характер, тариф и счётчик вопросов.\n"
    "• <b>🧰 Инструменты</b> — монетка, кости, факты, цитаты, курсы валют, калькулятор, напоминания, экспорт истории.\n"
    "• <b>💎 Подписка</b> — тарифы и оплата звёздами Telegram.\n\n"
    "Команды: /start — меню, /tools — инструменты, /profile — профиль, "
    "/remind 10m текст — напоминание, /rates — курсы валют ЦБ, /reset — очистить историю."
)


def main_text() -> str:
    return (
        "🧠 <b>Нейросеть на связи</b>\n\n"
        "Просто напиши вопрос сообщением — и я отвечу.\n"
        f"Бесплатно: {PLANS['free'].daily_limit} вопросов в день · тарифы — кнопка «{BTN_SUB}».\n"
        "Кнопки меню — внизу экрана 👇"
    )


@dataclass
class UserState:
    """Состояние одного пользователя. Тариф и счётчики сохраняются в users.json."""

    history: list[dict[str, str]] = field(default_factory=list)
    model: str = DEFAULT_MODEL
    role: str = "assistant"
    asked: int = 0
    plan: str = "free"
    paid_until: float | None = None  # unix-время окончания подписки
    used_date: str = ""  # дата, за которую считается used_today
    used_today: int = 0


_states: dict[int, UserState] = {}
STATE_FILE = DATA_DIR / "users.json"


def _known_model(value: str) -> str:
    """Проверяет, что сохранённая модель есть в списке доступных."""
    return value if value in MODELS else DEFAULT_MODEL


def state_of(user_id: int) -> UserState:
    st = _states.get(user_id)
    if st is None:
        st = UserState(model=DEFAULT_MODEL)
        _states[user_id] = st
    return st


def load_states() -> None:
    """Поднимает тарифы и счётчики из users.json при запуске."""
    if not STATE_FILE.exists():
        return
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.warning("Не удалось прочитать %s — начинаю с чистых данных", STATE_FILE)
        return
    if not isinstance(raw, dict):
        return
    for uid, data in raw.items():
        if not isinstance(data, dict):
            continue
        try:
            user_id = int(uid)
        except (TypeError, ValueError):
            continue
        _states[user_id] = UserState(
            model=_known_model(str(data.get("model") or DEFAULT_MODEL)),
            role=data.get("role") if data.get("role") in ROLES else "assistant",
            asked=int(data.get("asked") or 0),
            plan=data.get("plan") if data.get("plan") in PLANS else "free",
            paid_until=float(data["paid_until"]) if data.get("paid_until") else None,
            used_date=str(data.get("used_date") or ""),
            used_today=int(data.get("used_today") or 0),
        )


def save_states() -> None:
    """Атомарно сохраняет тарифы и счётчики в users.json."""
    data = {
        str(uid): {
            "model": st.model,
            "role": st.role,
            "asked": st.asked,
            "plan": st.plan,
            "paid_until": st.paid_until,
            "used_date": st.used_date,
            "used_today": st.used_today,
        }
        for uid, st in _states.items()
    }
    tmp = STATE_FILE.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except OSError:
        log.exception("Не удалось сохранить %s", STATE_FILE)


def effective_plan(st: UserState) -> Plan:
    """Текущий тариф с учётом срока действия подписки."""
    if st.plan != "free" and st.paid_until and st.paid_until > time.time():
        return PLANS.get(st.plan, PLANS["free"])
    return PLANS["free"]


def _model_allowed(plan_key: str, model: str) -> bool:
    """Доступна ли модель на данном тарифе."""
    need = MODEL_MIN_PLAN.get(model, "free")
    return PLAN_ORDER.get(plan_key, 0) >= PLAN_ORDER.get(need, 0)


def model_allowed(st: UserState, model: str) -> bool:
    """Доступна ли модель пользователю с учётом его действующего тарифа."""
    return _model_allowed(effective_plan(st).key, model)


def accessible_model(st: UserState) -> str:
    """Текущая модель пользователя, а если она недоступна — первая подходящая."""
    if st.model in MODELS and model_allowed(st, st.model):
        return st.model
    for m in MODELS:
        if model_allowed(st, m):
            return m
    for m, need in MODEL_MIN_PLAN.items():
        if need == "free":
            return m
    return DEFAULT_MODEL


def ensure_day(st: UserState) -> None:
    """Сбрасывает суточный счётчик, если наступил новый день."""
    today = date.today().isoformat()
    if st.used_date != today:
        st.used_date = today
        st.used_today = 0


def plan_line(st: UserState) -> str:
    plan = effective_plan(st)
    if plan.key == "free":
        return f"{plan.emoji} {plan.title} (бесплатно)"
    return f"{plan.emoji} {plan.title} до {datetime.fromtimestamp(st.paid_until).strftime('%d.%m.%Y')}"


def usage_line(st: UserState, plan: Plan) -> str:
    if plan.daily_limit is None:
        return "сегодня: безлимит"
    return f"сегодня: {st.used_today} из {plan.daily_limit}"


def sub_text(st: UserState) -> str:
    ensure_day(st)
    plan = effective_plan(st)
    lines = [
        "💎 <b>Подписка</b>",
        "",
        f"Ваш тариф: <b>{plan.emoji} {plan.title}</b>",
        usage_line(st, plan).capitalize(),
        "",
        "<b>Тарифы:</b>",
    ]
    for p in PLANS.values():
        if p.price_stars == 0:
            lines.append(f"{p.emoji} <b>{p.title}</b> — бесплатно · {p.note}")
        else:
            lines.append(f"{p.emoji} <b>{p.title}</b> — {p.price_stars} ⭐ на {p.days} дней · {p.note}")
    lines += [
        "",
        "Кнопки ниже — ссылки на оплату звёздами Telegram (⭐). Тариф действует 30 дней "
        "с момента оплаты; повторная оплата того же тарифа продлевает срок. "
        "Ссылку можно переслать — подписка достанется тому, кто оплатит.",
        "🎁 Есть подарочный купон? Просто пришлите его код сообщением в чат.",
    ]
    return "\n".join(lines)


def limit_text(plan: Plan) -> str:
    return (
        "⛔️ <b>Лимит на сегодня исчерпан</b>\n\n"
        f"Тариф {plan.emoji} <b>{plan.title}</b>: {plan.daily_limit} вопросов в день.\n"
        "Завтра лимит обновится. А чтобы спрашивать больше уже сейчас — оформите подписку:"
    )


MODELS_TEXT = (
    "🧠 <b>Выбор модели</b>\n\n"
    "Активная модель отмечена ✅. Модели с 🔒 открываются на платном тарифе.\n"
    "🆓 — бесплатно, ⭐ — тариф «Плюс», 💎 — тариф «Про».\n"
    "Если модель недоступна у провайдера, бот сообщит об ошибке — выберите другую."
)


def main_menu() -> ReplyKeyboardMarkup:
    """Кнопки внизу экрана: пары кнопок и широкие кнопки внизу."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_NEW_CHAT), KeyboardButton(text=BTN_MODEL)],
            [KeyboardButton(text=BTN_ROLE), KeyboardButton(text=BTN_STATS)],
            [KeyboardButton(text=BTN_SUB), KeyboardButton(text=BTN_HELP)],
            [KeyboardButton(text=BTN_TOOLS)],
            [KeyboardButton(text=BTN_ASK)],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Напишите вопрос…",
    )


def _ibtn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _close_row() -> list[InlineKeyboardButton]:
    return [_ibtn("✖️ Закрыть", "close_sub")]


def models_menu(current: str, plan_key: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(MODELS), 2):
        row = []
        for m in MODELS[i : i + 2]:
            need = MODEL_MIN_PLAN.get(m, "free")
            if not _model_allowed(plan_key, m):
                plan = PLANS[need]
                label = f"🔒 {m} · {plan.emoji} {plan.title}"
            else:
                label = ("✅ " if m == current else "🤖 ") + m
                if need != "free":
                    label += f" · {PLANS[need].emoji}"
            row.append(_ibtn(label, f"model:{m}"))
        rows.append(row)
    rows.append(_close_row())
    return InlineKeyboardMarkup(inline_keyboard=rows)


def roles_menu(current: str) -> InlineKeyboardMarkup:
    keys = list(ROLES)
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(keys), 2):
        row = []
        for key in keys[i : i + 2]:
            label = ("✅ " if key == current else "") + ROLES[key][0]
            row.append(_ibtn(label, f"role:{key}"))
        rows.append(row)
    rows.append(_close_row())
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def plan_invoice_link(bot: Bot, plan: Plan, user_id: int) -> str:
    """Создаёт ссылку-счёт Telegram Stars на оплату тарифа (t.me/$...)."""
    return await bot.create_invoice_link(
        title=f"Подписка «{plan.title}» на {plan.days} дней",
        description=(
            f"Нейросеть-бот: {plan.note}. Тариф действует {plan.days} дней с момента оплаты."
        ),
        payload=pay_payload(plan.key, user_id),
        currency="XTR",
        prices=[LabeledPrice(label=f"{plan.title}: {plan.days} дней", amount=plan.price_stars)],
        provider_token="",
    )


async def sub_menu(bot: Bot, user_id: int) -> InlineKeyboardMarkup:
    """Кнопки тарифов — ссылки на оплату звёздами (если ссылка не создалась — обычная кнопка-счёт)."""
    rows: list[list[InlineKeyboardButton]] = []
    for p in PLANS.values():
        if p.price_stars <= 0:
            continue
        label = f"{p.emoji} {p.title} — {p.price_stars} ⭐ / {p.days} дн."
        try:
            link = await plan_invoice_link(bot, p, user_id)
            rows.append([InlineKeyboardButton(text=label, url=link)])
        except Exception:
            log.exception("Не удалось создать ссылку-счёт для тарифа %s", p.key)
            rows.append([_ibtn(label, f"buy:{p.key}")])
    rows.append(_close_row())
    return InlineKeyboardMarkup(inline_keyboard=rows)


def model_label(model: str) -> str:
    """Название модели с пометкой требуемого тарифа."""
    need = MODEL_MIN_PLAN.get(model, "free")
    if need == "free":
        return model
    plan = PLANS[need]
    return f"{model} · {plan.emoji} {plan.title}"


def stats_text(st: UserState) -> str:
    ensure_day(st)
    plan = effective_plan(st)
    return (
        "📊 <b>Статистика</b>\n\n"
        f"🧠 Модель: <code>{html.escape(model_label(st.model))}</code>\n"
        f"🎭 Характер: {html.escape(ROLES[st.role][0])}\n"
        f"💎 Тариф: {html.escape(plan_line(st))}\n"
        f"📈 {html.escape(usage_line(st, plan))}\n"
        f"❓ Всего вопросов: {st.asked}"
    )


def split_text(text: str, limit: int = 3900) -> list[str]:
    """Режет длинный ответ на части, которые пролезают в одно сообщение Telegram."""
    text = text.strip() or "…"
    parts: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n ")
    parts.append(text)
    return parts


def pay_payload(plan_key: str, user_id: int) -> str:
    """payload счёта: sub:<тариф>:<id пользователя>:<время>."""
    return f"sub:{plan_key}:{user_id}:{int(time.time())}"


def parse_pay_payload(payload: str | None) -> tuple[str, int | None]:
    """Возвращает (ключ тарифа, user_id) из payload счёта; ('', None) при ошибке."""
    parts = (payload or "").split(":")
    if len(parts) < 3 or parts[0] != "sub":
        return "", None
    try:
        return parts[1], int(parts[2])
    except ValueError:
        return "", None


def activate_subscription(user_id: int, plan_key: str, days: int | None = None) -> UserState:
    """Продлевает подписку на срок тарифа (или включает её с текущего момента)."""
    st = state_of(user_id)
    plan = PLANS[plan_key]
    days = int(days or plan.days)
    now = time.time()
    if st.plan == plan.key and st.paid_until and st.paid_until > now:
        st.paid_until += days * 86400
    else:
        st.paid_until = now + days * 86400
    st.plan = plan.key
    save_states()
    return st


# --- Подарочные купоны (одноразовые) ----------------------------------------

COUPONS_FILE = DATA_DIR / "coupons.json"
COUPON_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # без похожих символов 0/O/1/I
COUPON_RE = re.compile(r"GIFT-[A-Z0-9]{4}-[A-Z0-9]{4}")
_coupons: dict[str, dict] = {}


def generate_coupon_code() -> str:
    """Случайный код вида GIFT-7K2M-9QXA."""
    part = lambda: "".join(secrets.choice(COUPON_ALPHABET) for _ in range(4))
    return f"GIFT-{part()}-{part()}"


def load_coupons() -> None:
    """Поднимает купоны из coupons.json при запуске."""
    if not COUPONS_FILE.exists():
        return
    try:
        raw = json.loads(COUPONS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.warning("Не удалось прочитать %s — купоны не загружены", COUPONS_FILE)
        return
    if isinstance(raw, dict):
        for code, data in raw.items():
            if isinstance(data, dict):
                _coupons[str(code).strip().upper()] = data


def save_coupons() -> None:
    """Атомарно сохраняет купоны в coupons.json."""
    tmp = COUPONS_FILE.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(_coupons, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(COUPONS_FILE)
    except OSError:
        log.exception("Не удалось сохранить %s", COUPONS_FILE)


def create_coupon(plan_key: str, created_by: int | None = None, days: int | None = None) -> str:
    """Выпускает одноразовый подарочный купон на тариф и сохраняет его."""
    plan = PLANS[plan_key]
    code = generate_coupon_code()
    while code in _coupons:
        code = generate_coupon_code()
    _coupons[code] = {
        "plan": plan.key,
        "days": int(days or plan.days),
        "created_at": time.time(),
        "created_by": created_by,
        "used_by": None,
        "used_at": None,
    }
    save_coupons()
    return code


def redeem_coupon(code: str, user_id: int) -> tuple[bool, str]:
    """Активирует купон (одноразово) и включает подписку пользователю.

    Возвращает (успех, текст ответа для отправки в чат).
    """
    code = code.strip().upper()
    data = _coupons.get(code)
    if data is None:
        return False, "❌ Такой купон не найден. Проверьте код и попробуйте ещё раз."
    if data.get("used_by"):
        return False, "⌛️ Этот купон уже активирован — он одноразовый."
    plan = PLANS.get(str(data.get("plan", "")))
    if plan is None or plan.price_stars <= 0:
        return False, "❌ Купон повреждён. Обратитесь к тому, кто его выдал."
    days = int(data.get("days") or plan.days)
    data["used_by"] = user_id
    data["used_at"] = time.time()
    st = activate_subscription(user_id, plan.key, days)
    save_coupons()
    until = datetime.fromtimestamp(st.paid_until).strftime("%d.%m.%Y %H:%M")
    return True, (
        "🎁 <b>Купон активирован!</b>\n\n"
        f"Тариф {plan.emoji} <b>{plan.title}</b> теперь твой до <b>{until}</b> — {plan.note}.\n"
        "Приятного пользования! 🚀"
    )


async def ask_llm(messages: list[dict], model: str, attempts: int = 3) -> str:
    """Запрос к OpenAI-совместимому API /chat/completions.

    При сбое (5xx, обрыв связи, таймаут) повторяет запрос пару раз с паузой.
    """
    headers = {"Content-Type": "application/json"}
    if LLM_API_KEY:
        headers["Authorization"] = f"Bearer {LLM_API_KEY}"
    payload = {"model": model, "messages": messages}
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)

    last_error: Exception | None = None
    data: dict = {}
    for attempt in range(1, attempts + 1):
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{LLM_BASE_URL}/chat/completions", json=payload, headers=headers
                ) as resp:
                    body = await resp.text()
                    if resp.status != 200:
                        raise RuntimeError(f"LLM API {resp.status}: {body[:500]}")
                    data = json.loads(body)
            break
        except Exception as exc:
            last_error = exc
            err_text = str(exc)
            # 4xx (кроме 429 «слишком много запросов») повторять бессмысленно
            if err_text.startswith("LLM API 4") and not err_text.startswith("LLM API 429"):
                log.warning("Запрос отклонён API (%s) — без повторов", err_text[:200])
                raise RuntimeError(f"Нейросеть отклонила запрос: {err_text[:300]}") from exc
            if attempt < attempts:
                log.warning("Попытка %s из %s не удалась (%s) — повторяю", attempt, attempts, exc)
                await asyncio.sleep(attempt * 1.5)
    else:
        raise RuntimeError(f"Нейросеть не ответила после {attempts} попыток: {last_error}")

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Неожиданный ответ API: {str(data)[:300]}") from exc

    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return (content or "").strip() or "…"


# --- Полезные функции: факты, цитаты, напоминания, фидбек --------------------

FACTS = [
    "Мёд практически не портится: археологи находили съедобный мёд в древних гробницах.",
    "Осьминог имеет три сердца и голубую кровь.",
    "На Венере сутки длиннее года: один оборот вокруг Солнца занимает меньше времени, чем оборот вокруг оси.",
    "Бананы — ягоды, а малина — нет: с ботанической точки зрения малина состоит из множества мелких плодов.",
    "Эйфелева башня летом становится выше примерно на 15 сантиметров из-за расширения металла.",
    "У кошек около 32 мышц в каждом ухе — поэтому они поворачивают уши почти на 180 градусов.",
    "Вода может кипеть и при комнатной температуре, если давление достаточно низкое.",
    "Первый в мире программист — Ада Лавлейс; она описала вычисление чисел Бернулли для аналитической машины ещё в 1843 году.",
]

QUOTES = [
    ("Знания — сила.", "Фрэнсис Бэкон"),
    ("Воображение важнее знания.", "Альберт Эйнштейн"),
    ("Кто хочет — ищет способ, кто не хочет — ищет причину.", "Сократ"),
    ("Всё гениальное просто.", "Йозеф Гайдн"),
    ("Мы то, что мы делаем постоянно. Совершенство — не действие, а привычка.", "Аристотель"),
    ("Дорогу осилит идущий.", "народная мудрость"),
    ("Успех — это сумма маленьких усилий, повторяемых день за днём.", "Роберт Кольер"),
    ("Лучшее время посадить дерево было двадцать лет назад. Следующее лучшее время — сегодня.", "китайская пословица"),
]

FEEDBACK_FILE = DATA_DIR / "feedback.json"
_feedback: list[dict] = []


def load_feedback() -> None:
    """Поднимает сохранённые сообщения обратной связи."""
    if not FEEDBACK_FILE.exists():
        return
    try:
        raw = json.loads(FEEDBACK_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.warning("Не удалось прочитать %s", FEEDBACK_FILE)
        return
    if isinstance(raw, list):
        _feedback.extend(item for item in raw if isinstance(item, dict))


def save_feedback() -> None:
    """Атомарно сохраняет обратную связь в feedback.json."""
    tmp = FEEDBACK_FILE.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(_feedback, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(FEEDBACK_FILE)
    except OSError:
        log.exception("Не удалось сохранить %s", FEEDBACK_FILE)


# --- Напоминания ------------------------------------------------------------

REMINDERS_FILE = DATA_DIR / "reminders.json"
_reminders: dict[str, dict] = {}
DURATION_RE = re.compile(r"^(\d+)\s*(s|sec|с|сек|m|min|м|мин|h|ч|час|d|д|дн|день|дней)$", re.IGNORECASE)
_DURATION_MULT = {
    "s": 1, "sec": 1, "с": 1, "сек": 1,
    "m": 60, "min": 60, "м": 60, "мин": 60,
    "h": 3600, "ч": 3600, "час": 3600,
    "d": 86400, "д": 86400, "дн": 86400, "день": 86400, "дней": 86400,
}


def load_reminders() -> None:
    """Поднимает напоминания из reminders.json."""
    if not REMINDERS_FILE.exists():
        return
    try:
        raw = json.loads(REMINDERS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.warning("Не удалось прочитать %s", REMINDERS_FILE)
        return
    if isinstance(raw, dict):
        for rid, data in raw.items():
            if isinstance(data, dict):
                _reminders[str(rid)] = data


def save_reminders() -> None:
    """Атомарно сохраняет напоминания в reminders.json."""
    tmp = REMINDERS_FILE.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(_reminders, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(REMINDERS_FILE)
    except OSError:
        log.exception("Не удалось сохранить %s", REMINDERS_FILE)


def parse_duration(text: str) -> int | None:
    """'10m', '2h', '1d', '30с' -> секунды (не больше 30 дней)."""
    m = DURATION_RE.fullmatch(text.strip())
    if not m:
        return None
    seconds = int(m.group(1)) * _DURATION_MULT[m.group(2).lower()]
    if seconds <= 0 or seconds > 30 * 86400:
        return None
    return seconds


def add_reminder(user_id: int, chat_id: int, text: str, seconds: int) -> dict:
    """Создаёт напоминание и сохраняет его."""
    rid = secrets.token_hex(4)
    reminder = {
        "id": rid,
        "user_id": user_id,
        "chat_id": chat_id,
        "text": text,
        "due": time.time() + seconds,
    }
    _reminders[rid] = reminder
    save_reminders()
    return reminder


async def reminder_worker(bot: Bot) -> None:
    """Фоновая задача: раз в 5 секунд проверяет напоминания и отправляет их."""
    while True:
        try:
            now = time.time()
            due = [(rid, r) for rid, r in list(_reminders.items()) if float(r.get("due", 0)) <= now]
            for rid, r in due:
                try:
                    await bot.send_message(
                        int(r["chat_id"]),
                        f"⏰ <b>Напоминание</b>\n\n{html.escape(str(r.get('text', '')))}",
                    )
                except Exception:
                    log.exception("Не удалось отправить напоминание %s", rid)
                _reminders.pop(rid, None)
            if due:
                save_reminders()
        except Exception:
            log.exception("Ошибка в обработчике напоминаний")
        await asyncio.sleep(5)


# --- Калькулятор ------------------------------------------------------------

_CALC_NODES = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.USub, ast.UAdd, ast.Load,
)


def safe_calc(expression: str) -> float:
    """Безопасно вычисляет арифметическое выражение (числа, + - * / // % **, скобки)."""
    expr = expression.strip().replace(",", ".")
    if not expr or len(expr) > 200:
        raise ValueError("Пустое или слишком длинное выражение")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError("Не удалось разобрать выражение") from exc
    for node in ast.walk(tree):
        if not isinstance(node, _CALC_NODES):
            raise ValueError("Можно использовать только числа и арифметические операции")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise ValueError("Можно использовать только числа")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            if not isinstance(node.right, ast.Constant) or abs(node.right.value) > 1000:
                raise ValueError("Слишком большая степень")
    result = eval(compile(tree, "<calc>", "eval"), {"__builtins__": {}}, {})  # noqa: S307
    if isinstance(result, complex) or abs(result) > 1e18:
        raise ValueError("Результат слишком большой")
    return result


# --- Прочее -----------------------------------------------------------------

def profile_text(user_id: int, st: UserState) -> str:
    ensure_day(st)
    plan = effective_plan(st)
    lines = [
        "👤 <b>Профиль</b>",
        "",
        f"🆔 ID: <code>{user_id}</code>",
        f"🧠 Модель: <code>{html.escape(model_label(st.model))}</code>",
        f"🎭 Характер: {html.escape(ROLES[st.role][0])}",
        f"💎 Тариф: {html.escape(plan_line(st))}",
        f"📈 {html.escape(usage_line(st, plan))}",
        f"❓ Всего вопросов: {st.asked}",
        f"💬 Сообщений в истории: {len(st.history)}",
    ]
    mine = [r for r in _reminders.values() if int(r.get("user_id", 0)) == user_id]
    if mine:
        lines.append(f"⏰ Активных напоминаний: {len(mine)}")
    return "\n".join(lines)


async def fetch_cbr_rates() -> str:
    """Курсы валют ЦБ РФ с cbr-xml-daily.ru (без ключа)."""
    url = "https://www.cbr-xml-daily.ru/daily_json.js"
    timeout = aiohttp.ClientTimeout(total=12)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            data = await resp.json(content_type=None)
    valute = data.get("Valute") or {}
    wanted = ["USD", "EUR", "CNY", "GBP", "TRY", "KZT", "BYN"]
    lines = [f"💱 <b>Курсы ЦБ РФ</b> · {html.escape(str(data.get('Date', ''))[:10])}", ""]
    for code in wanted:
        item = valute.get(code)
        if not isinstance(item, dict):
            continue
        nominal = int(item.get("Nominal") or 1)
        value = float(item.get("Value") or 0)
        prev = float(item.get("Previous") or 0)
        arrow = "▲" if value > prev else ("▼" if value < prev else "•")
        lines.append(
            f"<b>{html.escape(str(item.get('Name', code)))}</b>: "
            f"{value:.2f} ₽ за {nominal} {html.escape(code)} {arrow}"
        )
    if len(lines) <= 2:
        return "💱 Не удалось получить курсы — попробуйте позже."
    return "\n".join(lines)


def tools_menu() -> InlineKeyboardMarkup:
    rows = [
        [_ibtn("🎲 Кости", "tool:roll"), _ibtn("🪙 Монетка", "tool:coin")],
        [_ibtn("📖 Факт", "tool:fact"), _ibtn("💬 Цитата", "tool:quote")],
        [_ibtn("💱 Курсы ЦБ", "tool:rates"), _ibtn("🧮 Калькулятор", "tool:calc")],
        [_ibtn("⏰ Напоминание", "tool:remind"), _ibtn("📄 Экспорт истории", "tool:export")],
        [_ibtn("👤 Профиль", "tool:profile")],
        _close_row(),
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


TOOLS_TEXT = (
    "🧰 <b>Инструменты</b>\n\n"
    "Выберите действие кнопкой или используйте команды:\n"
    "/coin — орёл или решка\n"
    "/roll [N] — случайное число от 1 до N (по умолчанию 6)\n"
    "/fact — случайный факт\n"
    "/quote — цитата\n"
    "/choose a | b | c — выбрать вариант\n"
    "/calc 2+2*2 — калькулятор\n"
    "/rates — курсы валют ЦБ РФ\n"
    "/remind 10m текст — напоминание\n"
    "/reminders — мои напоминания\n"
    "/export — выгрузить историю диалога\n"
    "/feedback текст — написать администратору"
)


# --- Встроенный веб-сервер (админ-панель и API) ------------------------------

_web_token_cache: str | None = None


def web_token() -> str:
    """Токен админ-панели из web_token.txt; при отсутствии создаётся автоматически."""
    global _web_token_cache
    if _web_token_cache:
        return _web_token_cache
    token = ""
    try:
        token = WEB_TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if not token:
        token = secrets.token_urlsafe(24)
        try:
            WEB_TOKEN_FILE.write_text(token, encoding="utf-8")
        except OSError:
            log.warning("Не удалось сохранить токен в %s", WEB_TOKEN_FILE)
    _web_token_cache = token
    return token


def _web_authorized(request: web.Request) -> bool:
    token = request.headers.get("X-Admin-Token") or request.query.get("token") or ""
    return bool(token) and secrets.compare_digest(token, web_token())


def _deny() -> web.Response:
    return web.json_response({"error": "unauthorized"}, status=401)


def _user_public(uid: int, st: UserState) -> dict:
    ensure_day(st)
    plan = effective_plan(st)
    return {
        "user_id": uid,
        "plan": plan.key,
        "plan_title": plan.title,
        "paid_until": (
            datetime.fromtimestamp(st.paid_until).strftime("%d.%m.%Y %H:%M")
            if plan.key != "free" and st.paid_until
            else None
        ),
        "used_today": st.used_today,
        "daily_limit": plan.daily_limit,
        "asked": st.asked,
        "role": ROLES[st.role][0],
        "model": st.model,
        "model_plan": MODEL_MIN_PLAN.get(st.model, "free"),
        "history_len": len(st.history),
    }


async def web_health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "time": time.time()})


async def web_index(request: web.Request) -> web.Response:
    return web.Response(text=INDEX_HTML, content_type="text/html", charset="utf-8")


async def api_stats(request: web.Request) -> web.Response:
    if not _web_authorized(request):
        return _deny()
    users = len(_states)
    paid = sum(1 for st in _states.values() if effective_plan(st).key != "free")
    questions = sum(st.asked for st in _states.values())
    free_coupons = sum(1 for c in _coupons.values() if not c.get("used_by"))
    used_coupons = sum(1 for c in _coupons.values() if c.get("used_by"))
    return web.json_response({
        "users": users,
        "active_subscriptions": paid,
        "questions": questions,
        "free_coupons": free_coupons,
        "used_coupons": used_coupons,
        "reminders": len(_reminders),
        "feedback": len(_feedback),
        "models": MODELS,
        "model_plans": MODEL_MIN_PLAN,
    })


async def api_users(request: web.Request) -> web.Response:
    if not _web_authorized(request):
        return _deny()
    users = [_user_public(uid, st) for uid, st in _states.items()]
    users.sort(key=lambda u: (-u["asked"], u["user_id"]))
    return web.json_response({"users": users})


async def api_coupons(request: web.Request) -> web.Response:
    if request.method == "GET":
        if not _web_authorized(request):
            return _deny()
        items = [{"code": code, **data} for code, data in _coupons.items()]
        return web.json_response({"coupons": items})
    if not _web_authorized(request):
        return _deny()
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    plan_key = str(data.get("plan", "pro")).lower()
    if plan_key not in PLANS or PLANS[plan_key].price_stars <= 0:
        return web.json_response({"error": "plan must be plus or pro"}, status=400)
    try:
        count = int(data.get("count", 1))
        days_raw = data.get("days")
        days = int(days_raw) if days_raw not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        return web.json_response({"error": "count/days must be numbers"}, status=400)
    if not 1 <= count <= 50:
        return web.json_response({"error": "count must be 1..50"}, status=400)
    if days is not None and not 1 <= days <= 3650:
        return web.json_response({"error": "days must be 1..3650"}, status=400)
    codes = [create_coupon(plan_key, created_by=None, days=days) for _ in range(count)]
    return web.json_response({"codes": codes})


async def api_broadcast(request: web.Request) -> web.Response:
    if not _web_authorized(request):
        return _deny()
    bot: Bot | None = request.app.get("bot")
    if bot is None:
        return web.json_response({"error": "bot not running"}, status=503)
    try:
        data = await request.json()
        text = str(data.get("text", "")).strip()
    except Exception:
        text = ""
    if not text:
        return web.json_response({"error": "empty text"}, status=400)
    sent = failed = 0
    for uid in list(_states.keys()):
        try:
            await bot.send_message(uid, text, parse_mode=None)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    return web.json_response({"sent": sent, "failed": failed})


async def api_grant(request: web.Request) -> web.Response:
    if not _web_authorized(request):
        return _deny()
    try:
        data = await request.json()
        user_id = int(data["user_id"])
        plan_key = str(data["plan"]).lower()
        days = int(data.get("days") or PLANS[plan_key].days)
    except (KeyError, TypeError, ValueError):
        return web.json_response({"error": "need user_id and plan"}, status=400)
    if plan_key not in PLANS or PLANS[plan_key].price_stars <= 0:
        return web.json_response({"error": "plan must be plus or pro"}, status=400)
    if not 1 <= days <= 3650:
        return web.json_response({"error": "days must be 1..3650"}, status=400)
    st = activate_subscription(user_id, plan_key, days)
    return web.json_response({
        "user_id": user_id,
        "plan": plan_key,
        "until": datetime.fromtimestamp(st.paid_until).strftime("%d.%m.%Y %H:%M"),
    })


async def api_reminders(request: web.Request) -> web.Response:
    if not _web_authorized(request):
        return _deny()
    items = sorted(_reminders.values(), key=lambda r: float(r.get("due", 0)))
    return web.json_response({"reminders": items})


async def api_feedback(request: web.Request) -> web.Response:
    if not _web_authorized(request):
        return _deny()
    return web.json_response({"feedback": _feedback[-200:]})


async def start_web(bot: Bot) -> web.AppRunner:
    """Поднимает локальный веб-сервер с админ-панелью и API."""
    web_token()  # создаёт web_token.txt при первом запуске
    app = web.Application()
    app["bot"] = bot
    app.router.add_get("/", web_index)
    app.router.add_get("/healthz", web_health)
    app.router.add_get("/api/stats", api_stats)
    app.router.add_get("/api/users", api_users)
    app.router.add_get("/api/coupons", api_coupons)
    app.router.add_post("/api/coupons", api_coupons)
    app.router.add_post("/api/broadcast", api_broadcast)
    app.router.add_post("/api/grant", api_grant)
    app.router.add_get("/api/reminders", api_reminders)
    app.router.add_get("/api/feedback", api_feedback)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, WEB_HOST, WEB_PORT)
    await site.start()
    log.info("Веб-сервер запущен: http://%s:%s · токен в %s", WEB_HOST, WEB_PORT, WEB_TOKEN_FILE)
    return runner


INDEX_HTML = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CHAT DPT · админ-панель</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
         background: #0f1115; color: #e8eaf0; }
  header { padding: 18px 24px; background: #161a22; border-bottom: 1px solid #262c38;
           display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  h1 { font-size: 20px; margin: 0; }
  .spacer { flex: 1; }
  input, select, textarea, button { font: inherit; border-radius: 8px; border: 1px solid #303849;
           background: #161a22; color: #e8eaf0; padding: 8px 10px; }
  button { cursor: pointer; background: #2b6cff; border-color: #2b6cff; }
  button.secondary { background: #232a36; border-color: #303849; }
  main { padding: 24px; max-width: 1100px; margin: 0 auto; }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; }
  .card { background: #161a22; border: 1px solid #262c38; border-radius: 12px; padding: 14px; }
  .card .num { font-size: 28px; font-weight: 700; }
  .card .lbl { color: #97a0b3; font-size: 13px; }
  section { margin-top: 24px; background: #12151c; border: 1px solid #262c38; border-radius: 12px; padding: 16px; }
  h2 { margin: 0 0 12px; font-size: 17px; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid #232a36; }
  th { color: #97a0b3; font-weight: 500; }
  code { background: #1c222d; padding: 2px 6px; border-radius: 6px; }
  .row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
  .msg { color: #97a0b3; font-size: 14px; margin-top: 8px; white-space: pre-wrap; }
  .err { color: #ff7a7a; }
  .ok { color: #7ee2a8; }
  .hidden { display: none; }
  #login { margin: 60px auto; max-width: 420px; text-align: center; }
</style>
</head>
<body>
<header>
  <h1>CHAT DPT · админ-панель</h1>
  <span class="spacer"></span>
  <input id="token" type="password" placeholder="Токен админа" size="30">
  <button onclick="saveToken()">Войти</button>
  <button class="secondary" onclick="logout()">Выйти</button>
</header>
<div id="login" class="hidden">
  <h2>Нужен токен администратора</h2>
  <p class="msg">Токен хранится в файле <code>web_token.txt</code> в папке бота.</p>
</div>
<main id="app" class="hidden">
  <div class="cards" id="cards"></div>
  <section>
    <h2>Пользователи</h2>
    <div class="row"><button class="secondary" onclick="loadAll()">Обновить</button><span id="usersMsg" class="msg"></span></div>
    <div style="overflow-x:auto"><table id="users"></table></div>
  </section>
  <section>
    <h2>Купоны</h2>
    <div class="row">
      <select id="cPlan"><option value="pro">Про</option><option value="plus">Плюс</option></select>
      <input id="cDays" type="number" min="1" max="3650" value="30" placeholder="Дней" style="width:90px">
      <input id="cCount" type="number" min="1" max="50" value="1" placeholder="Кол-во" style="width:90px">
      <button onclick="makeCoupons()">Создать</button>
      <span id="cMsg" class="msg"></span>
    </div>
    <div style="overflow-x:auto"><table id="coupons"></table></div>
  </section>
  <section>
    <h2>Рассылка</h2>
    <textarea id="bText" rows="4" style="width:100%; box-sizing:border-box" placeholder="Текст сообщения всем пользователям"></textarea>
    <div class="row" style="margin-top:8px">
      <button onclick="broadcast()">Отправить всем</button>
      <span id="bMsg" class="msg"></span>
    </div>
  </section>
  <section>
    <h2>Напоминания</h2>
    <div style="overflow-x:auto"><table id="reminders"></table></div>
  </section>
  <section>
    <h2>Обратная связь</h2>
    <div style="overflow-x:auto"><table id="feedback"></table></div>
  </section>
</main>
<script>
let token = localStorage.getItem('admin_token') || new URLSearchParams(location.search).get('token') || '';
if (token) localStorage.setItem('admin_token', token);
document.getElementById('token').value = token;
function el(id){ return document.getElementById(id); }
function esc(s){ return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function fmtDate(ts){ if(!ts) return ''; return new Date(ts*1000).toLocaleString('ru-RU'); }
async function api(path, opts={}){
  const headers = Object.assign({'X-Admin-Token': token}, opts.headers || {});
  if (opts.body) headers['Content-Type'] = 'application/json';
  const r = await fetch(path, Object.assign({}, opts, {headers}));
  if (r.status === 401) { showLogin(); throw new Error('Нужен верный токен'); }
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}
function showLogin(){ el('app').classList.add('hidden'); el('login').classList.remove('hidden'); }
function showApp(){ el('login').classList.add('hidden'); el('app').classList.remove('hidden'); }
function saveToken(){ token = el('token').value.trim(); localStorage.setItem('admin_token', token); loadAll(); }
function logout(){ token=''; localStorage.removeItem('admin_token'); el('token').value=''; showLogin(); }
function table(target, headers, rows){
  const t = el(target);
  t.innerHTML = '<tr>' + headers.map(h => '<th>'+esc(h)+'</th>').join('') + '</tr>' +
    (rows.length ? rows.map(r => '<tr>' + r.map(c => '<td>'+c+'</td>').join('') + '</tr>').join('')
                 : '<tr><td colspan="'+headers.length+'" class="msg">Пусто</td></tr>');
}
async function loadAll(){
  if (!token) { showLogin(); return; }
  try {
    const [st, us, cp, rm, fb] = await Promise.all([
      api('/api/stats'), api('/api/users'), api('/api/coupons'), api('/api/reminders'), api('/api/feedback')
    ]);
    showApp();
    if (!el('token').value) el('token').value = token;
    const c = el('cards'); c.innerHTML = '';
    const items = [['Пользователи', st.users], ['Активные подписки', st.active_subscriptions],
      ['Вопросов', st.questions], ['Свободных купонов', st.free_coupons],
      ['Использованных купонов', st.used_coupons], ['Напоминаний', st.reminders]];
    for (const [label, num] of items) {
      const d = document.createElement('div'); d.className = 'card';
      d.innerHTML = '<div class="num">'+esc(num)+'</div><div class="lbl">'+esc(label)+'</div>';
      c.appendChild(d);
    }
    table('users', ['ID', 'Тариф', 'Оплачено до', 'Сегодня', 'Всего', 'Характер', 'Модель'],
      us.users.map(u => [esc(u.user_id), esc(u.plan_title), esc(u.paid_until || '—'),
        esc(u.used_today + (u.daily_limit === null ? ' / ∞' : ' / ' + u.daily_limit)),
        esc(u.asked), esc(u.role), '<code>'+esc(u.model)+'</code>']));
    table('coupons', ['Код', 'Тариф', 'Дней', 'Статус', 'Пользователь', 'Создан'],
      cp.coupons.map(x => ['<code>'+esc(x.code)+'</code>', esc(x.plan), esc(x.days),
        x.used_by ? 'использован' : 'свободен', esc(x.used_by || '—'), esc(fmtDate(x.created_at))]));
    table('reminders', ['ID', 'Пользователь', 'Текст', 'Когда'],
      rm.reminders.map(r => [esc(r.id), esc(r.user_id), esc(r.text), esc(fmtDate(r.due))]));
    table('feedback', ['Пользователь', 'Текст', 'Время'],
      fb.feedback.slice().reverse().map(f => [esc(f.user_id), esc(f.text), esc(fmtDate(f.at))]));
  } catch (e) { if (e.message !== 'Нужен верный токен') { el('app').classList.remove('hidden'); showLogin(); } }
}
async function makeCoupons(){
  try {
    el('cMsg').textContent = 'Создаю…'; el('cMsg').className = 'msg';
    const res = await api('/api/coupons', {method:'POST', body: JSON.stringify({
      plan: el('cPlan').value, count: Number(el('cCount').value) || 1,
      days: Number(el('cDays').value) || null
    })});
    el('cMsg').textContent = 'Созданы: ' + res.codes.join(', ');
    el('cMsg').className = 'msg ok';
    loadAll();
  } catch (e) { el('cMsg').textContent = e.message; el('cMsg').className = 'msg err'; }
}
async function broadcast(){
  if (!el('bText').value.trim()) { el('bMsg').textContent = 'Введите текст'; el('bMsg').className = 'msg err'; return; }
  try {
    el('bMsg').textContent = 'Отправляю…'; el('bMsg').className = 'msg';
    const res = await api('/api/broadcast', {method:'POST', body: JSON.stringify({text: el('bText').value})});
    el('bMsg').textContent = 'Отправлено: ' + res.sent + ', ошибок: ' + res.failed;
    el('bMsg').className = 'msg ok';
  } catch (e) { el('bMsg').textContent = e.message; el('bMsg').className = 'msg err'; }
}
loadAll();
</script>
</body>
</html>
"""


async def refresh_models_from_provider() -> None:
    """Если провайдер — Pollinations, оставляет в меню только реально доступные модели."""
    if "pollinations.ai" not in LLM_BASE_URL:
        return
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get("https://text.pollinations.ai/models") as resp:
                if resp.status != 200:
                    return
                data = await resp.json(content_type=None)
        if not isinstance(data, list):
            return
        available: set[str] = set()
        for item in data:
            if not isinstance(item, dict):
                continue
            if item.get("name"):
                available.add(str(item["name"]))
            for alias in item.get("aliases") or []:
                available.add(str(alias))
        if not available:
            return
        filtered = [m for m in MODELS if m in available]
        if filtered:
            MODELS[:] = filtered
            log.info("Доступные у провайдера модели: %s", ", ".join(MODELS))
        else:
            log.warning(
                "В LLM_MODELS нет доступных у провайдера моделей; доступны: %s",
                ", ".join(sorted(available)),
            )
        changed = False
        for st in _states.values():
            new_model = accessible_model(st)
            if new_model != st.model:
                st.model = new_model
                changed = True
        if changed:
            save_states()
    except Exception:
        log.warning(
            "Не удалось получить список моделей провайдера — оставляю LLM_MODELS",
            exc_info=True,
        )


load_states()
load_coupons()
load_feedback()
load_reminders()
dp = Dispatcher()


async def send_history_export(message: Message, st: UserState) -> None:
    """Отправляет историю диалога пользователю текстовым файлом."""
    if not st.history:
        await message.answer("📄 История диалога пуста — сначала поговорите с нейросетью.")
        return
    lines = []
    for item in st.history:
        who = "Вы" if item.get("role") == "user" else "Бот"
        lines.append(f"{who}: {item.get('content', '')}\n")
    data = "\n".join(lines).encode("utf-8")
    await message.answer_document(
        BufferedInputFile(data, filename="dialog-history.txt"),
        caption="📄 История вашего диалога",
    )


# --- Команды ---------------------------------------------------------------

@dp.message(CommandStart())
@dp.message(Command("menu"))
async def cmd_menu(message: Message) -> None:
    if message.from_user is not None:
        state_of(message.from_user.id)
    await message.answer(main_text(), reply_markup=main_menu())


@dp.message(Command("reset"))
async def cmd_reset(message: Message) -> None:
    if message.from_user is not None:
        state_of(message.from_user.id).history.clear()
    await message.answer("🧹 История диалога очищена. Задайте новый вопрос!", reply_markup=main_menu())


@dp.message(Command("profile"))
async def cmd_profile(message: Message) -> None:
    if message.from_user is None:
        return
    await message.answer(
        profile_text(message.from_user.id, state_of(message.from_user.id)),
        reply_markup=main_menu(),
    )


@dp.message(Command("id"))
async def cmd_id(message: Message) -> None:
    if message.from_user is None:
        return
    await message.answer(f"🆔 Ваш Telegram ID: <code>{message.from_user.id}</code>")


@dp.message(Command("tools"))
async def cmd_tools(message: Message) -> None:
    await message.answer(TOOLS_TEXT, reply_markup=tools_menu())


@dp.message(Command("roll"))
async def cmd_roll(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)
    max_n = 6
    if len(parts) > 1:
        try:
            max_n = int(parts[1].strip())
        except ValueError:
            await message.answer("🎲 Формат: <code>/roll 100</code> — число от 1 до N (2…1 000 000).")
            return
    if not 2 <= max_n <= 1_000_000:
        await message.answer("🎲 N должно быть от 2 до 1 000 000.")
        return
    await message.answer(f"🎲 Выпало: <b>{random.randint(1, max_n)}</b> (от 1 до {max_n})")


@dp.message(Command("coin"))
async def cmd_coin(message: Message) -> None:
    await message.answer(f"🪙 {random.choice(['Орёл', 'Решка'])}!")


@dp.message(Command("fact"))
async def cmd_fact(message: Message) -> None:
    await message.answer(f"📖 <b>Факт</b>\n\n{html.escape(random.choice(FACTS))}")


@dp.message(Command("quote"))
async def cmd_quote(message: Message) -> None:
    quote, author = random.choice(QUOTES)
    await message.answer(f"💬 <i>«{html.escape(quote)}»</i>\n— {html.escape(author)}")


@dp.message(Command("choose"))
async def cmd_choose(message: Message) -> None:
    body = (message.text or "").partition(" ")[2].strip()
    options = [o.strip() for o in re.split(r"[|,]", body) if o.strip()]
    if len(options) < 2:
        await message.answer("🤔 Формат: <code>/choose пицца | суши | бургер</code>")
        return
    choice = random.choice(options)
    await message.answer(f"🎯 Выбор: <b>{html.escape(choice)}</b>\n\nИз вариантов: {html.escape(', '.join(options))}")


@dp.message(Command("calc"))
async def cmd_calc(message: Message) -> None:
    expr = (message.text or "").partition(" ")[2].strip()
    if not expr:
        await message.answer("🧮 Формат: <code>/calc 2+2*2</code>")
        return
    try:
        result = safe_calc(expr)
    except Exception as exc:
        await message.answer(f"🧮 Не получилось вычислить: {html.escape(str(exc))}")
        return
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    await message.answer(f"🧮 <code>{html.escape(expr)}</code> = <b>{html.escape(str(result))}</b>")


@dp.message(Command("rates"))
async def cmd_rates(message: Message) -> None:
    try:
        text = await fetch_cbr_rates()
    except Exception:
        log.exception("Ошибка получения курсов валют")
        await message.answer("💱 Не удалось получить курсы валют — попробуйте позже.")
        return
    await message.answer(text)


@dp.message(Command("remind"))
async def cmd_remind(message: Message) -> None:
    if message.from_user is None:
        return
    body = (message.text or "").partition(" ")[2].strip()
    parts = body.split(maxsplit=1)
    if len(parts) < 2:
        await message.answer(
            "⏰ Формат: <code>/remind 10m текст</code>\n"
            "Интервал: секунды (s/с), минуты (m/м), часы (h/ч), дни (d/д), максимум 30 дней."
        )
        return
    seconds = parse_duration(parts[0])
    if seconds is None:
        await message.answer("⏰ Не понял интервал. Примеры: <code>10m</code>, <code>2h</code>, <code>1d</code>.")
        return
    text = parts[1].strip()
    if len(text) > 500:
        text = text[:500] + "…"
    reminder = add_reminder(message.from_user.id, message.chat.id, text, seconds)
    due = datetime.fromtimestamp(reminder["due"]).strftime("%d.%m.%Y %H:%M:%S")
    await message.answer(f"⏰ Напомню <b>{due}</b>:\n<i>{html.escape(text)}</i>")


@dp.message(Command("reminders"))
async def cmd_reminders(message: Message) -> None:
    if message.from_user is None:
        return
    mine = sorted(
        (r for r in _reminders.values() if int(r.get("user_id", 0)) == message.from_user.id),
        key=lambda r: float(r.get("due", 0)),
    )
    if not mine:
        await message.answer("⏰ Активных напоминаний нет. Создать: <code>/remind 10m текст</code>")
        return
    lines = ["⏰ <b>Ваши напоминания</b>", ""]
    for r in mine:
        due = datetime.fromtimestamp(float(r.get("due", 0))).strftime("%d.%m.%Y %H:%M")
        lines.append(f"• <code>{r.get('id')}</code> · {due} · {html.escape(str(r.get('text', '')))}")
    lines.append("\nУдалить все: /reminders_clear")
    await message.answer("\n".join(lines))


@dp.message(Command("reminders_clear"))
async def cmd_reminders_clear(message: Message) -> None:
    if message.from_user is None:
        return
    uid = message.from_user.id
    mine = [rid for rid, r in _reminders.items() if int(r.get("user_id", 0)) == uid]
    for rid in mine:
        _reminders.pop(rid, None)
    if mine:
        save_reminders()
    await message.answer(f"🧹 Удалено напоминаний: {len(mine)}")


@dp.message(Command("export"))
async def cmd_export(message: Message) -> None:
    if message.from_user is None:
        return
    await send_history_export(message, state_of(message.from_user.id))


@dp.message(Command("feedback"))
async def cmd_feedback(message: Message, bot: Bot) -> None:
    if message.from_user is None:
        return
    body = (message.text or "").partition(" ")[2].strip()
    if not body:
        await message.answer("✉️ Формат: <code>/feedback текст сообщения</code>")
        return
    if len(body) > 2000:
        body = body[:2000] + "…"
    _feedback.append({
        "user_id": message.from_user.id,
        "username": message.from_user.username,
        "text": body,
        "at": time.time(),
    })
    save_feedback()
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"✉️ <b>Обратная связь</b> от <code>{message.from_user.id}</code>"
                f"{(' (@' + html.escape(message.from_user.username) + ')') if message.from_user.username else ''}:\n\n"
                f"{html.escape(body)}",
            )
        except Exception:
            log.warning("Не удалось переслать фидбек администратору %s", admin_id)
    await message.answer("✉️ Спасибо! Сообщение отправлено администратору.")


# --- Подарочные купоны: команды администратора -------------------------------

@dp.message(Command("coupon"))
async def cmd_coupon(message: Message) -> None:
    """Админ: /coupon pro — выпустить одноразовый подарочный купон."""
    if message.from_user is None or message.from_user.id not in ADMIN_IDS:
        await message.answer("Эта команда — только для администратора бота (ADMIN_IDS в .env).")
        return
    parts = (message.text or "").split(maxsplit=1)
    key = parts[1].strip().lower() if len(parts) > 1 else ""
    plan = PLANS.get(key) if key else None
    if plan is None or plan.price_stars <= 0:
        await message.answer(
            "Использование: <code>/coupon pro</code> или <code>/coupon plus</code>\n"
            "Выпускает одноразовый подарочный купон на 30 дней."
        )
        return
    code = create_coupon(plan.key, created_by=message.from_user.id)
    await message.answer(
        f"🎁 Купон на тариф {plan.emoji} <b>{plan.title}</b> ({plan.days} дней):\n\n"
        f"<code>{code}</code>\n\n"
        "Пусть получатель отправит этот код боту сообщением — и подписка включится у него. "
        "Купон одноразовый: сработает только один раз.",
        reply_markup=main_menu(),
    )


@dp.message(Command("coupons"))
async def cmd_coupons(message: Message) -> None:
    """Админ: список выпущенных купонов и их статус."""
    if message.from_user is None or message.from_user.id not in ADMIN_IDS:
        await message.answer("Эта команда — только для администратора бота (ADMIN_IDS в .env).")
        return
    if not _coupons:
        await message.answer("Купонов пока нет. Выпустить: /coupon pro")
        return
    lines = ["🎁 <b>Купоны</b>", ""]
    for code, data in _coupons.items():
        plan = PLANS.get(str(data.get("plan", "")))
        title = f"{plan.emoji} {plan.title}" if plan else str(data.get("plan"))
        if data.get("used_by"):
            status = f"использован (id {data.get('used_by')})"
        else:
            status = "свободен"
        lines.append(f"<code>{html.escape(code)}</code> · {title} · {status}")
    await message.answer("\n".join(lines))


@dp.message(Command("stats"))
async def cmd_admin_stats(message: Message) -> None:
    """Админ: общая статистика бота."""
    if message.from_user is None or message.from_user.id not in ADMIN_IDS:
        await message.answer("Эта команда — только для администратора бота (ADMIN_IDS в .env).")
        return
    users = len(_states)
    paid = sum(1 for st in _states.values() if effective_plan(st).key != "free")
    questions = sum(st.asked for st in _states.values())
    free_coupons = sum(1 for c in _coupons.values() if not c.get("used_by"))
    used_coupons = sum(1 for c in _coupons.values() if c.get("used_by"))
    await message.answer(
        "📈 <b>Статистика бота</b>\n\n"
        f"👥 Пользователей: {users}\n"
        f"💎 Активных подписок: {paid}\n"
        f"❓ Вопросов задано: {questions}\n"
        f"🎁 Купонов свободно: {free_coupons} · использовано: {used_coupons}\n"
        f"⏰ Напоминаний: {len(_reminders)}\n"
        f"✉️ Сообщений обратной связи: {len(_feedback)}\n"
        f"🧠 Моделей в списке: {len(MODELS)}"
    )


@dp.message(Command("broadcast"))
async def cmd_broadcast(message: Message, bot: Bot) -> None:
    """Админ: /broadcast текст — рассылка всем пользователям."""
    if message.from_user is None or message.from_user.id not in ADMIN_IDS:
        await message.answer("Эта команда — только для администратора бота (ADMIN_IDS в .env).")
        return
    body = (message.text or "").partition(" ")[2].strip()
    if not body:
        await message.answer("📣 Формат: <code>/broadcast текст сообщения</code>")
        return
    sent = failed = 0
    for uid in list(_states.keys()):
        try:
            await bot.send_message(uid, body, parse_mode=None)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    await message.answer(f"📣 Рассылка завершена. Отправлено: {sent}, ошибок: {failed}.")


@dp.message(Command("grant"))
async def cmd_grant(message: Message) -> None:
    """Админ: /grant <user_id> <plus|pro> [дней] — выдать подписку вручную."""
    if message.from_user is None or message.from_user.id not in ADMIN_IDS:
        await message.answer("Эта команда — только для администратора бота (ADMIN_IDS в .env).")
        return
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("🎁 Формат: <code>/grant 123456789 pro 30</code>")
        return
    try:
        user_id = int(parts[1])
        plan_key = parts[2].lower()
    except ValueError:
        await message.answer("🎁 Неверный ID пользователя.")
        return
    plan = PLANS.get(plan_key)
    if plan is None or plan.price_stars <= 0:
        await message.answer("🎁 Тариф должен быть <code>plus</code> или <code>pro</code>.")
        return
    try:
        days = int(parts[3]) if len(parts) > 3 else plan.days
    except ValueError:
        await message.answer("🎁 Дней должно быть числом.")
        return
    if not 1 <= days <= 3650:
        await message.answer("🎁 Дней должно быть от 1 до 3650.")
        return
    st = activate_subscription(user_id, plan.key, days)
    until = datetime.fromtimestamp(st.paid_until).strftime("%d.%m.%Y %H:%M")
    await message.answer(
        f"🎁 Пользователю <code>{user_id}</code> выдан тариф {plan.emoji} <b>{plan.title}</b> "
        f"на {days} дн. до <b>{until}</b>."
    )


# --- Кнопки нижней клавиатуры ----------------------------------------------

@dp.message(F.text == BTN_NEW_CHAT)
async def on_new_chat(message: Message) -> None:
    if message.from_user is not None:
        state_of(message.from_user.id).history.clear()
    await message.answer("🧹 История диалога очищена. Задайте новый вопрос!")


@dp.message(F.text == BTN_MODEL)
async def on_model(message: Message) -> None:
    if message.from_user is None:
        return
    st = state_of(message.from_user.id)
    await message.answer(MODELS_TEXT, reply_markup=models_menu(st.model, effective_plan(st).key))


@dp.message(F.text == BTN_ROLE)
async def on_role(message: Message) -> None:
    if message.from_user is None:
        return
    st = state_of(message.from_user.id)
    await message.answer(ROLES_TEXT, reply_markup=roles_menu(st.role))


@dp.message(F.text == BTN_STATS)
async def on_stats(message: Message) -> None:
    if message.from_user is None:
        return
    await message.answer(stats_text(state_of(message.from_user.id)))


@dp.message(F.text == BTN_SUB)
async def on_sub(message: Message, bot: Bot) -> None:
    if message.from_user is None:
        return
    menu = await sub_menu(bot, message.from_user.id)
    await message.answer(sub_text(state_of(message.from_user.id)), reply_markup=menu)


@dp.message(F.text == BTN_HELP)
async def on_help(message: Message) -> None:
    await message.answer(HELP_TEXT)


@dp.message(F.text == BTN_TOOLS)
async def on_tools(message: Message) -> None:
    await message.answer(TOOLS_TEXT, reply_markup=tools_menu())


@dp.message(F.text == BTN_ASK)
async def on_ask(message: Message) -> None:
    await message.answer("Просто напишите вопрос сообщением в чат 👇")


# --- Inline-подменю выбора характера ----------------------------------------

async def safe_edit_text(message: Message, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    """Обновляет сообщение, не падая, если нажали уже выбранную кнопку (текст не изменился)."""
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            log.warning("Не удалось обновить сообщение: %s", exc)


async def safe_edit_markup(message: Message, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    """Меняет только inline-клавиатуру сообщения, не падая при «message is not modified»."""
    try:
        await message.edit_reply_markup(reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            log.warning("Не удалось обновить клавиатуру: %s", exc)


@dp.callback_query(F.data.startswith("model:"))
async def cb_set_model(cb: CallbackQuery) -> None:
    model = cb.data.split(":", 1)[1]
    if model not in MODELS:
        await cb.answer("Такой модели нет в списке")
        return
    st = state_of(cb.from_user.id)
    plan_key = effective_plan(st).key
    if not _model_allowed(plan_key, model):
        need = PLANS[MODEL_MIN_PLAN.get(model, "free")]
        await cb.answer(
            f"🔒 Модель {model} доступна на тарифе {need.emoji} {need.title}. "
            f"Оформить можно в «{BTN_SUB}».",
            show_alert=True,
        )
        return
    st.model = model
    save_states()
    if isinstance(cb.message, Message):
        await safe_edit_text(cb.message, MODELS_TEXT, models_menu(st.model, plan_key))
    await cb.answer(f"✅ Модель: {model}")


@dp.callback_query(F.data.startswith("role:"))
async def cb_set_role(cb: CallbackQuery) -> None:
    key = cb.data.split(":", 1)[1]
    if key not in ROLES:
        await cb.answer("Не получилось выбрать характер")
        return
    st = state_of(cb.from_user.id)
    st.role = key
    save_states()
    if isinstance(cb.message, Message):
        await safe_edit_text(cb.message, ROLES_TEXT, roles_menu(st.role))
    await cb.answer(f"✅ Характер: {ROLES[key][0]}")


@dp.callback_query(F.data == "close_sub")
async def cb_close_sub(cb: CallbackQuery) -> None:
    if isinstance(cb.message, Message):
        await safe_edit_markup(cb.message, None)
    await cb.answer()


@dp.callback_query(F.data.startswith("tool:"))
async def cb_tool(cb: CallbackQuery) -> None:
    """Кнопки inline-меню «Инструменты»."""
    if cb.message is None or not isinstance(cb.message, Message):
        await cb.answer()
        return
    action = cb.data.split(":", 1)[1]
    await cb.answer()
    msg = cb.message
    if action == "roll":
        await msg.answer(f"🎲 Выпало: <b>{random.randint(1, 6)}</b>")
    elif action == "coin":
        await msg.answer(f"🪙 {random.choice(['Орёл', 'Решка'])}!")
    elif action == "fact":
        await msg.answer(f"📖 <b>Факт</b>\n\n{html.escape(random.choice(FACTS))}")
    elif action == "quote":
        quote, author = random.choice(QUOTES)
        await msg.answer(f"💬 <i>«{html.escape(quote)}»</i>\n— {html.escape(author)}")
    elif action == "rates":
        try:
            text = await fetch_cbr_rates()
        except Exception:
            log.exception("Ошибка получения курсов валют")
            await msg.answer("💱 Не удалось получить курсы валют — попробуйте позже.")
            return
        await msg.answer(text)
    elif action == "calc":
        await msg.answer("🧮 Напишите: <code>/calc 2+2*2</code>")
    elif action == "remind":
        await msg.answer("⏰ Напишите: <code>/remind 10m текст</code>")
    elif action == "export":
        await send_history_export(msg, state_of(cb.from_user.id))
    elif action == "profile":
        await msg.answer(profile_text(cb.from_user.id, state_of(cb.from_user.id)))


# --- Оплата звёздами Telegram (Telegram Stars) ------------------------------

@dp.callback_query(F.data.startswith("buy:"))
async def cb_buy(cb: CallbackQuery) -> None:
    plan = PLANS.get(cb.data.split(":", 1)[1])
    if plan is None or plan.price_stars <= 0:
        await cb.answer("Этот тариф нельзя купить")
        return
    if not isinstance(cb.message, Message):
        await cb.answer("Не получилось создать счёт, попробуйте позже", show_alert=True)
        return
    try:
        await cb.message.answer_invoice(
            title=f"Подписка «{plan.title}» на {plan.days} дней",
            description=(
                f"Нейросеть-бот: {plan.note}. Тариф действует {plan.days} дней с момента оплаты."
            ),
            payload=pay_payload(plan.key, cb.from_user.id),
            currency="XTR",
            prices=[LabeledPrice(label=f"{plan.title}: {plan.days} дней", amount=plan.price_stars)],
            provider_token="",
            start_parameter="subscription",
        )
    except Exception:
        log.exception("Не удалось выставить счёт")
        await cb.answer("Не получилось создать счёт, попробуйте позже", show_alert=True)
        return
    await cb.answer("Счёт отправлен 👇")


@dp.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery) -> None:
    plan_key, _ = parse_pay_payload(query.invoice_payload)
    plan = PLANS.get(plan_key)
    if query.currency != "XTR" or plan is None or plan.price_stars <= 0:
        await query.answer(ok=False, error_message="Счёт устарел — откройте «💎 Подписка» и создайте новый.")
        return
    if query.total_amount != plan.price_stars:
        await query.answer(ok=False, error_message="Сумма счёта не совпадает с тарифом — создайте новый счёт.")
        return
    await query.answer(ok=True)


@dp.message(F.successful_payment)
async def on_paid(message: Message) -> None:
    if message.from_user is None or message.successful_payment is None:
        return
    sp = message.successful_payment
    plan_key, _ = parse_pay_payload(sp.invoice_payload)
    plan = PLANS.get(plan_key)
    if plan is None or plan.price_stars <= 0 or sp.currency != "XTR":
        log.warning("Неизвестный платёж: %s", sp.invoice_payload)
        return
    # Подписку получает тот, кто реально оплатил (ссылка-счёт может быть переслана другому).
    st = activate_subscription(message.from_user.id, plan.key)
    until = datetime.fromtimestamp(st.paid_until).strftime("%d.%m.%Y %H:%M")
    log.info("Оплата: user=%s plan=%s until=%s", message.from_user.id, plan.key, until)
    await message.answer(
        f"🎉 <b>Оплата прошла!</b>\n\n"
        f"Тариф {plan.emoji} <b>{plan.title}</b> активен до <b>{until}</b> — {plan.note}.\n"
        "Спасибо за поддержку! 🚀",
        reply_markup=main_menu(),
    )


@dp.callback_query()
async def cb_unknown(cb: CallbackQuery) -> None:
    """Кнопки из старых сообщений (до перехода на нижнюю клавиатуру)."""
    await cb.answer("Это старая кнопка — меню теперь внизу экрана 👇", show_alert=True)


# --- Фото и другие вложения ------------------------------------------------

@dp.message(F.photo)
@dp.message(F.document)
async def on_photo(message: Message) -> None:
    await message.answer(
        "Я умею общаться только текстом — напишите вопрос сообщением.",
        reply_markup=main_menu(),
    )


# --- Обычные сообщения = вопросы к нейросети --------------------------------

@dp.message(F.text)
async def on_text(message: Message, bot: Bot) -> None:
    assert message.from_user is not None
    text = (message.text or "").strip()
    if text.startswith("/"):
        await message.answer("Не знаю такой команды. /menu — показать меню.")
        return

    # Сообщение с кодом купона (GIFT-XXXX-XXXX) — активируем подписку, а не шлём нейросети
    coupon_code = text.upper()
    if coupon_code in _coupons or COUPON_RE.fullmatch(coupon_code):
        _, reply = redeem_coupon(coupon_code, message.from_user.id)
        await message.answer(reply)
        return

    st = state_of(message.from_user.id)
    ensure_day(st)
    plan = effective_plan(st)
    if plan.daily_limit is not None and st.used_today >= plan.daily_limit:
        await message.answer(limit_text(plan), reply_markup=await sub_menu(bot, message.from_user.id))
        return

    # Если выбранная модель стала недоступна (истекла подписка и т.п.) — переключаем на доступную
    if not model_allowed(st, st.model):
        old_model = st.model
        need = PLANS[MODEL_MIN_PLAN.get(old_model, "free")]
        st.model = accessible_model(st)
        save_states()
        await message.answer(
            f"🔒 Модель <code>{html.escape(old_model)}</code> доступна на тарифе "
            f"{need.emoji} <b>{need.title}</b>. Переключил на "
            f"<code>{html.escape(st.model)}</code> — сменить можно в «{BTN_MODEL}»."
        )

    system_prompt = ROLES[st.role][1]
    messages = [
        {"role": "system", "content": system_prompt},
        *st.history,
        {"role": "user", "content": text},
    ]

    await bot.send_chat_action(message.chat.id, "typing")
    try:
        answer = await ask_llm(messages, st.model)
    except Exception as exc:
        log.exception("Ошибка запроса к нейросети")
        reason = str(exc)
        if any(code in reason for code in ("402", "429", "503", "SERVICE_UNAVAILABLE", "FREE_LIMIT")):
            await message.answer(
                "😔 Бесплатный провайдер нейросети сейчас перегружен или упёрся в лимит. "
                "Попробуйте ещё раз через минуту."
            )
        else:
            await message.answer("😔 Нейросеть сейчас не ответила. Попробуйте ещё раз чуть позже.")
        return

    st.history.append({"role": "user", "content": text})
    st.history.append({"role": "assistant", "content": answer})
    if len(st.history) > MAX_HISTORY:
        st.history = st.history[-MAX_HISTORY:]
    st.used_today += 1
    st.asked += 1
    save_states()

    for chunk in split_text(answer):
        await message.answer(html.escape(chunk))


async def _auto_stop(seconds: int) -> None:
    """Штатно останавливает polling через заданное время (для GitHub Actions)."""
    await asyncio.sleep(seconds)
    log.info("Истекло время работы (%s с) — штатная остановка polling", seconds)
    await dp.stop_polling()


async def main() -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN не задан — заполните .env")
    bot = Bot(
        token=TELEGRAM_BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    await refresh_models_from_provider()
    log.info("Бот запущен")
    runner: web.AppRunner | None = None
    try:
        runner = await start_web(bot)
    except Exception:
        log.exception("Не удалось поднять веб-сервер на %s:%s", WEB_HOST, WEB_PORT)
    reminder_task = asyncio.create_task(reminder_worker(bot))
    stop_task: asyncio.Task | None = None
    if BOT_MAX_RUNTIME_SECONDS > 0:
        stop_task = asyncio.create_task(_auto_stop(BOT_MAX_RUNTIME_SECONDS))
    try:
        await dp.start_polling(bot)
    finally:
        if stop_task is not None:
            stop_task.cancel()
        reminder_task.cancel()
        if runner is not None:
            await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
