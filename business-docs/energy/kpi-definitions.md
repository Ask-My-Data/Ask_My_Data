# Energy KPI definitions

- **Owner:** Facilities Analytics
- **Version:** 1.2
- **Date:** 2025-02-03
- **Scope:** electricity of the company sites, January 2024 to December 2025

This document defines the indicators of the `energy` data (table `readings`). The data is
synthetic.

## Data

The table `readings` has one row per site and per day. The columns are the day (`reading_date`),
the site (`site_code`, `site_name`, `city`, `site_type`), the electricity consumed that day in kWh
(`consumption_kwh`) and the average outdoor temperature in °C (`temperature_c`).

Site types are `office`, `warehouse` and `store`.

## Indicators

### Daily consumption

The value of `consumption_kwh` for a site and a day.

### Total consumption

The sum of daily consumption over the sites and days in scope, in kWh. Totals can be given in MWh
(1 MWh = 1,000 kWh).

### Average daily consumption

The mean of daily consumption of a site over the days of the period. To compare sites, use the
same period for each of them.

### Consumption by site type

Total or average consumption grouped by `site_type`.

### Year-over-year change

Total consumption of a period compared with the same period one year earlier, as a percentage.

### Heating degree day (HDD)

For a day, the number of degrees by which the average outdoor temperature is below 15 °C:
`max(0, 15 - temperature_c)`. Heating demand grows with the HDD of the period.

### Coverage

The number of days with a reading for a site, divided by the number of days of the period.
