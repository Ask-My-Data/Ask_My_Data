CREATE SCHEMA hr;

CREATE TABLE hr.departments (
    department_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    location TEXT NOT NULL,
    annual_budget NUMERIC(12, 2) NOT NULL,
    PRIMARY KEY (department_id)
);

CREATE TABLE hr.employees (
    employee_id INTEGER NOT NULL,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    department_id INTEGER,
    manager_id INTEGER,
    job_title TEXT NOT NULL,
    contract TEXT NOT NULL,
    hire_date DATE NOT NULL,
    termination_date DATE,
    salary NUMERIC(10, 2) NOT NULL,
    PRIMARY KEY (employee_id),
    FOREIGN KEY (department_id) REFERENCES hr.departments (department_id),
    FOREIGN KEY (manager_id) REFERENCES hr.employees (employee_id)
);

COPY hr.departments FROM '/data/hr/departments.csv' WITH (FORMAT csv, HEADER true);

COPY hr.employees FROM '/data/hr/employees.csv' WITH (FORMAT csv, HEADER true);
