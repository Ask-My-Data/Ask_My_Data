CREATE SCHEMA ecommerce;

CREATE TABLE ecommerce.customers (
    customer_id INTEGER NOT NULL,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    city TEXT,
    country TEXT NOT NULL,
    signup_date DATE NOT NULL,
    PRIMARY KEY (customer_id)
);

CREATE TABLE ecommerce.products (
    product_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    unit_price NUMERIC(10, 2) NOT NULL,
    PRIMARY KEY (product_id)
);

CREATE TABLE ecommerce.orders (
    order_id INTEGER NOT NULL,
    customer_id INTEGER NOT NULL,
    order_date DATE NOT NULL,
    status TEXT NOT NULL,
    channel TEXT NOT NULL,
    PRIMARY KEY (order_id),
    FOREIGN KEY (customer_id) REFERENCES ecommerce.customers (customer_id)
);

CREATE TABLE ecommerce.order_items (
    order_item_id INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price NUMERIC(10, 2) NOT NULL,
    PRIMARY KEY (order_item_id),
    FOREIGN KEY (order_id) REFERENCES ecommerce.orders (order_id),
    FOREIGN KEY (product_id) REFERENCES ecommerce.products (product_id)
);

COPY ecommerce.customers FROM '/data/ecommerce/customers.csv' WITH (FORMAT csv, HEADER true);

COPY ecommerce.products FROM '/data/ecommerce/products.csv' WITH (FORMAT csv, HEADER true);

COPY ecommerce.orders FROM '/data/ecommerce/orders.csv' WITH (FORMAT csv, HEADER true);

COPY ecommerce.order_items FROM '/data/ecommerce/order_items.csv' WITH (FORMAT csv, HEADER true);
