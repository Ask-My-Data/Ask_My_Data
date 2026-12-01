from datetime import date, timedelta
from random import Random

from askmydata.datasets.common import END, days, draw_count, full_name, progress
from askmydata.datasets.model import Column, Dataset, ForeignKey, Table, Value

SEED = 6601
CUSTOMER_COUNT = 500
PRICE_CHANGE = date(2025, 1, 1)
PRICE_INCREASE = 1.08

CITIES = (
    ("Paris", "France", 30),
    ("Lyon", "France", 12),
    ("Marseille", "France", 10),
    ("Toulouse", "France", 8),
    ("Bordeaux", "France", 8),
    ("Lille", "France", 7),
    ("Nantes", "France", 7),
    ("Brussels", "Belgium", 8),
    ("Geneva", "Switzerland", 5),
    ("Montreal", "Canada", 5),
)

CATALOG = {
    "Electronics": (
        ("Wireless headphones", 89.9),
        ("Bluetooth speaker", 59.9),
        ("USB-C charger", 24.9),
        ("Smartwatch", 199.0),
        ("E-reader", 129.0),
        ("Webcam", 69.9),
    ),
    "Home": (
        ("Coffee maker", 79.9),
        ("Desk lamp", 34.9),
        ("Throw blanket", 39.9),
        ("Scented candle", 14.9),
        ("Kitchen knife set", 64.9),
        ("Storage boxes", 19.9),
    ),
    "Books": (
        ("Data analysis handbook", 39.0),
        ("Cooking for beginners", 24.0),
        ("Travel guide Europe", 29.0),
        ("Science fiction novel", 16.0),
        ("Gardening basics", 21.0),
    ),
    "Sports": (
        ("Yoga mat", 29.9),
        ("Running shoes", 109.0),
        ("Water bottle", 17.9),
        ("Resistance bands", 22.9),
        ("Cycling helmet", 74.9),
    ),
    "Beauty": (
        ("Face cream", 32.0),
        ("Shampoo", 9.9),
        ("Perfume", 85.0),
        ("Hand soap", 6.5),
    ),
}

CATEGORY_WEIGHTS = {"Electronics": 30, "Home": 25, "Books": 15, "Sports": 18, "Beauty": 12}

SEASON = {
    1: 0.8, 2: 0.85, 3: 0.95, 4: 1.0, 5: 1.0, 6: 0.95,
    7: 0.9, 8: 0.85, 9: 1.0, 10: 1.05, 11: 1.4, 12: 1.8,
}  # fmt: skip


def build() -> Dataset:
    rng = Random(SEED)
    products = build_products()
    orders, items, first_orders = build_orders(rng, products)
    customers = build_customers(rng, first_orders)
    return Dataset(
        name="ecommerce",
        tables=(
            Table(
                name="customers",
                columns=(
                    Column("customer_id", "INTEGER"),
                    Column("first_name", "TEXT"),
                    Column("last_name", "TEXT"),
                    Column("city", "TEXT", nullable=True),
                    Column("country", "TEXT"),
                    Column("signup_date", "DATE"),
                ),
                primary_key=("customer_id",),
                rows=customers,
            ),
            Table(
                name="products",
                columns=(
                    Column("product_id", "INTEGER"),
                    Column("name", "TEXT"),
                    Column("category", "TEXT"),
                    Column("unit_price", "NUMERIC(10, 2)"),
                ),
                primary_key=("product_id",),
                rows=[tuple(product) for product in products],
            ),
            Table(
                name="orders",
                columns=(
                    Column("order_id", "INTEGER"),
                    Column("customer_id", "INTEGER"),
                    Column("order_date", "DATE"),
                    Column("status", "TEXT"),
                    Column("channel", "TEXT"),
                ),
                primary_key=("order_id",),
                rows=orders,
                foreign_keys=(ForeignKey("customer_id", "customers", "customer_id"),),
            ),
            Table(
                name="order_items",
                columns=(
                    Column("order_item_id", "INTEGER"),
                    Column("order_id", "INTEGER"),
                    Column("product_id", "INTEGER"),
                    Column("quantity", "INTEGER"),
                    Column("unit_price", "NUMERIC(10, 2)"),
                ),
                primary_key=("order_item_id",),
                rows=items,
                foreign_keys=(
                    ForeignKey("order_id", "orders", "order_id"),
                    ForeignKey("product_id", "products", "product_id"),
                ),
            ),
        ),
    )


def build_products() -> list[tuple[int, str, str, float]]:
    products: list[tuple[int, str, str, float]] = []
    for category, entries in CATALOG.items():
        for name, price in entries:
            products.append((len(products) + 1, name, category, price))
    return products


def build_orders(
    rng: Random, products: list[tuple[int, str, str, float]]
) -> tuple[list[tuple[Value, ...]], list[tuple[Value, ...]], dict[int, date]]:
    customer_ids = list(range(1, CUSTOMER_COUNT + 1))
    loyalty = [1 / (index + 1) ** 0.7 for index in range(CUSTOMER_COUNT)]
    product_weights = [CATEGORY_WEIGHTS[category] for _, _, category, _ in products]
    orders: list[tuple[Value, ...]] = []
    items: list[tuple[Value, ...]] = []
    first_orders: dict[int, date] = {}
    for day in days():
        weekend = 1.25 if day.weekday() >= 5 else 1.0
        mean = 5.0 * (1 + 0.5 * progress(day)) * SEASON[day.month] * weekend
        for _ in range(draw_count(rng, mean)):
            order_id = len(orders) + 1
            customer_id = rng.choices(customer_ids, weights=loyalty)[0]
            first_orders.setdefault(customer_id, day)
            orders.append(
                (order_id, customer_id, day.isoformat(), order_status(rng, day), channel(rng, day))
            )
            item_count = 1 + rng.choices((0, 1, 2, 3), weights=(50, 28, 15, 7))[0]
            chosen: set[int] = set()
            while len(chosen) < item_count:
                product = rng.choices(products, weights=product_weights)[0]
                if product[0] in chosen:
                    continue
                chosen.add(product[0])
                quantity = rng.choices((1, 2, 3), weights=(80, 15, 5))[0]
                items.append(
                    (len(items) + 1, order_id, product[0], quantity, price_on(product[3], day))
                )
    return orders, items, first_orders


def order_status(rng: Random, day: date) -> str:
    status = rng.choices(("delivered", "cancelled", "returned"), weights=(89, 6, 5))[0]
    if status == "delivered" and day > END - timedelta(days=5):
        return "shipped"
    return status


def channel(rng: Random, day: date) -> str:
    mobile = 25 + 20 * progress(day)
    return rng.choices(("web", "mobile", "store"), weights=(65 - mobile, mobile, 10))[0]


def price_on(current_price: float, day: date) -> float:
    if day >= PRICE_CHANGE:
        return current_price
    return round(current_price / PRICE_INCREASE, 2)


def build_customers(rng: Random, first_orders: dict[int, date]) -> list[tuple[Value, ...]]:
    cities = [(city, country) for city, country, _ in CITIES]
    city_weights = [weight for _, _, weight in CITIES]
    customers: list[tuple[Value, ...]] = []
    for customer_id in range(1, CUSTOMER_COUNT + 1):
        first_name, last_name = full_name(rng)
        city, country = rng.choices(cities, weights=city_weights)[0]
        first_order = first_orders.get(customer_id, END - timedelta(days=rng.randint(0, 300)))
        signup = first_order - timedelta(days=rng.randint(0, 400))
        stored_city = None if rng.random() < 0.04 else city
        customers.append(
            (customer_id, first_name, last_name, stored_city, country, signup.isoformat())
        )
    return customers
