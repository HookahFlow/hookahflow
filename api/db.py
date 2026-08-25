"""Слой хранения: SQLAlchemy Core, работает и на SQLite (локально), и на Postgres (прод)."""
import os
import datetime as dt

from sqlalchemy import (
    create_engine, MetaData, Table, Column, Integer, String, Text,
    Boolean, Float, JSON, DateTime, ForeignKey, UniqueConstraint, Index,
)


def _database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        # Heroku/Neon-стиль -> драйвер psycopg3
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql+psycopg://", 1)
        elif url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg://", 1)
        return url
    # На Vercel писать можно только в /tmp (данные живут до перезапуска инстанса)
    if os.getenv("VERCEL"):
        return "sqlite:////tmp/hookah.db"
    return "sqlite:///" + os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hookah.db")


DATABASE_URL = _database_url()
IS_SQLITE = DATABASE_URL.startswith("sqlite")
IS_SERVERLESS = bool(os.getenv("VERCEL"))

# На Vercel функция может "заморозиться" между вызовами, а managed Postgres
# (Neon/Supabase) сам рвёт простаивающие соединения через несколько минут —
# без pool_recycle получаем случайные "server closed the connection unexpectedly".
# Пул держим маленьким: одна serverless-функция не должна занимать десятки
# соединений, которых на free-tier Postgres обычно 20-60 суммарно на все инстансы.
_engine_kwargs = dict(future=True, pool_pre_ping=True)
if IS_SQLITE:
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
else:
    _engine_kwargs.update(
        pool_recycle=280,
        pool_size=1 if IS_SERVERLESS else 5,
        max_overflow=2 if IS_SERVERLESS else 10,
    )

engine = create_engine(DATABASE_URL, **_engine_kwargs)

metadata = MetaData()


def _now():
    return dt.datetime.now(dt.timezone.utc)


venues = Table(
    "venues", metadata,
    Column("id", Integer, primary_key=True),
    Column("slug", String(64), nullable=False, unique=True),   # что зашито в QR
    Column("name", String(160), nullable=False),
    Column("tagline", String(240), default=""),
    Column("address", String(240), default=""),
    Column("phone", String(64), default=""),
    Column("work_hours", String(120), default=""),
    Column("currency", String(8), default="₸"),
    Column("accent", String(16), default="#D8B25A"),           # первый цвет градиента
    Column("accent_2", String(16), default="#8A5CF6"),         # второй цвет градиента
    Column("logo_url", String(400), default=""),
    Column("tables_count", Integer, default=20),
    Column("base_price", Float, default=7000.0),   # цена базового кальяна
    Column("swaps_enabled", Boolean, default=True),            # предлагать замену чаши
    Column("swap_price", Float, default=4000.0),               # цена одной доп. замены
    Column("max_extra_swaps", Integer, default=4),
    Column("coal_timer_enabled", Boolean, default=True),       # показывать гостю таймер углей
    Column("coal_minutes", Integer, default=50),               # через сколько минут менять угли
    Column("bowl_timer_enabled", Boolean, default=True),       # показывать гостю таймер чаши
    Column("bowl_minutes", Integer, default=60),               # сколько живёт одна чаша
    Column("telegram_token", String(200), default=""),         # токен бота для уведомлений
    Column("telegram_chat_id", String(64), default=""),        # куда бот пишет
    Column("notify_before", Integer, default=10),              # за сколько минут предупреждать
    Column("api_key", String(80), nullable=False, unique=True),  # ключ входа в админку
    Column("accepts_orders", Boolean, default=True),
    Column("is_active", Boolean, default=True),
    Column("created_at", DateTime(timezone=True), default=_now),
)

brands = Table(
    "brands", metadata,
    Column("id", Integer, primary_key=True),
    Column("venue_id", Integer, ForeignKey("venues.id", ondelete="CASCADE"), nullable=False),
    Column("name", String(120), nullable=False),
    Column("country", String(80), default=""),
    Column("price", Float, default=0.0),          # цена кальяна на этом табаке (0 = базовая цена)
    Column("has_swaps", Boolean, default=True),   # галочка «имеется замена»
    Column("solo_price", Float, default=0.0),     # цена без замен, за одну чашу (0 = не предлагаем)
    Column("bowl_minutes", Integer, default=0),   # сколько живёт чаша на этой линейке (0 = как в заведении) на этой линейке
    Column("included_swaps", Integer, default=1), # сколько замен чаши входит (при has_swaps)
    Column("strength", Integer, default=3),       # типичная крепость линейки — для прайс-листа
    Column("is_premium", Boolean, default=False),
    Column("sort", Integer, default=100),
    UniqueConstraint("venue_id", "name", name="uq_brand_per_venue"),
)

flavors = Table(
    "flavors", metadata,
    Column("id", Integer, primary_key=True),
    Column("venue_id", Integer, ForeignKey("venues.id", ondelete="CASCADE"), nullable=False),
    Column("brand_id", Integer, ForeignKey("brands.id", ondelete="SET NULL")),
    Column("name", String(160), nullable=False),
    Column("strength", Integer, default=3),          # 1..5
    Column("tags", JSON, default=list),              # ["fruity","citrus"]
    Column("description", Text, default=""),
    Column("price", Float, default=0.0),             # 0 = цена как у базового кальяна
    Column("is_available", Boolean, default=True),
    Column("is_hit", Boolean, default=False),
    Column("sort", Integer, default=100),
)
Index("ix_flavors_venue", flavors.c.venue_id)

mixes = Table(
    "mixes", metadata,
    Column("id", Integer, primary_key=True),
    Column("venue_id", Integer, ForeignKey("venues.id", ondelete="CASCADE"), nullable=False),
    Column("name", String(160), nullable=False),
    Column("category", String(32), default="fruity"),   # см. CATEGORIES
    Column("description", Text, default=""),
    Column("strength", Integer, default=3),
    Column("price", Float, default=0.0),
    Column("flavor_ids", JSON, default=list),
    Column("included_swaps", Integer, default=-1),   # -1 = взять у табака
    Column("is_signature", Boolean, default=False),
    Column("is_available", Boolean, default=True),
    Column("sort", Integer, default=100),
)
Index("ix_mixes_venue", mixes.c.venue_id)

extras = Table(
    "extras", metadata,
    Column("id", Integer, primary_key=True),
    Column("venue_id", Integer, ForeignKey("venues.id", ondelete="CASCADE"), nullable=False),
    Column("name", String(160), nullable=False),
    Column("description", Text, default=""),
    Column("price", Float, default=0.0),
    Column("is_available", Boolean, default=True),
    Column("sort", Integer, default=100),
)

orders = Table(
    "orders", metadata,
    Column("id", Integer, primary_key=True),
    Column("venue_id", Integer, ForeignKey("venues.id", ondelete="CASCADE"), nullable=False),
    Column("table_no", String(16), nullable=False),
    Column("token", String(32), nullable=False, unique=True),   # ссылка на статус для гостя
    Column("items", JSON, default=list),
    Column("guest_note", Text, default=""),
    Column("guest_name", String(80), default=""),
    Column("total", Float, default=0.0),
    Column("status", String(24), default="new"),                # new/accepted/preparing/served/closed/canceled
    Column("served_at", DateTime(timezone=True)),               # момент подачи — от него считаем угли
    Column("created_at", DateTime(timezone=True), default=_now),
    Column("updated_at", DateTime(timezone=True), default=_now, onupdate=_now),
)
Index("ix_orders_venue_status", orders.c.venue_id, orders.c.status)
Index("ix_orders_venue_created", orders.c.venue_id, orders.c.created_at)

addons = Table(
    "addons", metadata,
    Column("id", Integer, primary_key=True),
    Column("venue_id", Integer, ForeignKey("venues.id", ondelete="CASCADE"), nullable=False),
    Column("order_id", Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
    Column("item_index", Integer, default=0),     # к какому кальяну в заказе
    Column("count", Integer, default=1),          # сколько чаш просят сверху
    Column("price", Float, default=0.0),          # доплата, посчитанная сервером
    Column("status", String(16), default="new"),  # new / accepted / declined
    Column("created_at", DateTime(timezone=True), default=_now),
)
Index("ix_addons_venue_status", addons.c.venue_id, addons.c.status)

calls = Table(
    "calls", metadata,
    Column("id", Integer, primary_key=True),
    Column("venue_id", Integer, ForeignKey("venues.id", ondelete="CASCADE"), nullable=False),
    Column("table_no", String(16), nullable=False),
    Column("reason", String(64), default="waiter"),   # waiter / coal / water / bill
    Column("status", String(16), default="new"),      # new / done
    Column("created_at", DateTime(timezone=True), default=_now),
)


NEW_COLUMNS = {
    "venues": [
        ("accent_2", "VARCHAR(16)", "'#8A5CF6'"),
        ("swaps_enabled", "BOOLEAN", "1"),
        ("swap_price", "FLOAT", "4000"),
        ("max_extra_swaps", "INTEGER", "4"),
        ("coal_timer_enabled", "BOOLEAN", "1"),
        ("coal_minutes", "INTEGER", "50"),
        ("bowl_timer_enabled", "BOOLEAN", "1"),
        ("bowl_minutes", "INTEGER", "60"),
        ("telegram_token", "VARCHAR(200)", "''"),
        ("telegram_chat_id", "VARCHAR(64)", "''"),
        ("notify_before", "INTEGER", "10"),
    ],
    "orders": [
        ("served_at", "TIMESTAMP", "NULL"),
    ],
    "brands": [
        ("price", "FLOAT", "0"),
        ("has_swaps", "BOOLEAN", "1"),
        ("solo_price", "FLOAT", "0"),
        ("bowl_minutes", "INTEGER", "0"),
        ("included_swaps", "INTEGER", "1"),
        ("strength", "INTEGER", "3"),
        ("is_premium", "BOOLEAN", "0"),
    ],
    "mixes": [
        ("included_swaps", "INTEGER", "-1"),
    ],
}


# Индексы, которых не было в ранних версиях схемы — добавляем на лету на уже
# существующей базе. Без этого, например, venues.api_key (проверяется на КАЖДЫЙ
# запрос в админку) остаётся без индекса и выполняется полным сканом таблицы.
NEW_INDEXES = [
    ("ix_venues_api_key", "venues", "api_key", True),
    ("ix_orders_venue_created", "orders", "venue_id, created_at", False),
]


def migrate():
    """Догоняем схему на уже существующей базе — без потери данных."""
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    existing = set(insp.get_table_names())
    with engine.begin() as conn:
        for table, cols in NEW_COLUMNS.items():
            if table not in existing:
                continue
            have = {c["name"] for c in insp.get_columns(table)}
            for name, sqltype, default in cols:
                if name in have:
                    continue
                if not IS_SQLITE and sqltype == "BOOLEAN":
                    default = "TRUE" if default == "1" else "FALSE"
                if not IS_SQLITE and sqltype == "TIMESTAMP":
                    sqltype = "TIMESTAMPTZ"
                conn.execute(text(
                    f"ALTER TABLE {table} ADD COLUMN {name} {sqltype} DEFAULT {default}"
                ))

        for idx_name, table, cols_sql, unique in NEW_INDEXES:
            if table not in existing:
                continue
            uniq = "UNIQUE " if unique else ""
            try:
                conn.execute(text(
                    f"CREATE {uniq}INDEX IF NOT EXISTS {idx_name} ON {table} ({cols_sql})"
                ))
            except Exception:
                # На уже "грязных" данных (дубли api_key после ручных правок в БД)
                # уникальный индекс не встанет — не роняем миграцию, просто пропускаем.
                pass


def init_db():
    metadata.create_all(engine)
    migrate()
