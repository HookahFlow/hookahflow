"""
Hookah Menu API — один бэкенд на все заведения.

Гость сканирует QR -> /?v=<slug>&t=<стол> -> фронт дергает публичные эндпоинты.
Заведение заходит в админку своим ключом (заголовок X-API-Key) и правит свою базу.
"""
import os
import json
import secrets
import threading
import urllib.parse
import urllib.request
import datetime as dt
from typing import Optional, List, Literal

from fastapi import FastAPI, HTTPException, Header, Query, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, insert, update, delete, and_

from .db import (
    engine, init_db, venues, brands, flavors, mixes, extras, orders, calls, addons,
)
from .seed import seed_demo

API_PREFIX = "/api/v1"
ROOT_KEY = os.getenv("ROOT_KEY", "root-key-change-me")
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()]

CATEGORIES = [
    {"code": "fruity",   "label": "Фруктовый",  "emoji": "🍑"},
    {"code": "berry",    "label": "Ягодный",    "emoji": "🫐"},
    {"code": "citrus",   "label": "Цитрус",     "emoji": "🍋"},
    {"code": "tropical", "label": "Тропик",     "emoji": "🥭"},
    {"code": "dessert",  "label": "Десерт",     "emoji": "🍮"},
    {"code": "mint",     "label": "Свежесть",   "emoji": "❄️"},
    {"code": "sour",     "label": "Кислый",     "emoji": "🍏"},
    {"code": "spicy",    "label": "Пряный",     "emoji": "🌶"},
    {"code": "tea",      "label": "Чайный",     "emoji": "🍵"},
    {"code": "floral",   "label": "Цветочный",  "emoji": "🌸"},
]

ORDER_STATUSES = ["new", "accepted", "preparing", "served", "closed", "canceled"]

app = FastAPI(title="Hookah Menu API", version="1.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS if ALLOWED_ORIGINS != ["*"] else ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
# JSON меню на 40+ вкусов/миксов заметно жмётся — важно на мобильном интернете гостя.
app.add_middleware(GZipMiddleware, minimum_size=512)

_booted = False


def boot():
    global _booted
    if _booted:
        return
    init_db()
    if os.getenv("SEED_DEMO", "1") == "1":
        try:
            seed_demo()
        except Exception:
            pass
    _booted = True


@app.on_event("startup")
def _startup():
    boot()


# ---------------------------------------------------------------- helpers

def row_to_dict(row):
    return dict(row._mapping) if row is not None else None


def iso(v):
    """В SQLite зона теряется, а в базе всё в UTC — возвращаем время явно как UTC,
    иначе браузер гостя посчитает его локальным и таймер углей уедет на часы."""
    if isinstance(v, dt.datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=dt.timezone.utc)
        return v.isoformat()
    return v


def clean(d: dict) -> dict:
    return {k: iso(v) for k, v in d.items()}


def brand_swaps(br: Optional[dict]) -> int:
    """Сколько замен чаши реально входит в кальян на этой линейке.
    Галочка «имеется замена» выключена -> замен нет, сколько бы ни было записано числом."""
    if not br:
        return 1
    if not br.get("has_swaps", True):
        return 0
    return max(0, int(br.get("included_swaps") or 0))


def brand_solo_price(br: Optional[dict]) -> float:
    """Цена «покурить без замены» — за одну чашу. 0 = линейка такого не предлагает.
    Без галочки «имеется замена» вариант не нужен: там и так одна чаша по обычной цене."""
    if not br or not br.get("has_swaps", True):
        return 0.0
    return max(0.0, float(br.get("solo_price") or 0))


def bowls_total(included_swaps: int, extra_swaps: int = 0) -> int:
    """Всего чаш = первая + замены."""
    return 1 + max(0, int(included_swaps or 0)) + max(0, int(extra_swaps or 0))


def brand_bowl_minutes(br: Optional[dict], v: dict) -> int:
    """Сколько живёт одна чаша на этой линейке. 0 у бренда = берём настройку заведения."""
    default = int(v.get("bowl_minutes") or 60)
    if not br:
        return default
    return int(br.get("bowl_minutes") or 0) or default


def price_for_bowls(line: dict, swap_price: float, bowls: int):
    """Цена позиции за нужное количество чаш. Считаем два пути и берём тот, что дешевле
    для гостя: «одна чаша + докупленные» против «полный кальян + сверх пакета»."""
    bowls = max(1, int(bowls))
    full = float(line.get("full_price") or 0)
    pack_swaps = max(0, int(line.get("pack_swaps") or 0))
    pack_bowls = 1 + pack_swaps
    by_pack = full + max(0, bowls - pack_bowls) * swap_price
    solo_price = float(line.get("solo_price") or 0)
    if line.get("solo") and solo_price > 0:
        by_solo = solo_price + (bowls - 1) * swap_price
        if by_solo < by_pack:
            return {"price": by_solo, "included_swaps": 0, "extra_swaps": bowls - 1,
                    "bowls": bowls, "price_mode": "solo"}
    return {"price": by_pack, "included_swaps": pack_swaps,
            "extra_swaps": max(0, bowls - pack_bowls), "bowls": bowls, "price_mode": "full"}


# ---------------------------------------------------------------- телеграм

TG_API = "https://api.telegram.org/bot{token}/{method}"


def tg_call(token: str, method: str, params: dict, timeout: float = 6.0):
    """Тонкая обёртка над Bot API. Без зависимостей — обычный urllib."""
    url = TG_API.format(token=token.strip(), method=method)
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=timeout) as r:
        return json.loads(r.read().decode())


def tg_send(token: str, chat_id: str, text: str):
    return tg_call(token, "sendMessage", {"chat_id": chat_id, "text": text,
                                          "disable_web_page_preview": "true"})


def tg_send_async(token: str, chat_id: str, text: str):
    """Шлём в фоне: админка не должна ждать телеграм."""
    def _run():
        try:
            tg_send(token, chat_id, text)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()


def check_notifications(v: dict):
    """Смотрим поданные заказы и пишем кальянщику заранее — про то, что включено
    в настройках. Выключен таймер углей — про угли молчим, и наоборот."""
    token = (v.get("telegram_token") or "").strip()
    chat = (v.get("telegram_chat_id") or "").strip()
    coal_on = bool(v.get("coal_timer_enabled", True))
    bowl_on = bool(v.get("bowl_timer_enabled", True))
    if not token or not chat or not (coal_on or bowl_on):
        return

    before = max(0, int(v.get("notify_before") or 10)) * 60000
    coal_ms = int(v.get("coal_minutes") or 50) * 60000
    now = dt.datetime.now(dt.timezone.utc)

    with engine.begin() as conn:
        rows = conn.execute(select(orders).where(and_(
            orders.c.venue_id == v["id"], orders.c.status == "served"))).all()
        for row in rows:
            o = dict(row._mapping)
            its = list(o.get("items") or [])
            changed = False
            for it in its:
                if it.get("type") not in ("mix", "custom") or not it.get("bowl_started_at"):
                    continue
                try:
                    started = dt.datetime.fromisoformat(it["bowl_started_at"])
                except ValueError:
                    continue
                if started.tzinfo is None:
                    started = started.replace(tzinfo=dt.timezone.utc)
                elapsed = (now - started).total_seconds() * 1000
                served = int(it.get("bowls_served") or 1)
                paid = int(it.get("bowls") or 1) * int(it.get("qty") or 1)
                head = "Стол " + str(o.get("table_no")) + " · " + str(it.get("name") or "кальян")
                mins = max(1, int(v.get("notify_before") or 10))

                if coal_on and elapsed >= coal_ms - before and it.get("coal_notified") != served:
                    tg_send_async(token, chat, head + " — через " + str(mins) +
                                  " мин менять угли (чаша " + str(served) + " из " + str(paid) + ")")
                    it["coal_notified"] = served
                    changed = True

                bowl_ms = int(it.get("bowl_minutes") or v.get("bowl_minutes") or 60) * 60000
                if bowl_on and elapsed >= bowl_ms - before and it.get("bowl_notified") != served:
                    tail = ("последняя оплаченная чаша" if served >= paid
                            else "осталось " + str(paid - served))
                    tg_send_async(token, chat, head + " — через " + str(mins) +
                                  " мин менять чашу (" + str(served) + " из " + str(paid) +
                                  ", " + tail + ")")
                    it["bowl_notified"] = served
                    changed = True
            if changed:
                conn.execute(update(orders).where(orders.c.id == o["id"]).values(items=its))


def get_venue_by_slug(slug: str):
    with engine.connect() as conn:
        row = conn.execute(select(venues).where(venues.c.slug == slug)).first()
    if not row:
        raise HTTPException(404, "Заведение не найдено")
    v = clean(row_to_dict(row))
    if not v["is_active"]:
        raise HTTPException(403, "Заведение временно отключено")
    return v


def public_venue(v: dict) -> dict:
    out = {k: v[k] for k in (
        "id", "slug", "name", "tagline", "address", "phone", "work_hours",
        "currency", "accent", "accent_2", "logo_url", "tables_count", "base_price",
        "accepts_orders", "swaps_enabled", "swap_price", "max_extra_swaps",
        "coal_timer_enabled", "coal_minutes", "bowl_timer_enabled", "bowl_minutes",
    )}
    return out


def admin_venue(x_api_key: Optional[str] = Header(None, alias="X-API-Key")):
    """Определяем заведение по его ключу."""
    if not x_api_key:
        raise HTTPException(401, "Нужен ключ заведения")
    with engine.connect() as conn:
        row = conn.execute(select(venues).where(venues.c.api_key == x_api_key)).first()
    if not row:
        raise HTTPException(401, "Неверный ключ")
    return clean(row_to_dict(row))


def require_root(x_root_key: Optional[str] = Header(None, alias="X-Root-Key")):
    if x_root_key != ROOT_KEY:
        raise HTTPException(401, "Неверный root-ключ")
    return True


# ---------------------------------------------------------------- схемы

class OrderItemIn(BaseModel):
    type: Literal["mix", "custom", "extra"]
    ref_id: Optional[int] = None          # id микса или допа
    flavor_ids: List[int] = Field(default_factory=list)  # для custom
    qty: int = 1
    extra_swaps: int = 0                  # дополнительные чаши сверх выбранного варианта
    solo: bool = False                    # «одна чаша без замен» по цене solo_price
    note: str = ""


class OrderIn(BaseModel):
    table_no: str
    items: List[OrderItemIn]
    guest_name: str = ""
    guest_note: str = ""


class CallIn(BaseModel):
    table_no: str
    reason: Literal["waiter", "coal", "bowl", "water", "bill"] = "waiter"


class BrandIn(BaseModel):
    name: str
    country: str = ""
    price: float = 0.0            # цена кальяна на этом табаке, 0 = базовая цена заведения
    has_swaps: bool = True        # галочка «имеется замена»
    solo_price: float = 0.0       # цена одной чаши без замен, 0 = вариант не предлагается
    bowl_minutes: int = 0         # сколько живёт чаша на этой линейке, 0 = как в заведении
    included_swaps: int = 1
    strength: int = 3
    is_premium: bool = False
    sort: int = 100


class FlavorIn(BaseModel):
    name: str
    brand_id: Optional[int] = None
    strength: int = 3
    tags: List[str] = Field(default_factory=list)
    description: str = ""
    price: float = 0.0
    is_available: bool = True
    is_hit: bool = False
    sort: int = 100


class MixIn(BaseModel):
    name: str
    category: str = "fruity"
    description: str = ""
    strength: int = 3
    price: float = 0.0
    flavor_ids: List[int] = Field(default_factory=list)
    included_swaps: int = -1       # -1 = взять у табака
    is_signature: bool = False
    is_available: bool = True
    sort: int = 100


class ExtraIn(BaseModel):
    name: str
    description: str = ""
    price: float = 0.0
    is_available: bool = True
    sort: int = 100


class VenueIn(BaseModel):
    name: Optional[str] = None
    tagline: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    work_hours: Optional[str] = None
    currency: Optional[str] = None
    accent: Optional[str] = None
    accent_2: Optional[str] = None
    logo_url: Optional[str] = None
    tables_count: Optional[int] = None
    base_price: Optional[float] = None
    accepts_orders: Optional[bool] = None
    swaps_enabled: Optional[bool] = None
    swap_price: Optional[float] = None
    max_extra_swaps: Optional[int] = None
    coal_timer_enabled: Optional[bool] = None
    coal_minutes: Optional[int] = None
    bowl_timer_enabled: Optional[bool] = None
    bowl_minutes: Optional[int] = None
    telegram_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    notify_before: Optional[int] = None


class VenueCreate(BaseModel):
    slug: str
    name: str
    tagline: str = ""
    tables_count: int = 20
    base_price: float = 7000.0
    currency: str = "₸"
    accent: str = "#D8B25A"
    accent_2: str = "#C2703F"
    seed_demo_menu: bool = False


class BowlIn(BaseModel):
    index: int = 0                 # какой кальян в заказе поменяли


class AddonIn(BaseModel):
    item_index: int = 0
    count: int = 1                 # сколько чаш просит гость сверху


class AddonStatusIn(BaseModel):
    status: Literal["accepted", "declined"]


class StatusIn(BaseModel):
    status: Literal["new", "accepted", "preparing", "served", "closed", "canceled"]


# ---------------------------------------------------------------- публичное API

@app.get("/api/health")
def health():
    boot()
    return {"ok": True, "time": dt.datetime.now(dt.timezone.utc).isoformat()}


@app.get(API_PREFIX + "/categories")
def get_categories():
    return {"categories": CATEGORIES}


@app.get(API_PREFIX + "/venues/{slug}")
def venue_info(slug: str):
    boot()
    return public_venue(get_venue_by_slug(slug))


def compute_line(v, flavor_rows, own_price=None, own_swaps=None):
    """Цену задаёт самая дорогая табачная линейка в составе.
    Она же определяет, сколько замен чаши входит в кальян.
    Микс может переопределить и цену, и количество замен."""
    base = float(v["base_price"] or 0)
    price_brand = ""
    brand_price = base
    included = 1
    solo_price = 0.0
    bowl_minutes = int(v.get("bowl_minutes") or 60)
    if flavor_rows:
        best = None
        for fl in flavor_rows:
            p = float(fl.get("brand_price") or 0) or base
            if best is None or p > best[0]:
                sw = fl.get("included_swaps")
                best = (p, fl.get("brand") or "", 1 if sw is None else max(0, int(sw)),
                        float(fl.get("solo_price") or 0), int(fl.get("bowl_minutes") or 0))
        brand_price, price_brand, included, solo_price, bowl_minutes = best
    surcharge = sum(float(fl.get("price") or 0) for fl in flavor_rows)
    price = float(own_price) if own_price else brand_price + surcharge
    if own_swaps is not None and own_swaps >= 0:
        included = int(own_swaps)
    return {"price": price, "included_swaps": included, "price_brand": price_brand,
            "brand_price": brand_price, "surcharge": surcharge,
            "solo_price": solo_price,          # твёрдая цена одной чаши, надбавки не считаем
            "bowl_minutes": bowl_minutes or int(v.get("bowl_minutes") or 60),
            "bowls": bowls_total(included)}


# Меню — самый горячий публичный эндпоинт: его дёргает КАЖДЫЙ гость при скане QR,
# а меняется оно редко (только когда заведение правит вкусы/миксы в админке).
# Держим короткий in-memory кэш на инстанс + инвалидируем сразу при любой правке
# в /admin/{brands|flavors|mixes|extras} и /admin/venue. TTL — страховка на случай,
# если запрос на запись прилетел на другой serverless-инстанс.
_MENU_CACHE: dict = {}
_MENU_CACHE_TTL = 15.0  # секунд


def invalidate_menu_cache(venue_id: int):
    for key in [k for k in _MENU_CACHE if k[0] == venue_id]:
        _MENU_CACHE.pop(key, None)


@app.get(API_PREFIX + "/venues/{slug}/menu")
def venue_menu(slug: str, all: bool = Query(False, description="показать и скрытые позиции")):
    """Полное меню заведения — то, что рисует гостю фронт."""
    import time
    boot()
    v = get_venue_by_slug(slug)
    vid = v["id"]

    cache_key = (vid, all)
    cached = _MENU_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < _MENU_CACHE_TTL:
        return Response(content=cached[1], media_type="application/json",
                        headers={"Cache-Control": "public, max-age=10", "X-Cache": "HIT"})

    with engine.connect() as conn:
        b = [clean(row_to_dict(r)) for r in conn.execute(
            select(brands).where(brands.c.venue_id == vid).order_by(brands.c.sort, brands.c.name))]
        f_q = select(flavors).where(flavors.c.venue_id == vid)
        if not all:
            f_q = f_q.where(flavors.c.is_available == True)  # noqa: E712
        f = [clean(row_to_dict(r)) for r in conn.execute(f_q.order_by(flavors.c.sort, flavors.c.name))]
        m_q = select(mixes).where(mixes.c.venue_id == vid)
        if not all:
            m_q = m_q.where(mixes.c.is_available == True)  # noqa: E712
        m = [clean(row_to_dict(r)) for r in conn.execute(m_q.order_by(mixes.c.sort, mixes.c.name))]
        e_q = select(extras).where(extras.c.venue_id == vid)
        if not all:
            e_q = e_q.where(extras.c.is_available == True)  # noqa: E712
        e = [clean(row_to_dict(r)) for r in conn.execute(e_q.order_by(extras.c.sort, extras.c.name))]

    for br in b:
        br["has_swaps"] = bool(br.get("has_swaps", True))
        br["included_swaps"] = brand_swaps(br)
        br["solo_price"] = brand_solo_price(br)
        br["bowl_minutes"] = brand_bowl_minutes(br, v)
        br["bowls"] = bowls_total(br["included_swaps"])

    brand_by_id = {x["id"]: x for x in b}
    for fl in f:
        br = brand_by_id.get(fl["brand_id"])
        fl["brand"] = br["name"] if br else ""
        fl["brand_price"] = (br["price"] if br and br["price"] else v["base_price"])
        fl["included_swaps"] = brand_swaps(br)
        fl["has_swaps"] = bool(br["has_swaps"]) if br else True
        fl["solo_price"] = brand_solo_price(br)
        fl["bowl_minutes"] = brand_bowl_minutes(br, v)
        fl["is_premium"] = bool(br["is_premium"]) if br else False
        fl["tags"] = fl.get("tags") or []
    flavor_by_id = {x["id"]: x for x in f}

    for mx in m:
        ids = [i for i in (mx.get("flavor_ids") or []) if i in flavor_by_id]
        mx["flavors"] = [
            {"id": i, "name": flavor_by_id[i]["name"], "brand": flavor_by_id[i]["brand"]}
            for i in ids
        ]
        pr = compute_line(v, [flavor_by_id[i] for i in ids],
                          own_price=mx.get("price"), own_swaps=mx.get("included_swaps"))
        mx["computed_price"] = pr["price"]
        mx["included_swaps"] = pr["included_swaps"]
        mx["solo_price"] = pr["solo_price"]
        mx["bowls"] = pr["bowls"]
        mx["price_brand"] = pr["price_brand"]

    payload = {
        "venue": public_venue(v),
        "categories": CATEGORIES,
        "brands": b,
        "flavors": f,
        "mixes": m,
        "extras": e,
    }
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    _MENU_CACHE[cache_key] = (time.monotonic(), body)
    return Response(content=body, media_type="application/json",
                    headers={"Cache-Control": "public, max-age=10", "X-Cache": "MISS"})


def price_items(v: dict, items: List[OrderItemIn]):
    """Считаем цену на сервере — фронту доверять нельзя."""
    vid = v["id"]
    base = float(v["base_price"] or 0)
    with engine.connect() as conn:
        br_rows = {r._mapping["id"]: dict(r._mapping) for r in conn.execute(
            select(brands).where(brands.c.venue_id == vid))}
        fl_rows = {r._mapping["id"]: dict(r._mapping) for r in conn.execute(
            select(flavors).where(flavors.c.venue_id == vid))}
        mx_rows = {r._mapping["id"]: dict(r._mapping) for r in conn.execute(
            select(mixes).where(mixes.c.venue_id == vid))}
        ex_rows = {r._mapping["id"]: dict(r._mapping) for r in conn.execute(
            select(extras).where(extras.c.venue_id == vid))}

    for fl in fl_rows.values():
        br = br_rows.get(fl["brand_id"])
        fl["brand"] = br["name"] if br else ""
        fl["brand_price"] = float(br["price"]) if (br and br["price"]) else base
        fl["included_swaps"] = brand_swaps(br)
        fl["solo_price"] = brand_solo_price(br)
        fl["bowl_minutes"] = brand_bowl_minutes(br, v)

    swaps_on = bool(v.get("swaps_enabled"))
    swap_price = float(v.get("swap_price") or 0)
    max_extra = int(v.get("max_extra_swaps") or 0)

    result, total = [], 0.0
    for it in items:
        qty = max(1, min(int(it.qty or 1), 20))
        extra = 0
        if it.type in ("mix", "custom") and swaps_on and swap_price >= 0:
            extra = max(0, min(int(it.extra_swaps or 0), max_extra))

        if it.type == "mix":
            mx = mx_rows.get(it.ref_id)
            if not mx or not mx["is_available"]:
                raise HTTPException(400, "Микс недоступен")
            chosen = [fl_rows[i] for i in (mx.get("flavor_ids") or []) if i in fl_rows]
            pr = compute_line(v, chosen, own_price=mx["price"], own_swaps=mx.get("included_swaps"))
            line = {
                "type": "mix", "ref_id": mx["id"], "name": mx["name"],
                "strength": mx["strength"], "category": mx["category"],
                "flavors": [c["name"] for c in chosen],
            }
        elif it.type == "custom":
            chosen = [fl_rows[i] for i in it.flavor_ids if i in fl_rows and fl_rows[i]["is_available"]]
            if not chosen:
                raise HTTPException(400, "Не выбраны вкусы")
            if len(chosen) > 4:
                raise HTTPException(400, "Максимум 4 вкуса в одном кальяне")
            pr = compute_line(v, chosen)
            line = {
                "type": "custom", "ref_id": None,
                "name": " + ".join(c["name"] for c in chosen),
                "strength": round(sum(c["strength"] for c in chosen) / len(chosen)),
                "category": None,
                "flavors": [c["name"] for c in chosen],
            }
        else:
            ex = ex_rows.get(it.ref_id)
            if not ex or not ex["is_available"]:
                raise HTTPException(400, "Дополнение недоступно")
            pr = {"price": float(ex["price"]), "included_swaps": 0, "price_brand": "",
                  "solo_price": 0.0, "bowls": 0}
            line = {
                "type": "extra", "ref_id": ex["id"], "name": ex["name"],
                "strength": None, "category": None, "flavors": [],
            }

        pack_swaps = int(pr["included_swaps"])
        solo_price = float(pr.get("solo_price") or 0)
        solo = bool(it.solo) and it.type in ("mix", "custom") and solo_price > 0

        if it.type == "extra":
            line.update({"qty": qty, "price": pr["price"], "note": it.note[:200],
                         "included_swaps": 0, "extra_swaps": 0, "bowls": 0,
                         "price_mode": "", "swap_price": 0, "price_brand": ""})
        else:
            # всё, что нужно, чтобы потом пересчитать позицию при дозаказе чаш
            line.update({
                "full_price": pr["price"],
                "solo_price": solo_price,
                "pack_swaps": pack_swaps,
                "solo": solo,
                "bowl_minutes": int(pr.get("bowl_minutes") or 60),
                "bowls_served": 0,          # сколько чаш уже подали (ставим 1 при «Подан»)
                "bowl_started_at": None,    # когда началась текущая чаша
            })
            want = (1 if solo else bowls_total(pack_swaps)) + extra
            calc = price_for_bowls(line, swap_price, want)
            line.update({
                "qty": qty,
                "note": it.note[:200],
                "price": calc["price"],
                "included_swaps": calc["included_swaps"],
                "extra_swaps": calc["extra_swaps"],
                "bowls": calc["bowls"],
                "price_mode": calc["price_mode"],
                "swap_price": swap_price if calc["extra_swaps"] else 0,
                "price_brand": pr.get("price_brand", ""),
            })
        line["sum"] = line["price"] * qty
        total += line["sum"]
        result.append(line)
    return result, total


@app.post(API_PREFIX + "/venues/{slug}/orders")
def create_order(slug: str, payload: OrderIn):
    boot()
    v = get_venue_by_slug(slug)
    if not v["accepts_orders"]:
        raise HTTPException(423, "Заведение сейчас не принимает заказы")
    if not payload.items:
        raise HTTPException(400, "Пустой заказ")
    if len(payload.items) > 20:
        raise HTTPException(400, "Слишком много позиций")
    lines, total = price_items(v, payload.items)
    token = secrets.token_urlsafe(9)
    with engine.begin() as conn:
        oid = conn.execute(insert(orders).values(
            venue_id=v["id"], table_no=str(payload.table_no)[:16], token=token,
            items=lines, guest_name=payload.guest_name[:80], guest_note=payload.guest_note[:400],
            total=total, status="new",
        )).inserted_primary_key[0]
    return {"id": oid, "token": token, "status": "new", "total": total,
            "currency": v["currency"], "items": lines}


@app.get(API_PREFIX + "/orders/{token}")
def order_status(token: str):
    """Гостевой экран статуса опрашивается раз в 8с (см. фронт) — держим это
    в одном соединении/round-trip'е, а не в трёх подряд."""
    boot()
    with engine.connect() as conn:
        row = conn.execute(select(orders).where(orders.c.token == token)).first()
        if not row:
            raise HTTPException(404, "Заказ не найден")
        o = clean(row_to_dict(row))
        vid = o.pop("venue_id", None)
        vrow = conn.execute(select(venues).where(venues.c.id == vid)).first()
        addon_rows = conn.execute(
            select(addons).where(addons.c.order_id == o["id"]).order_by(addons.c.id)).all()
    v = row_to_dict(vrow) or {}
    o["currency"] = v.get("currency") or "₸"
    o["coal_timer_enabled"] = bool(v.get("coal_timer_enabled", True))
    o["coal_minutes"] = int(v.get("coal_minutes") or 50)
    o["bowl_timer_enabled"] = bool(v.get("bowl_timer_enabled", True))
    o["bowl_minutes"] = int(v.get("bowl_minutes") or 60)
    o["swaps_enabled"] = bool(v.get("swaps_enabled", True))
    o["swap_price"] = float(v.get("swap_price") or 0)
    o["max_extra_swaps"] = int(v.get("max_extra_swaps") or 0)
    o["addons"] = [clean(row_to_dict(r)) for r in addon_rows]
    for a in o["addons"]:
        a.pop("venue_id", None)
    return o


ACTIVE_STATUSES = ("new", "accepted", "preparing", "served")


def _order_by_token(token: str):
    with engine.connect() as conn:
        row = conn.execute(select(orders).where(orders.c.token == token)).first()
        if not row:
            raise HTTPException(404, "Заказ не найден")
        o = dict(row._mapping)
        vrow = conn.execute(select(venues).where(venues.c.id == o["venue_id"])).first()
    return o, (row_to_dict(vrow) or {})


@app.post(API_PREFIX + "/orders/{token}/addons")
def request_addon(token: str, payload: AddonIn):
    """Гость прямо во время сеанса просит ещё чаш. Это заявка — счёт вырастет
    только после того, как кальянщик её подтвердит."""
    boot()
    o, v = _order_by_token(token)
    if o["status"] not in ACTIVE_STATUSES:
        raise HTTPException(409, "Заказ уже закрыт")
    if not v.get("swaps_enabled"):
        raise HTTPException(409, "Замены сейчас не предлагаются")
    its = list(o["items"] or [])
    if payload.item_index < 0 or payload.item_index >= len(its):
        raise HTTPException(400, "Нет такой позиции")
    line = its[payload.item_index]
    if line.get("type") not in ("mix", "custom"):
        raise HTTPException(400, "Это не кальян")
    max_extra = int(v.get("max_extra_swaps") or 0)
    count = max(1, min(int(payload.count or 1), max_extra or 1))
    swap_price = float(v.get("swap_price") or 0)
    qty = int(line.get("qty") or 1)
    calc = price_for_bowls(line, swap_price, int(line.get("bowls") or 1) + count)
    delta = (calc["price"] - float(line.get("price") or 0)) * qty
    with engine.begin() as conn:
        pending = conn.execute(select(addons).where(and_(
            addons.c.order_id == o["id"], addons.c.item_index == payload.item_index,
            addons.c.status == "new"))).first()
        if pending:
            raise HTTPException(409, "Заявка уже отправлена — кальянщик её видит")
        aid = conn.execute(insert(addons).values(
            venue_id=o["venue_id"], order_id=o["id"], item_index=payload.item_index,
            count=count, price=delta, status="new",
        )).inserted_primary_key[0]
    return {"id": aid, "count": count, "price": delta, "status": "new",
            "bowls": calc["bowls"], "price_mode": calc["price_mode"]}


@app.get(API_PREFIX + "/venues/{slug}/qr.svg")
def qr_svg(slug: str, table: str = "1", base: str = ""):
    """QR-код столика в SVG. base — адрес страницы меню, например https://user.github.io/menu/index.html"""
    boot()
    v = get_venue_by_slug(slug)
    if not base.startswith("http://") and not base.startswith("https://"):
        raise HTTPException(400, "base должен быть полным http(s)-адресом страницы меню")
    if len(base) > 300:
        raise HTTPException(400, "Слишком длинный адрес")
    url = f"{base}?v={v['slug']}&t={table}"
    try:
        import io
        import qrcode
        import qrcode.image.svg
    except ImportError:
        raise HTTPException(500, "На сервере не установлен пакет qrcode")
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=2)
    q.add_data(url)
    q.make(fit=True)
    buf = io.BytesIO()
    q.make_image(image_factory=qrcode.image.svg.SvgPathImage).save(buf)
    return Response(
        content=buf.getvalue(),
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.post(API_PREFIX + "/venues/{slug}/calls")
def call_staff(slug: str, payload: CallIn):
    boot()
    v = get_venue_by_slug(slug)
    with engine.begin() as conn:
        cid = conn.execute(insert(calls).values(
            venue_id=v["id"], table_no=str(payload.table_no)[:16],
            reason=payload.reason, status="new",
        )).inserted_primary_key[0]
    return {"id": cid, "ok": True}


# ---------------------------------------------------------------- админское API

@app.get(API_PREFIX + "/admin/me")
def admin_me(v=Depends(admin_venue)):
    out = clean(v)
    return out


@app.patch(API_PREFIX + "/admin/venue")
def admin_update_venue(payload: VenueIn, v=Depends(admin_venue)):
    data = {k: val for k, val in payload.model_dump().items() if val is not None}
    if data:
        with engine.begin() as conn:
            conn.execute(update(venues).where(venues.c.id == v["id"]).values(**data))
        invalidate_menu_cache(v["id"])
    with engine.connect() as conn:
        row = conn.execute(select(venues).where(venues.c.id == v["id"])).first()
    return clean(row_to_dict(row))


@app.post(API_PREFIX + "/admin/rotate-key")
def admin_rotate_key(v=Depends(admin_venue)):
    new_key = secrets.token_urlsafe(18)
    with engine.begin() as conn:
        conn.execute(update(venues).where(venues.c.id == v["id"]).values(api_key=new_key))
    return {"api_key": new_key}


def _crud(table, model, name):
    """Единый CRUD для брендов / вкусов / миксов / допов."""

    @app.get(API_PREFIX + f"/admin/{name}")
    def _list(v=Depends(admin_venue)):
        with engine.connect() as conn:
            rows = conn.execute(select(table).where(table.c.venue_id == v["id"]).order_by(table.c.id))
            return [clean(row_to_dict(r)) for r in rows]

    @app.post(API_PREFIX + f"/admin/{name}")
    def _create(payload: model, v=Depends(admin_venue)):
        with engine.begin() as conn:
            rid = conn.execute(insert(table).values(venue_id=v["id"], **payload.model_dump())).inserted_primary_key[0]
            row = conn.execute(select(table).where(table.c.id == rid)).first()
        invalidate_menu_cache(v["id"])
        return clean(row_to_dict(row))

    @app.patch(API_PREFIX + f"/admin/{name}/{{item_id}}")
    def _patch(item_id: int, payload: model, v=Depends(admin_venue)):
        with engine.begin() as conn:
            row = conn.execute(select(table).where(
                and_(table.c.id == item_id, table.c.venue_id == v["id"]))).first()
            if not row:
                raise HTTPException(404, "Не найдено")
            conn.execute(update(table).where(table.c.id == item_id).values(**payload.model_dump()))
            row = conn.execute(select(table).where(table.c.id == item_id)).first()
        invalidate_menu_cache(v["id"])
        return clean(row_to_dict(row))

    @app.delete(API_PREFIX + f"/admin/{name}/{{item_id}}")
    def _delete(item_id: int, v=Depends(admin_venue)):
        with engine.begin() as conn:
            res = conn.execute(delete(table).where(
                and_(table.c.id == item_id, table.c.venue_id == v["id"])))
            if res.rowcount == 0:
                raise HTTPException(404, "Не найдено")
        invalidate_menu_cache(v["id"])
        return {"ok": True}

    # уникальные имена, чтобы FastAPI не ругался на дубли operation_id
    for fn, suffix in ((_list, "list"), (_create, "create"), (_patch, "patch"), (_delete, "delete")):
        fn.__name__ = f"{name}_{suffix}"


_crud(brands, BrandIn, "brands")
_crud(flavors, FlavorIn, "flavors")
_crud(mixes, MixIn, "mixes")
_crud(extras, ExtraIn, "extras")


@app.get(API_PREFIX + "/admin/tick")
def admin_tick(v=Depends(admin_venue)):
    """Проверка таймеров и отправка уведомлений. Дёргается сама, пока открыта админка,
    и её же можно повесить на внешний планировщик (cron-job.org и т.п.)."""
    try:
        check_notifications(v)
    except Exception as e:  # телеграм не должен ронять админку
        return {"ok": False, "error": str(e)[:200]}
    return {"ok": True}


@app.post(API_PREFIX + "/admin/telegram/test")
def admin_tg_test(v=Depends(admin_venue)):
    token = (v.get("telegram_token") or "").strip()
    chat = (v.get("telegram_chat_id") or "").strip()
    if not token or not chat:
        raise HTTPException(400, "Сначала сохраните токен и chat id")
    try:
        tg_send(token, chat, "Проверка связи: " + str(v.get("name") or "заведение") +
                " будет присылать напоминания сюда.")
    except Exception as e:
        raise HTTPException(502, "Телеграм не принял сообщение: " + str(e)[:160])
    return {"ok": True}


@app.post(API_PREFIX + "/admin/telegram/detect")
def admin_tg_detect(v=Depends(admin_venue)):
    """Гость админки пишет боту любое сообщение, мы забираем chat id из getUpdates."""
    token = (v.get("telegram_token") or "").strip()
    if not token:
        raise HTTPException(400, "Сначала сохраните токен бота")
    try:
        r = tg_call(token, "getUpdates", {"limit": 10, "offset": -10})
    except Exception as e:
        raise HTTPException(502, "Телеграм недоступен: " + str(e)[:160])
    chat_id, title = "", ""
    for upd in reversed(r.get("result") or []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        ch = msg.get("chat") or {}
        if ch.get("id"):
            chat_id = str(ch["id"])
            title = ch.get("title") or " ".join(
                x for x in [ch.get("first_name"), ch.get("username")] if x)
            break
    if not chat_id:
        raise HTTPException(404, "Не вижу сообщений. Напишите боту «привет» и нажмите ещё раз")
    with engine.begin() as conn:
        conn.execute(update(venues).where(venues.c.id == v["id"]).values(telegram_chat_id=chat_id))
    return {"chat_id": chat_id, "title": title}


@app.get(API_PREFIX + "/admin/orders")
def admin_orders(status: Optional[str] = None, limit: int = 100, v=Depends(admin_venue)):
    q = select(orders).where(orders.c.venue_id == v["id"])
    if status:
        q = q.where(orders.c.status.in_([s.strip() for s in status.split(",")]))
    q = q.order_by(orders.c.id.desc()).limit(min(limit, 300))
    with engine.connect() as conn:
        return [clean(row_to_dict(r)) for r in conn.execute(q)]


@app.patch(API_PREFIX + "/admin/orders/{order_id}")
def admin_order_status(order_id: int, payload: StatusIn, v=Depends(admin_venue)):
    now = dt.datetime.now(dt.timezone.utc)
    with engine.begin() as conn:
        vals = {"status": payload.status, "updated_at": now}
        if payload.status == "served":
            cur = conn.execute(select(orders.c.served_at, orders.c["items"]).where(
                orders.c.id == order_id)).first()
            if cur and not cur[0]:
                vals["served_at"] = now       # от него гость считает время сеанса
                its = list(cur[1] or [])
                for it in its:                # первая чаша пошла
                    if it.get("type") in ("mix", "custom"):
                        it["bowls_served"] = max(1, int(it.get("bowls_served") or 0))
                        it["bowl_started_at"] = iso(now)
                vals["items"] = its
        res = conn.execute(update(orders).where(
            and_(orders.c.id == order_id, orders.c.venue_id == v["id"])
        ).values(**vals))
        if res.rowcount == 0:
            raise HTTPException(404, "Заказ не найден")
        row = conn.execute(select(orders).where(orders.c.id == order_id)).first()
    return clean(row_to_dict(row))


@app.patch(API_PREFIX + "/admin/orders/{order_id}/bowl")
def admin_order_bowl(order_id: int, payload: BowlIn, v=Depends(admin_venue)):
    """Кальянщик отметил, что поменял чашу: счётчик +1, время текущей чаши — сначала."""
    now = dt.datetime.now(dt.timezone.utc)
    with engine.begin() as conn:
        row = conn.execute(select(orders).where(
            and_(orders.c.id == order_id, orders.c.venue_id == v["id"]))).first()
        if not row:
            raise HTTPException(404, "Заказ не найден")
        its = list(row._mapping["items"] or [])
        if payload.index < 0 or payload.index >= len(its):
            raise HTTPException(400, "Нет такой позиции")
        it = its[payload.index]
        if it.get("type") not in ("mix", "custom"):
            raise HTTPException(400, "Это не кальян")
        served = int(it.get("bowls_served") or 0)
        paid = int(it.get("bowls") or 1) * int(it.get("qty") or 1)
        if served >= paid:
            raise HTTPException(409, "Все оплаченные чаши уже поданы — сначала дозаказ")
        it["bowls_served"] = served + 1
        it["bowl_started_at"] = iso(now)
        conn.execute(update(orders).where(orders.c.id == order_id).values(
            items=its, updated_at=now))
        row = conn.execute(select(orders).where(orders.c.id == order_id)).first()
    return clean(row_to_dict(row))


@app.get(API_PREFIX + "/admin/calls")
def admin_calls(status: Optional[str] = "new", v=Depends(admin_venue)):
    q = select(calls).where(calls.c.venue_id == v["id"])
    if status:
        q = q.where(calls.c.status == status)
    with engine.connect() as conn:
        return [clean(row_to_dict(r)) for r in conn.execute(q.order_by(calls.c.id.desc()).limit(100))]


@app.patch(API_PREFIX + "/admin/calls/{call_id}")
def admin_call_done(call_id: int, v=Depends(admin_venue)):
    with engine.begin() as conn:
        conn.execute(update(calls).where(
            and_(calls.c.id == call_id, calls.c.venue_id == v["id"])).values(status="done"))
    return {"ok": True}


@app.get(API_PREFIX + "/admin/addons")
def admin_addons(status: Optional[str] = "new", v=Depends(admin_venue)):
    """Заявки гостей на дополнительные чаши."""
    q = select(addons).where(addons.c.venue_id == v["id"])
    if status:
        q = q.where(addons.c.status.in_([x.strip() for x in status.split(",")]))
    with engine.connect() as conn:
        rows = [clean(row_to_dict(r)) for r in conn.execute(q.order_by(addons.c.id.desc()).limit(100))]
        by_order = {}
        for r in rows:
            if r["order_id"] not in by_order:
                orow = conn.execute(select(orders).where(orders.c.id == r["order_id"])).first()
                by_order[r["order_id"]] = row_to_dict(orow) or {}
            o = by_order[r["order_id"]]
            its = o.get("items") or []
            line = its[r["item_index"]] if 0 <= r["item_index"] < len(its) else {}
            r["table_no"] = o.get("table_no", "")
            r["order_status"] = o.get("status", "")
            r["item_name"] = line.get("name", "")
            r["bowls"] = line.get("bowls", 0)
    return rows


@app.patch(API_PREFIX + "/admin/addons/{addon_id}")
def admin_addon_status(addon_id: int, payload: AddonStatusIn, v=Depends(admin_venue)):
    """Подтверждение заявки дописывает чаши в заказ и пересчитывает сумму."""
    now = dt.datetime.now(dt.timezone.utc)
    swap_price = float(v.get("swap_price") or 0)
    with engine.begin() as conn:
        arow = conn.execute(select(addons).where(and_(
            addons.c.id == addon_id, addons.c.venue_id == v["id"]))).first()
        if not arow:
            raise HTTPException(404, "Заявка не найдена")
        a = dict(arow._mapping)
        if a["status"] != "new":
            raise HTTPException(409, "Заявка уже обработана")

        if payload.status == "declined":
            conn.execute(update(addons).where(addons.c.id == addon_id).values(status="declined"))
            return {"id": addon_id, "status": "declined", "price": 0.0}

        orow = conn.execute(select(orders).where(orders.c.id == a["order_id"])).first()
        if not orow:
            raise HTTPException(404, "Заказ не найден")
        o = dict(orow._mapping)
        its = list(o["items"] or [])
        if a["item_index"] < 0 or a["item_index"] >= len(its):
            raise HTTPException(400, "Позиция пропала из заказа")
        line = its[a["item_index"]]
        qty = int(line.get("qty") or 1)
        calc = price_for_bowls(line, swap_price, int(line.get("bowls") or 1) + int(a["count"]))
        delta = (calc["price"] - float(line.get("price") or 0)) * qty
        line.update({
            "price": calc["price"],
            "included_swaps": calc["included_swaps"],
            "extra_swaps": calc["extra_swaps"],
            "bowls": calc["bowls"],
            "price_mode": calc["price_mode"],
            "swap_price": swap_price if calc["extra_swaps"] else 0,
        })
        line["sum"] = calc["price"] * qty
        total = sum(float(x.get("sum") or 0) for x in its)
        conn.execute(update(orders).where(orders.c.id == o["id"]).values(
            items=its, total=total, updated_at=now))
        conn.execute(update(addons).where(addons.c.id == addon_id).values(
            status="accepted", price=delta))
    return {"id": addon_id, "status": "accepted", "price": delta, "order_total": total}


TOP_FLAVORS_WINDOW = 1000  # считаем хит-парад по последним N заказам, а не по всей истории


@app.get(API_PREFIX + "/admin/stats")
def admin_stats(v=Depends(admin_venue)):
    """Раньше сюда тянулись ВСЕ заказы заведения целиком и фильтровались в Python —
    с ростом истории это линейно замедлялось. Теперь счётчики и суммы считает сама
    БД, а в память загружается только today-срез и ограниченное окно для топ-вкусов."""
    vid = v["id"]
    now = dt.datetime.now(dt.timezone.utc)
    day_start = dt.datetime.combine(now.date(), dt.time.min, tzinfo=dt.timezone.utc)
    day_end = day_start + dt.timedelta(days=1)

    from sqlalchemy import func

    with engine.connect() as conn:
        orders_total = conn.execute(
            select(func.count()).select_from(orders).where(orders.c.venue_id == vid)
        ).scalar_one()

        active = conn.execute(
            select(func.count()).select_from(orders).where(and_(
                orders.c.venue_id == vid,
                orders.c.status.in_(("new", "accepted", "preparing")),
            ))
        ).scalar_one()

        todays = [dict(r._mapping) for r in conn.execute(
            select(orders.c.total).where(and_(
                orders.c.venue_id == vid,
                orders.c.created_at >= day_start,
                orders.c.created_at < day_end,
            ))
        )]

        recent = [dict(r._mapping) for r in conn.execute(
            select(orders.c["items"]).where(orders.c.venue_id == vid)
            .order_by(orders.c.id.desc()).limit(TOP_FLAVORS_WINDOW)
        )]

    counter = {}
    for r in recent:
        for it in (r["items"] or []):
            if it.get("type") in ("mix", "custom"):
                for fl in it.get("flavors", []):
                    counter[fl] = counter.get(fl, 0) + it.get("qty", 1)
    top = sorted(counter.items(), key=lambda x: -x[1])[:10]

    return {
        "orders_total": orders_total,
        "orders_today": len(todays),
        "revenue_today": round(sum(r["total"] or 0 for r in todays), 2),
        "active": active,
        "top_flavors": [{"name": n, "count": c} for n, c in top],
    }


# ---------------------------------------------------------------- root: подключение новых заведений

@app.post(API_PREFIX + "/root/venues")
def root_create_venue(payload: VenueCreate, _=Depends(require_root)):
    boot()
    with engine.connect() as conn:
        if conn.execute(select(venues.c.id).where(venues.c.slug == payload.slug)).first():
            raise HTTPException(409, "Такой slug уже занят")
    key = secrets.token_urlsafe(18)
    with engine.begin() as conn:
        vid = conn.execute(insert(venues).values(
            slug=payload.slug, name=payload.name, tagline=payload.tagline,
            tables_count=payload.tables_count, base_price=payload.base_price,
            currency=payload.currency, accent=payload.accent, accent_2=payload.accent_2,
            api_key=key, is_active=True, accepts_orders=True,
        )).inserted_primary_key[0]
    return {"id": vid, "slug": payload.slug, "api_key": key}


@app.get(API_PREFIX + "/root/venues")
def root_list_venues(_=Depends(require_root)):
    with engine.connect() as conn:
        return [clean(row_to_dict(r)) for r in conn.execute(select(venues).order_by(venues.c.id))]


@app.exception_handler(HTTPException)
def http_exc(request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})
