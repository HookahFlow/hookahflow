"""Демо-данные: одно заведение с реальным ассортиментом, чтобы всё сразу работало."""
from sqlalchemy import select, insert
from .db import engine, venues, brands, flavors, mixes, extras

DEMO_SLUG = "smoke-lounge"
DEMO_KEY = "demo-key-1234"

# name, country, цена кальяна на этом табаке, входит замен, крепость линейки, премиум
BRANDS = [
    ("Al Fakher",    "ОАЭ",     6500,  1, 2, False),
    ("Jam",          "Россия",  6500,  2, 2, False),
    ("Element",      "Россия",  7000,  1, 2, False),
    ("Daily Hookah", "Россия",  7000,  1, 3, False),
    ("Sebero",       "Россия",  7500,  1, 3, False),
    ("MustHave",     "Россия",  9000,  2, 3, False),
    ("Darkside",     "Россия",  9000,  2, 4, False),
    ("BlackBurn",    "Россия",  9500,  2, 4, False),
    ("Tangiers",     "США",    12000,  2, 5, True),
]

# brand, name, strength(1-5), tags, description, price
FLAVORS = [
    ("Darkside", "Bananapapa",      4, ["fruity", "dessert"],            "Спелый банан, плотный и сливочный", 0),
    ("Darkside", "Dark Side Cola",  4, ["dessert"],                      "Классическая кола с карамельным низом", 0),
    ("Darkside", "Falling Star",    4, ["citrus", "fruity"],             "Мандарин с лёгкой пряностью", 0),
    ("Darkside", "Needles",         5, ["mint", "spicy"],                "Хвоя и холод, очень бодро", 0),
    ("Darkside", "Supernova",       5, ["mint"],                         "Чистый холодок без вкуса, для миксов", 0),
    ("Darkside", "Kalee Grape",     4, ["berry"],                        "Тёмный виноград, узнаваемая классика", 0),

    ("MustHave", "Pinkman",         3, ["berry", "citrus"],              "Грейпфрут, малина и лёгкая кислинка", 0),
    ("MustHave", "Blueberry",       3, ["berry"],                        "Черника, мягкая и сочная", 0),
    ("MustHave", "Mango Cake",      3, ["tropical", "dessert"],          "Манго с бисквитом и ванилью", 0),
    ("MustHave", "Sicilian Lemon",  3, ["citrus", "sour"],               "Лимон с настоящей кислинкой", 0),
    ("MustHave", "Pear",            3, ["fruity"],                       "Сладкая садовая груша", 0),
    ("MustHave", "Coconut Milk",    3, ["tropical", "dessert"],          "Кокосовое молоко, обволакивающее", 0),

    ("Element", "Клубника (Земля)", 2, ["berry"],                        "Мягкая клубника, отлично для новичков", 0),
    ("Element", "Личи (Вода)",      2, ["tropical"],                     "Личи с цветочным послевкусием", 0),
    ("Element", "Маракуйя (Вода)",  2, ["tropical", "sour"],             "Яркая маракуйя с кислинкой", 0),
    ("Element", "Мята (Воздух)",    2, ["mint"],                         "Свежая мята без ментоловой химии", 0),
    ("Element", "Дыня (Земля)",     2, ["fruity"],                       "Медовая дыня", 0),

    ("Tangiers", "Cane Mint",       5, ["mint"],                         "Эталонная мята, крепко и долго", 0),
    ("Tangiers", "Orange Soda",     5, ["citrus"],                       "Апельсиновая газировка", 0),
    ("Tangiers", "Kashmir Peach",   5, ["fruity", "spicy"],              "Персик со специями", 0),
    ("Tangiers", "Blueberry",       5, ["berry"],                        "Черника, очень насыщенно", 0),

    ("Sebero", "Ice Watermelon",    3, ["fruity", "mint"],               "Арбуз с холодком", 0),
    ("Sebero", "Red Mix",           3, ["berry", "sour"],                "Красные ягоды с кислинкой", 0),
    ("Sebero", "Pineapple",         3, ["tropical"],                     "Консервированный ананас", 0),
    ("Sebero", "Bounty",            3, ["dessert", "tropical"],          "Кокос в шоколаде", 0),
    ("Sebero", "Barberry",          3, ["berry", "sour"],                "Барбарисовая карамель", 0),

    ("Daily Hookah", "Малина",      3, ["berry"],                        "Свежая малина", 0),
    ("Daily Hookah", "Гранат",      3, ["fruity", "sour"],               "Терпкий гранат", 0),
    ("Daily Hookah", "Цитрус",      3, ["citrus"],                       "Микс цитрусовых", 0),
    ("Daily Hookah", "Печенье",     3, ["dessert"],                      "Песочное печенье с молоком", 0),

    ("BlackBurn", "Bumblebee",      4, ["dessert", "citrus"],            "Мёд с лимоном", 0),
    ("BlackBurn", "Cherry Pie",     4, ["berry", "dessert"],             "Вишнёвый пирог", 0),
    ("BlackBurn", "Ice Guarana",    4, ["fruity", "mint"],               "Гуарана с ледяным финишем", 0),
    ("BlackBurn", "Tropic Fruits",  4, ["tropical"],                     "Микс тропических фруктов", 0),
    ("BlackBurn", "Lemon Shock",    4, ["citrus", "sour"],               "Кислый лимон, сводит скулы", 0),
    ("BlackBurn", "Jungle Mix",     4, ["tropical", "sour"],             "Манго, маракуйя, ананас", 0),

    ("Al Fakher", "Двойное яблоко", 2, ["fruity", "spicy"],              "Та самая классика с анисом", 0),
    ("Al Fakher", "Мята",           2, ["mint"],                         "Мягкая мята, без холода", 0),
    ("Al Fakher", "Виноград-мята",  2, ["berry", "mint"],                "Виноград с мятным финишем", 0),
    ("Al Fakher", "Лимон-мята",     2, ["citrus", "mint"],               "Освежающая пара", 0),

    ("Jam", "Груша Jam",            2, ["fruity"],                       "Сочная груша, очень лёгкая", 0),
    ("Jam", "Ежевика",              2, ["berry"],                        "Ежевика с лёгкой кислинкой", 0),
    ("Jam", "Дыня Jam",             2, ["fruity"],                       "Спелая дыня", 0),
    ("Jam", "Кола-лайм",            2, ["dessert", "citrus"],            "Кола с лаймом", 0),
]

# name, category, strength, description, price, состав, signature, входит замен (-1 = как у табака)
MIXES = [
    ("Фруктовый сад",   "fruity",   3, "Груша, дыня и немного арбуза — мягко и сладко",
     0, ["Pear", "Дыня (Земля)", "Ice Watermelon"], False, -1),
    ("Летний персик",   "fruity",   3, "Персик со специями и грушей, тёплый вкус",
     0, ["Kashmir Peach", "Pear"], False, -1),
    ("Ягодный вечер",   "berry",    3, "Малина, черника и клубника — густо и ароматно",
     0, ["Малина", "Blueberry", "Клубника (Земля)"], True, -1),
    ("Красная кислинка","berry",    3, "Красные ягоды с барбарисом, с приятной кислинкой",
     0, ["Red Mix", "Barberry"], False, -1),
    ("Цитрус фреш",     "citrus",   3, "Лимон, мандарин и мята — освежает лучше воды",
     0, ["Sicilian Lemon", "Falling Star", "Мята (Воздух)"], True, -1),
    ("Грейп-панч",      "citrus",   3, "Грейпфрут с малиной, кисло-сладкий баланс",
     0, ["Pinkman", "Малина"], False, -1),
    ("Тропик",          "tropical", 3, "Манго, маракуйя и ананас — как отпуск",
     0, ["Jungle Mix", "Маракуйя (Вода)", "Pineapple"], True, -1),
    ("Кокосовый берег", "tropical", 3, "Кокосовое молоко, личи и ананас, очень мягко",
     0, ["Coconut Milk", "Личи (Вода)", "Pineapple"], False, -1),
    ("Десерт",          "dessert",  3, "Вишнёвый пирог с печеньем и ванилью",
     0, ["Cherry Pie", "Печенье"], False, -1),
    ("Ледяная мята",    "mint",     4, "Мята и холодок — жёстко и чисто",
     0, ["Cane Mint", "Supernova"], False, -1),
    ("Кислый удар",     "sour",     4, "Лимон, маракуйя и барбарис — на любителя",
     0, ["Lemon Shock", "Маракуйя (Вода)", "Barberry"], False, -1),
]

EXTRAS = [
    ("Чаша Phunnel (глиняная)", "Классика, держит вкус 60-90 минут", 0),
    ("Чаша фруктовая (грейпфрут / ананас)", "Дольше держит жар, вкус мягче", 3000),
    ("Молоко вместо воды", "Более плотный и сладкий дым", 1000),
    ("Фреш в колбе", "Апельсиновый или грейпфрутовый", 2000),
    ("Лёд в колбу", "Дым холоднее", 500),
    ("Смена чаши", "Полная перезабивка", 4000),
    ("Кальян на вынос", "Забираете с собой", 5000),
]

BASE_PRICE = 7000.0


def seed_demo(force: bool = False):
    """Создаёт демо-заведение, если его ещё нет."""
    with engine.begin() as conn:
        existing = conn.execute(select(venues.c.id).where(venues.c.slug == DEMO_SLUG)).first()
        if existing and not force:
            return existing[0]
        if existing:
            return existing[0]

        vid = conn.execute(insert(venues).values(
            slug=DEMO_SLUG,
            name="SMOKE LOUNGE",
            tagline="Кальянная на Абая",
            address="г. Алматы, пр. Абая 52",
            phone="+7 700 000 00 00",
            work_hours="14:00 — 03:00",
            currency="₸",
            accent="#D8B25A",
            accent_2="#C2703F",
            swaps_enabled=True,
            swap_price=4000.0,
            max_extra_swaps=4,
            tables_count=18,
            base_price=BASE_PRICE,
            api_key=DEMO_KEY,
            accepts_orders=True,
            is_active=True,
        )).inserted_primary_key[0]

        brand_ids = {}
        for i, (bname, country, bprice, bswaps, bstr, bprem) in enumerate(BRANDS):
            brand_ids[bname] = conn.execute(insert(brands).values(
                venue_id=vid, name=bname, country=country, price=float(bprice),
                has_swaps=bswaps > 0, included_swaps=bswaps,
                strength=bstr, is_premium=bprem, sort=i * 10
            )).inserted_primary_key[0]

        flavor_ids = {}
        for i, (bname, fname, strength, tags, desc, price) in enumerate(FLAVORS):
            fid = conn.execute(insert(flavors).values(
                venue_id=vid, brand_id=brand_ids[bname], name=fname, strength=strength,
                tags=tags, description=desc, price=float(price), is_available=True,
                is_hit=fname in ("Pinkman", "Bananapapa", "Cane Mint", "Jungle Mix"),
                sort=i * 10,
            )).inserted_primary_key[0]
            # одно и то же название встречается у разных брендов — оставляем первое
            flavor_ids.setdefault(fname, fid)

        for i, (mname, cat, strength, desc, price, comp, sig, swaps) in enumerate(MIXES):
            conn.execute(insert(mixes).values(
                venue_id=vid, name=mname, category=cat, strength=strength, description=desc,
                price=float(price), flavor_ids=[flavor_ids[c] for c in comp if c in flavor_ids],
                included_swaps=swaps, is_signature=sig, is_available=True, sort=i * 10,
            ))

        for i, (ename, desc, price) in enumerate(EXTRAS):
            conn.execute(insert(extras).values(
                venue_id=vid, name=ename, description=desc, price=float(price),
                is_available=True, sort=i * 10,
            ))

        return vid
