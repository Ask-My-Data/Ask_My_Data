from dataclasses import dataclass
from datetime import date, timedelta
from random import Random

from askmydata.datasets.common import END, full_name
from askmydata.datasets.model import Column, Dataset, ForeignKey, Table, Value

SEED = 6602
EMPLOYEE_COUNT = 300
FIRST_HIRE = date(2015, 1, 1)
INTERN_MONTHLY_STIPEND = 1200.0
UNASSIGNED_EMPLOYEES = 3


@dataclass(frozen=True)
class Department:
    name: str
    location: str
    annual_budget: float
    weight: int
    roles: tuple[tuple[str, int], ...]


DEPARTMENTS = (
    Department(
        "Engineering",
        "Paris",
        4_200_000.0,
        30,
        (
            ("Software Engineer", 52_000),
            ("Senior Software Engineer", 68_000),
            ("Data Engineer", 58_000),
        ),
    ),
    Department(
        "Sales",
        "Lyon",
        2_100_000.0,
        20,
        (("Account Executive", 45_000), ("Sales Manager", 62_000), ("Sales Assistant", 32_000)),
    ),
    Department(
        "Marketing",
        "Paris",
        1_300_000.0,
        12,
        (("Marketing Specialist", 42_000), ("Content Manager", 46_000), ("Brand Manager", 55_000)),
    ),
    Department(
        "Finance",
        "Paris",
        900_000.0,
        8,
        (("Accountant", 41_000), ("Financial Analyst", 50_000), ("Controller", 63_000)),
    ),
    Department(
        "Human Resources",
        "Lyon",
        600_000.0,
        6,
        (("HR Specialist", 39_000), ("Recruiter", 40_000), ("HR Business Partner", 54_000)),
    ),
    Department(
        "Customer Support",
        "Lille",
        1_000_000.0,
        14,
        (("Support Agent", 29_000), ("Support Specialist", 34_000), ("Support Team Lead", 42_000)),
    ),
    Department(
        "Operations",
        "Marseille",
        1_500_000.0,
        7,
        (
            ("Logistics Coordinator", 36_000),
            ("Warehouse Supervisor", 40_000),
            ("Operations Analyst", 47_000),
        ),
    ),
    Department(
        "Legal",
        "Paris",
        500_000.0,
        3,
        (("Legal Counsel", 60_000), ("Paralegal", 38_000), ("Compliance Officer", 56_000)),
    ),
)


def build() -> Dataset:
    return Dataset(
        name="hr",
        tables=(
            Table(
                name="departments",
                columns=(
                    Column("department_id", "INTEGER"),
                    Column("name", "TEXT"),
                    Column("location", "TEXT"),
                    Column("annual_budget", "NUMERIC(12, 2)"),
                ),
                primary_key=("department_id",),
                rows=[
                    (number, department.name, department.location, department.annual_budget)
                    for number, department in enumerate(DEPARTMENTS, start=1)
                ],
            ),
            Table(
                name="employees",
                columns=(
                    Column("employee_id", "INTEGER"),
                    Column("first_name", "TEXT"),
                    Column("last_name", "TEXT"),
                    Column("department_id", "INTEGER", nullable=True),
                    Column("manager_id", "INTEGER", nullable=True),
                    Column("job_title", "TEXT"),
                    Column("contract", "TEXT"),
                    Column("hire_date", "DATE"),
                    Column("termination_date", "DATE", nullable=True),
                    Column("salary", "NUMERIC(10, 2)"),
                ),
                primary_key=("employee_id",),
                rows=EmployeeBuilder(Random(SEED)).build(),
                foreign_keys=(
                    ForeignKey("department_id", "departments", "department_id"),
                    ForeignKey("manager_id", "employees", "employee_id"),
                ),
            ),
        ),
    )


class EmployeeBuilder:
    def __init__(self, rng: Random) -> None:
        self.rng = rng
        self.rows: list[tuple[Value, ...]] = []

    def build(self) -> list[tuple[Value, ...]]:
        rng = self.rng
        ceo = self.add(
            None, None, "Chief Executive Officer", "full_time", 160_000.0, date(2016, 1, 1)
        )
        heads = [
            self.add(
                number,
                ceo,
                f"Head of {department.name}",
                "full_time",
                rng.uniform(85_000, 110_000),
                date(2019, 1, 1),
            )
            for number, department in enumerate(DEPARTMENTS, start=1)
        ]
        weights = [department.weight for department in DEPARTMENTS]
        while len(self.rows) < EMPLOYEE_COUNT - UNASSIGNED_EMPLOYEES:
            index = rng.choices(range(len(DEPARTMENTS)), weights=weights)[0]
            title, base = rng.choice(DEPARTMENTS[index].roles)
            contract = rng.choices(("full_time", "part_time", "intern"), weights=(82, 10, 8))[0]
            if contract == "intern":
                self.add(
                    index + 1, heads[index], f"{title} Intern", contract, INTERN_MONTHLY_STIPEND
                )
                continue
            salary = base * rng.gauss(1.0, 0.08) * (0.6 if contract == "part_time" else 1.0)
            self.add(index + 1, heads[index], title, contract, salary)
        for _ in range(UNASSIGNED_EMPLOYEES):
            title, base = rng.choice(DEPARTMENTS[0].roles)
            self.add(None, ceo, title, "full_time", base * rng.gauss(1.0, 0.08))
        return self.rows

    def add(
        self,
        department_id: int | None,
        manager_id: int | None,
        title: str,
        contract: str,
        salary: float,
        hired_before: date = END,
    ) -> int:
        rng = self.rng
        employee_id = len(self.rows) + 1
        first_name, last_name = full_name(rng)
        hire = FIRST_HIRE + timedelta(days=rng.randint(0, (hired_before - FIRST_HIRE).days))
        termination = None
        tenure = (END - hire).days
        if manager_id is not None and tenure > 180 and rng.random() < 0.15:
            termination = hire + timedelta(days=rng.randint(90, tenure))
        self.rows.append(
            (
                employee_id,
                first_name,
                last_name,
                department_id,
                manager_id,
                title,
                contract,
                hire.isoformat(),
                termination.isoformat() if termination else None,
                round(salary, 2),
            )
        )
        return employee_id
