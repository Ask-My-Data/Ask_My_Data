# HR KPI definitions

- **Owner:** HR Analytics
- **Version:** 2.0
- **Date:** 2025-05-12
- **Scope:** all employees, January 2024 to December 2025

This document defines the indicators of the `hr` data (tables `departments` and `employees`). The
data is synthetic.

## Employees and dates

- An employee is **in post** on a date D when `hire_date` is on or before D, and
  `termination_date` is empty or after D.
- `termination_date` is empty while the employee is employed.
- Contracts are `full_time`, `part_time` and `intern`.
- The reporting date of a year is 31 December, unless a question gives another date.

## Indicators

### Headcount

The number of employees in post on the reporting date. It covers every contract type and every
employee, including those without a department.

### Headcount by department

Headcount grouped by `department_id`, with the name from `departments`. Employees without a
department are listed on their own line, so that the departments add up to the headcount.

### Leavers

Employees whose `termination_date` falls in the period.

### Turnover rate

Leavers of the period divided by the average of the headcount at the start and at the end of the
period, shown as a percentage.

### Hires

Employees whose `hire_date` falls in the period.

### Average tenure

The average time, in years, between `hire_date` and the end of the employment (`termination_date`),
or the reporting date for employees still in post.

### Salary

The `salary` of the employee as recorded in the HR system.

- **Average salary:** the mean of `salary` over the employees in scope, optionally by department or
  contract.
- **Payroll:** the sum of `salary` over the employees in scope.
- **Department budget use:** payroll of a department divided by `departments.annual_budget`.

### Span of control

For a manager, the number of employees whose `manager_id` is the manager's `employee_id`.

### Part-time share

Employees with the contract `part_time` divided by the headcount.
