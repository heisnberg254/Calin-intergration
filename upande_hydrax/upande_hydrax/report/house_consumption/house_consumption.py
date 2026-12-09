"""Water per house: what each house used, bought and paid in a period or per
month, what its meter read and the credit left on it, with the houses worth
checking flagged. The monthly per-house sheet, built from Hydrax's own data.

Used comes from Daily Water Consumption: metered (the day's reading minus the
day before) where the meter reported, otherwise estimated from tokens (see
consumption.py). Bought and paid come from Token Records, by purchase date.
Readings are Calin's daily cumulative readings; -1 (not read) is ignored."""

from collections import defaultdict
from statistics import median

import frappe
from frappe.utils import add_days, date_diff, getdate, nowdate

from upande_hydrax.upande_hydrax.sites import site_group

# A house's average daily use this many times its site's median is flagged
HIGH_USE_FACTOR = 2.0
# Looking back this far for earlier purchases, to tell "stopped buying" from "never bought"
LOOKBACK_DAYS = 90
# Metered use above bought by more than this (m³) is flagged
OVERUSE_TOLERANCE_M3 = 0.5

# A period this long without a token is worth a look; most houses buy every ~5 days
NO_TOKEN_MIN_DAYS = 14
STOPPED = "Stopped buying"
NEVER = "Never bought"
HIGH = "High use"
OVERUSE = "Used more than bought"


def execute(filters=None):
    filters = frappe._dict(filters or {})
    end = getdate(filters.to_date or nowdate())
    start = getdate(filters.from_date or add_days(end, -29))
    monthly = filters.group_by == "Month"

    def period(day):
        day = getdate(day)
        return day.strftime("%Y-%m") if monthly else f"{start} to {end}"

    meters = {}
    for m in frappe.get_all(
        "Water Meter",
        fields=["name", "house_number", "customer_name", "site", "tariff_id", "status",
                "token_balance", "cumulative_reading", "datetime_zrga"],
    ):
        m.site_group = site_group(m.site, m.tariff_id)
        if filters.site and m.site_group != filters.site:
            continue
        if filters.house and m.house_number != filters.house:
            continue
        meters[m.name] = m
    if not meters:
        return _columns(monthly), [], None, None, None

    names = list(meters)
    params = {"start": start, "end": end, "meters": names}
    rows = defaultdict(lambda: frappe._dict(
        used_m3=0.0, metered_m3=0.0, bought_m3=0.0, paid_kes=0.0, refunded_kes=0.0, credits=0, tokens=0,
        first_reading=None, last_reading=None, first_balance=None,
    ))

    for r in frappe.db.sql("""
        SELECT meter_id, date, source, SUM(units_m3) AS m3
        FROM `tabDaily Water Consumption`
        WHERE date BETWEEN %(start)s AND %(end)s AND meter_id IN %(meters)s
        GROUP BY meter_id, date, source
    """, params, as_dict=True):
        row = rows[(r.meter_id, period(r.date))]
        row.used_m3 += float(r.m3 or 0)
        if r.source == "Metered":
            row.metered_m3 += float(r.m3 or 0)

    for r in frappe.db.sql("""
        SELECT meter, DATE(created_date) AS day,
            SUM(IF(IFNULL(reversed_amount, 0) > 0, 0, total_unit)) AS m3,
            SUM(amount_paid - IFNULL(reversed_amount, 0)) AS paid, SUM(IFNULL(reversed_amount, 0)) AS refunded,
            SUM(type = 'Credit Generated') AS credits, SUM(type <> 'Clear Credit') AS n
        FROM `tabToken Record`
        WHERE is_preview = 0 AND DATE(created_date) BETWEEN %(start)s AND %(end)s AND meter IN %(meters)s
        GROUP BY meter, DATE(created_date)
    """, params, as_dict=True):
        row = rows[(r.meter, period(r.day))]
        row.bought_m3 += float(r.m3 or 0)
        row.paid_kes += float(r.paid or 0)
        row.refunded_kes += float(r.refunded or 0)
        row.credits += int(r.credits or 0)
        row.tokens += int(r.n or 0)

    for r in frappe.db.sql("""
        SELECT meter, DATE(reading_date) AS day, MAX(cumulative_reading) AS reading,
            MAX(recharge_balance) AS balance
        FROM `tabMeter Reading`
        WHERE cumulative_reading >= 0 AND DATE(reading_date) BETWEEN %(start)s AND %(end)s
            AND meter IN %(meters)s
        GROUP BY meter, DATE(reading_date)
        ORDER BY meter, day
    """, params, as_dict=True):
        row = rows[(r.meter, period(r.day))]
        if row.first_reading is None:
            row.first_reading = float(r.reading)
            row.first_balance = float(r.balance) if r.balance is not None and r.balance >= 0 else None
        row.last_reading = float(r.reading)

    bought_before = set(frappe.db.sql_list("""
        SELECT DISTINCT meter FROM `tabToken Record`
        WHERE is_preview = 0 AND DATE(created_date) BETWEEN %(before)s AND %(start)s
            AND meter IN %(meters)s
    """, {**params, "before": add_days(start, -LOOKBACK_DAYS)}))

    # Every active meter appears, even with nothing in the period: a silent
    # house is the point of the sheet
    if not monthly:
        for name, m in meters.items():
            if m.status == "Active":
                rows[(name, period(start))]
    days = max(1, date_diff(end, start) + 1)

    data = []
    for (meter, when), r in rows.items():
        m = meters[meter]
        span = days if not monthly else _days_in(when, start, end)
        data.append({
            "period": when,
            "house": m.house_number,
            "site": m.site_group,
            "meter": meter,
            "customer_name": m.customer_name,
            "used_m3": round(r.used_m3, 2),
            "metered_pct": round(100 * r.metered_m3 / r.used_m3) if r.used_m3 else None,
            "litres_per_day": round(1000 * r.used_m3 / span),
            "bought_m3": round(r.bought_m3, 2),
            "tokens": r.tokens,
            "paid_kes": round(r.paid_kes),
            "refunded_kes": round(r.refunded_kes) or None,
            "credits": r.credits or None,
            "first_reading": r.first_reading,
            "last_reading": r.last_reading,
            "metered_use_m3": (
                round(r.last_reading - r.first_reading, 2) if r.first_reading is not None else None
            ),
            "balance_m3": m.token_balance if m.datetime_zrga else None,
            "balance_date": getdate(m.datetime_zrga) if m.datetime_zrga else None,
            "_start_credit": r.first_balance,
            "_span": span,
        })

    _flag(data, bought_before, monthly)
    if filters.only_flagged:
        data = [d for d in data if d["flag"]]
    data.sort(key=lambda d: (d["period"], d["site"] or "", d["house"] or "", d["meter"]))
    for d in data:
        d.pop("_start_credit")
        d.pop("_span")

    return _columns(monthly), data, _message(data), None, _summary(data)


def _days_in(month, start, end):
    first = getdate(f"{month}-01")
    last = getdate(frappe.utils.get_last_day(first))
    return max(1, date_diff(min(last, end), max(first, start)) + 1)


def _flag(data, bought_before, monthly):
    """Mark the houses worth a look: stopped buying, never bought, much higher
    use than the site's usual house, or metered use above what was bought."""
    by_site = defaultdict(list)
    for d in data:
        if d["litres_per_day"]:
            by_site[(d["period"], d["site"])].append(d["litres_per_day"])
    medians = {k: median(v) for k, v in by_site.items() if v}

    for d in data:
        flags = []
        if not d["tokens"] and d["_span"] >= NO_TOKEN_MIN_DAYS:
            flags.append(STOPPED if d["meter"] in bought_before or d["used_m3"] else NEVER)
        site_median = medians.get((d["period"], d["site"]))
        if site_median and d["litres_per_day"] > HIGH_USE_FACTOR * site_median:
            flags.append(HIGH)
        # A meter can only pass the credit it held at its first reading plus what
        # was bought after; more than that through the meter needs explaining
        if (d["metered_use_m3"] is not None and d["_start_credit"] is not None
                and d["metered_use_m3"] > d["_start_credit"] + d["bought_m3"] + OVERUSE_TOLERANCE_M3):
            flags.append(OVERUSE)
        d["flag"] = ", ".join(flags) or None


def _columns(monthly):
    cols = [
        {"fieldname": "period", "label": "Month" if monthly else "Period", "fieldtype": "Data", "width": 90 if monthly else 190},
        {"fieldname": "house", "label": "House", "fieldtype": "Link", "options": "House", "width": 90},
        {"fieldname": "site", "label": "Site", "fieldtype": "Data", "width": 100},
        {"fieldname": "customer_name", "label": "Customer", "fieldtype": "Data", "width": 150},
        {"fieldname": "used_m3", "label": "Used (m³)", "fieldtype": "Float", "precision": 2, "width": 95},
        {"fieldname": "metered_pct", "label": "Metered %", "fieldtype": "Percent", "width": 90},
        {"fieldname": "litres_per_day", "label": "Litres / day", "fieldtype": "Int", "width": 95},
        {"fieldname": "bought_m3", "label": "Bought (m³)", "fieldtype": "Float", "precision": 2, "width": 100},
        {"fieldname": "tokens", "label": "Tokens", "fieldtype": "Int", "width": 70},
        {"fieldname": "paid_kes", "label": "Paid, net (KES)", "fieldtype": "Currency", "width": 115},
        {"fieldname": "refunded_kes", "label": "Refunded (KES)", "fieldtype": "Currency", "width": 110},
        {"fieldname": "credits", "label": "Credits given", "fieldtype": "Int", "width": 95},
        {"fieldname": "first_reading", "label": "First reading", "fieldtype": "Float", "precision": 1, "width": 105},
        {"fieldname": "last_reading", "label": "Last reading", "fieldtype": "Float", "precision": 1, "width": 105},
        {"fieldname": "metered_use_m3", "label": "Reading change (m³)", "fieldtype": "Float", "precision": 2, "width": 130},
        {"fieldname": "balance_m3", "label": "Balance on meter (m³)", "fieldtype": "Float", "precision": 2, "width": 140},
        {"fieldname": "balance_date", "label": "Balance as of", "fieldtype": "Date", "width": 100},
        {"fieldname": "flag", "label": "Check", "fieldtype": "Data", "width": 190},
        {"fieldname": "meter", "label": "Meter", "fieldtype": "Link", "options": "Water Meter", "width": 115},
    ]
    return cols


def _summary(data):
    if not data:
        return None
    used = sum(d["used_m3"] for d in data)
    bought = sum(d["bought_m3"] for d in data)
    flagged = sum(1 for d in data if d["flag"])
    return [
        {"value": round(used, 1), "label": "Used (m³)", "datatype": "Float"},
        {"value": round(bought, 1), "label": "Bought (m³)", "datatype": "Float"},
        {"value": round(sum(d["paid_kes"] for d in data)), "label": "Paid, net (KES)", "datatype": "Currency"},
        {"value": round(sum(d["refunded_kes"] or 0 for d in data)), "label": "Refunded (KES)", "datatype": "Currency"},
        {"value": flagged, "label": "Houses to check", "datatype": "Int",
         "indicator": "Orange" if flagged else "Green"},
    ]


def _message(data):
    return (
        "Used is metered where the meter reported on two days in a row (Metered %), otherwise estimated "
        "from tokens. First/last reading and the balance come from Calin's daily readings and stay empty "
        "for meters that send none. Checks: Stopped buying (no token for "
        f"{NO_TOKEN_MIN_DAYS}+ days after buying before), Never bought, High use (over {HIGH_USE_FACTOR:g}× the site's median litres a day), "
        "Used more than bought (the meter's reading rose by more than its credit at the first reading "
        "plus what was bought)."
    )
