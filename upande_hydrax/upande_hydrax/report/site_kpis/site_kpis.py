"""Water, money and energy per site, by day or month.

Sold comes from tokens, used from Daily Water Consumption (metered where the
meters report, estimated from tokens elsewhere), and solar energy from the
GoodWe integration, assigned to a site by the Solar Site's Site Name."""

from collections import defaultdict

import frappe
from frappe.utils import add_days, getdate, nowdate

from upande_hydrax.upande_hydrax.sites import UNASSIGNED, site_group


def execute(filters=None):
    filters = frappe._dict(filters or {})
    end = getdate(filters.to_date or nowdate())
    start = getdate(filters.from_date or add_days(end, -29))
    monthly = filters.group_by == "Month"

    def period(day):
        day = getdate(day)
        return day.strftime("%Y-%m") if monthly else str(day)

    rows = defaultdict(lambda: frappe._dict(
        sold_m3=0.0, revenue=0.0, purchases=0, used_m3=0.0, metered_m3=0.0, solar_kwh=None,
    ))

    for r in frappe.db.sql("""
        SELECT DATE(tr.created_date) AS day, tr.tariff_id, wm.site,
            SUM(IF(IFNULL(tr.reversed_amount, 0) > 0, 0, tr.total_unit)) AS m3, SUM(tr.amount_paid - IFNULL(tr.reversed_amount, 0)) AS paid, SUM(tr.type <> 'Clear Credit') AS n
        FROM `tabToken Record` tr
        LEFT JOIN `tabWater Meter` wm ON wm.name = tr.meter
        WHERE tr.is_preview = 0 AND DATE(tr.created_date) BETWEEN %s AND %s
        GROUP BY DATE(tr.created_date), tr.tariff_id, wm.site
    """, (start, end), as_dict=True):
        row = rows[(period(r.day), site_group(r.site, r.tariff_id))]
        row.sold_m3 += float(r.m3 or 0)
        row.revenue += float(r.paid or 0)
        row.purchases += r.n

    for r in frappe.db.sql("""
        SELECT date AS day, site, source, SUM(units_m3) AS m3
        FROM `tabDaily Water Consumption`
        WHERE date BETWEEN %s AND %s
        GROUP BY date, site, source
    """, (start, end), as_dict=True):
        row = rows[(period(r.day), site_group(r.site))]
        row.used_m3 += float(r.m3 or 0)
        if r.source == "Metered":
            row.metered_m3 += float(r.m3 or 0)

    for r in _solar_energy(start, end):
        row = rows[(period(r.day), site_group(r.site_name))]
        row.solar_kwh = (row.solar_kwh or 0) + float(r.kwh or 0)

    data = []
    for (when, site), row in sorted(rows.items()):
        if filters.site and site != filters.site:
            continue
        data.append({
            "period": when,
            "site": site,
            "sold_m3": round(row.sold_m3, 1),
            "revenue": round(row.revenue),
            "purchases": row.purchases,
            "used_m3": round(row.used_m3, 1),
            "metered_pct": round(100 * row.metered_m3 / row.used_m3, 1) if row.used_m3 else None,
            "solar_kwh": round(row.solar_kwh, 1) if row.solar_kwh is not None else None,
            "solar_kwh_per_m3_sold": (
                round(row.solar_kwh / row.sold_m3, 2) if row.solar_kwh and row.sold_m3 else None
            ),
        })

    return _columns(monthly), data, None, _chart(data)


def _solar_energy(start, end):
    """Daily solar output per Solar Site, if the GoodWe integration is installed."""
    if not (frappe.db.table_exists("GoodWe Daily Energy") and frappe.db.table_exists("Solar Site")):
        return []
    return frappe.db.sql("""
        SELECT e.energy_date AS day, s.site_name, SUM(e.energy_kwh) AS kwh
        FROM `tabGoodWe Daily Energy` e
        LEFT JOIN `tabSolar Site` s ON s.name = e.solar_site
        WHERE e.energy_date BETWEEN %s AND %s
        GROUP BY e.energy_date, s.site_name
    """, (start, end), as_dict=True)


def _columns(monthly):
    return [
        {"fieldname": "period", "label": "Month" if monthly else "Date", "fieldtype": "Data", "width": 100},
        {"fieldname": "site", "label": "Site", "fieldtype": "Data", "width": 120},
        {"fieldname": "sold_m3", "label": "Sold (m³)", "fieldtype": "Float", "precision": 1, "width": 100},
        {"fieldname": "revenue", "label": "Revenue (KSh)", "fieldtype": "Float", "precision": 0, "width": 120},
        {"fieldname": "purchases", "label": "Purchases", "fieldtype": "Int", "width": 90},
        {"fieldname": "used_m3", "label": "Used (m³)", "fieldtype": "Float", "precision": 1, "width": 100},
        {"fieldname": "metered_pct", "label": "Used: metered %", "fieldtype": "Percent", "width": 120},
        {"fieldname": "solar_kwh", "label": "Solar (kWh)", "fieldtype": "Float", "precision": 1, "width": 100},
        {"fieldname": "solar_kwh_per_m3_sold", "label": "Solar kWh per m³ sold", "fieldtype": "Float",
         "precision": 2, "width": 150},
    ]


def _chart(data):
    periods = sorted({d["period"] for d in data})
    if not periods:
        return None
    sold, used = defaultdict(float), defaultdict(float)
    for d in data:
        if d["site"] != UNASSIGNED:
            sold[d["period"]] += d["sold_m3"]
            used[d["period"]] += d["used_m3"]
    return {
        "data": {
            "labels": periods,
            "datasets": [
                {"name": "Sold (m³)", "values": [round(sold[p], 1) for p in periods]},
                {"name": "Used (m³)", "values": [round(used[p], 1) for p in periods]},
            ],
        },
        "type": "line",
    }
