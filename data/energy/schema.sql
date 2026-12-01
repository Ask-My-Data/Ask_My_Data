CREATE SCHEMA energy;

CREATE TABLE energy.readings (
    reading_date DATE NOT NULL,
    site_code TEXT NOT NULL,
    site_name TEXT NOT NULL,
    city TEXT NOT NULL,
    site_type TEXT NOT NULL,
    consumption_kwh DOUBLE PRECISION NOT NULL,
    temperature_c DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (reading_date, site_code)
);

COPY energy.readings FROM '/data/energy/readings.csv' WITH (FORMAT csv, HEADER true);
