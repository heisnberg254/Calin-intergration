"""Which meters are sending readings to Calin, and since when they have not."""

import frappe
from frappe.utils import date_diff, nowdate

from upande_hydrax.upande_hydrax.api import REPORTING_WINDOW_DAYS, meter_reporting_status
from upande_hydrax.upande_hydrax.sites import site_group


def execute(filters=None):
    filters = frappe._dict(filters or {})
    today = nowdate()

    meters = frappe.get_all(
        "Water Meter",
        filters={"status": "Active"},
        fields=["name", "house_number", "site", "tariff_id", "dcu", "datetime_zrga"],
        order_by="name asc",
    )

    data = []
    for m in meters:
        site = site_group(m.site, m.tariff_id)
        status = meter_reporting_status(m.datetime_zrga)
        if filters.site and site != filters.site:
            continue
        if filters.reporting == "Online" and status != "Online":
            continue
        if filters.reporting == "Offline" and status == "Online":
            continue
        data.append({
            "meter": m.name,
            "house": m.house_number,
            "site": site,
            "dcu": m.dcu,
            "reporting": status,
            "last_reading": m.datetime_zrga,
            "days_silent": date_diff(today, m.datetime_zrga) if m.datetime_zrga else None,
        })

    columns = [
        {"fieldname": "meter", "label": "Meter", "fieldtype": "Link", "options": "Water Meter", "width": 130},
        {"fieldname": "house", "label": "House", "fieldtype": "Link", "options": "House", "width": 110},
        {"fieldname": "site", "label": "Site", "fieldtype": "Data", "width": 110},
        {"fieldname": "dcu", "label": "DCU", "fieldtype": "Link", "options": "DCU", "width": 110},
        {"fieldname": "reporting", "label": "Reporting", "fieldtype": "Data", "width": 100},
        {"fieldname": "last_reading", "label": "Last real reading", "fieldtype": "Datetime", "width": 160},
        {"fieldname": "days_silent", "label": "Days without a reading", "fieldtype": "Int", "width": 160},
    ]

    online = sum(1 for d in data if d["reporting"] == "Online")
    summary = [
        {"label": "Online", "value": online, "indicator": "Green", "datatype": "Int"},
        {"label": "Offline", "value": len(data) - online, "indicator": "Red", "datatype": "Int"},
    ]
    message = (
        f"Online means a real reading in the last {REPORTING_WINDOW_DAYS} days. "
        "Days the meter sent -1 to Calin do not count as readings."
    )
    return columns, data, message, None, summary
