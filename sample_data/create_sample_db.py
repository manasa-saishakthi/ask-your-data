"""Create sample_data/sales.db: a small, fictional sales database.

Run:  python sample_data/create_sample_db.py

It's a star schema like a Fabric Lakehouse or Warehouse would have:
  dim_customer  - who buys
  dim_product   - what they buy
  fact_sales    - one row per order line (about 18 months of orders)

All names and numbers are invented. Order dates are relative to today, so
questions like "last month" always have data.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "sales.db"
rng = random.Random(7)
today = date.today()

REGIONS = {"North": ["US", "CA"], "South": ["US", "MX"], "East": ["GB", "DE", "FR"], "West": ["US", "IN"]}
SEGMENTS = ["Retail", "Wholesale", "Online"]
PRODUCTS = {
    "Dairy": ["Whole Milk 1L", "Greek Yogurt 500g", "Cheddar Block 400g", "Butter 250g", "Cream Cheese 200g"],
    "Bakery": ["Sourdough Loaf", "Croissant 6-pack", "Bagels 4-pack", "Rye Bread", "Muffins 4-pack"],
    "Beverages": ["Orange Juice 1L", "Cold Brew Coffee", "Sparkling Water 12-pack", "Green Tea 20 bags", "Lemonade 2L"],
    "Frozen": ["Frozen Peas 1kg", "Vanilla Ice Cream", "Veggie Pizza", "Fish Fillets 500g", "Berry Mix 750g"],
    "Produce": ["Bananas 1kg", "Avocados 4-pack", "Baby Spinach 200g", "Tomatoes 1kg", "Apples 1.5kg"],
    "Snacks": ["Sea Salt Chips", "Trail Mix 400g", "Dark Chocolate Bar", "Granola Bars 6-pack", "Pretzels 300g"],
}
COMPANY_WORDS = ["Fresh", "Green", "Corner", "Daily", "Harbor", "Sunrise", "Maple", "River", "Summit", "Urban",
                 "Golden", "Valley", "Oak", "Coastal", "Prime", "Metro"]
COMPANY_TYPES = ["Market", "Grocers", "Foods", "Mart", "Deli", "Store", "Pantry", "Co-op"]


def build(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    cur.executescript(
        """
        DROP TABLE IF EXISTS fact_sales;
        DROP TABLE IF EXISTS dim_customer;
        DROP TABLE IF EXISTS dim_product;

        CREATE TABLE dim_customer (
            customer_id   TEXT PRIMARY KEY,
            customer_name TEXT NOT NULL,
            segment       TEXT NOT NULL,
            region        TEXT NOT NULL,
            country       TEXT NOT NULL,
            signup_date   TEXT NOT NULL
        );
        CREATE TABLE dim_product (
            product_id    TEXT PRIMARY KEY,
            product_name  TEXT NOT NULL,
            category      TEXT NOT NULL,
            unit_cost     REAL NOT NULL,
            list_price    REAL NOT NULL
        );
        CREATE TABLE fact_sales (
            order_id      TEXT NOT NULL,
            order_line    INTEGER NOT NULL,
            order_date    TEXT NOT NULL,
            customer_id   TEXT NOT NULL REFERENCES dim_customer(customer_id),
            product_id    TEXT NOT NULL REFERENCES dim_product(product_id),
            quantity      INTEGER NOT NULL,
            unit_price    REAL NOT NULL,
            discount_pct  REAL NOT NULL,
            net_amount    REAL NOT NULL,
            status        TEXT NOT NULL,
            PRIMARY KEY (order_id, order_line)
        );
        """
    )

    customers = []
    used = set()
    for i in range(1, 121):
        while True:
            name = f"{rng.choice(COMPANY_WORDS)} {rng.choice(COMPANY_WORDS)} {rng.choice(COMPANY_TYPES)}"
            if name not in used and name.split()[0] != name.split()[1]:
                used.add(name)
                break
        region = rng.choice(list(REGIONS))
        customers.append((
            f"C{i:04d}", name, rng.choices(SEGMENTS, weights=[5, 3, 2])[0], region,
            rng.choice(REGIONS[region]),
            (today - timedelta(days=rng.randint(600, 1500))).isoformat(),
        ))
    cur.executemany("INSERT INTO dim_customer VALUES (?,?,?,?,?,?)", customers)

    products = []
    n = 1
    for category, names in PRODUCTS.items():
        for pname in names:
            cost = round(rng.uniform(0.8, 9.0), 2)
            products.append((f"P{n:03d}", pname, category, cost, round(cost * rng.uniform(1.35, 1.9), 2)))
            n += 1
    cur.executemany("INSERT INTO dim_product VALUES (?,?,?,?,?)", products)

    # Bigger customers order more; summer boosts Beverages/Frozen; winter boosts Bakery.
    weights = [rng.uniform(0.3, 3.0) for _ in customers]
    start = today - timedelta(days=548)
    lines = []
    order_no = 100000
    day = start
    while day <= today:
        orders_today = rng.randint(3, 9) + (2 if day.weekday() < 5 else -2)
        for _ in range(max(orders_today, 1)):
            order_no += 1
            cust = rng.choices(customers, weights=weights)[0]
            for line in range(1, rng.randint(1, 5) + 1):
                prod = rng.choice(products)
                season = 1.0
                if prod[2] in ("Beverages", "Frozen") and day.month in (6, 7, 8):
                    season = 1.6
                if prod[2] == "Bakery" and day.month in (11, 12, 1):
                    season = 1.4
                base_qty = {"Wholesale": 40, "Retail": 12, "Online": 3}[cust[2]]
                qty = max(1, int(rng.gauss(base_qty * season, base_qty * 0.3)))
                discount = rng.choice([0, 0, 0, 0.05, 0.1]) if cust[2] != "Wholesale" else rng.choice([0.1, 0.15])
                unit_price = prod[4]
                net = round(qty * unit_price * (1 - discount), 2)
                age = (today - day).days
                if age < 3:
                    status = rng.choice(["Pending", "Shipped"])
                elif age < 10:
                    status = rng.choices(["Shipped", "Delivered", "Cancelled"], weights=[5, 4, 1])[0]
                else:
                    status = rng.choices(["Delivered", "Cancelled"], weights=[24, 1])[0]
                lines.append((f"SO-{order_no}", line, day.isoformat(), cust[0], prod[0], qty,
                              unit_price, discount, net, status))
        day += timedelta(days=1)
    cur.executemany("INSERT INTO fact_sales VALUES (?,?,?,?,?,?,?,?,?,?)", lines)
    cur.execute("CREATE INDEX ix_sales_date ON fact_sales(order_date)")
    conn.commit()


def main() -> Path:
    DB_PATH.unlink(missing_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        build(conn)
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("dim_customer", "dim_product", "fact_sales")}
    conn.close()
    print(f"Created {DB_PATH} with {counts}")
    return DB_PATH


if __name__ == "__main__":
    main()
