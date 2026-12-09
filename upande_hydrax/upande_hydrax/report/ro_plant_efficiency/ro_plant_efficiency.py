"""RO plant per site per day: raw water in, permeate, reject, the water
balance, recovery, water sold, quality, pressure, energy per m³ and whether
CIP is due. Days with no log are listed too, since missing logs are what
stop these numbers being worked out. See ro_log.py for each measure."""

from collections import defaultdict

import frappe
from frappe.utils import add_days, date_diff, getdate

from upande_hydrax.upande_hydrax import ro_log
from upande_hydrax.upande_hydrax.api import TOKEN_SITE, get_energy_and_pumping
from upande_hydrax.upande_hydrax.sites import site_group

SITES = ("Valley View", "Yamin")


def execute(filters=None):
    filters = frappe._dict(filters or {})
    end = getdate(filters.to_date or frappe.utils.nowdate())
    start = getdate(filters.from_date or add_days(end, -29))
    if date_diff(end, start) > 366:
        frappe.throw("Pick at most a year.")
    sites = [filters.site] if filters.site else list(SITES)
    days = [add_days(start, i) for i in range(date_diff(end, start) + 1)]

    logs = defaultdict(list)
    for log in frappe.get_all(
        "RO Daily Log",
        filters={"log_date": ["between", [add_days(start, -ro_log.BASELINE_DAYS - 1), end]]},
        fields=["*"],
        order_by="log_date asc",
    ):
        logs[site_group(log.site)].append(log)

    sold = defaultdict(float)
    for r in frappe.db.sql(f"""
        SELECT DATE(tr.created_date) AS day, {TOKEN_SITE} AS site,
            SUM(IF(IFNULL(tr.reversed_amount, 0) > 0, 0, tr.total_unit)) AS m3
        FROM `tabToken Record` tr
        LEFT JOIN `tabWater Meter` wm ON wm.name = tr.meter
        WHERE tr.is_preview = 0 AND DATE(tr.created_date) BETWEEN %(start)s AND %(end)s
        GROUP BY DATE(tr.created_date), site
    """, {"start": start, "end": end}, as_dict=True):
        sold[(r.site, str(r.day))] += float(r.m3 or 0)

    data = []
    for site in sites:
        energy = get_energy_and_pumping(site=site, from_date=str(start), to_date=str(end))
        kwh = dict(zip(energy["labels"], energy["used_kwh"]))

        by_day, history, prev = {}, [], None
        for log in logs.get(site, []):
            consecutive = prev and date_diff(log.log_date, prev.log_date) == 1
            m = ro_log.measures(log, ro_log._f(prev.borehole_meter) if consecutive else None)
            recent = [(h, l) for h, l in history if date_diff(log.log_date, l.log_date) <= ro_log.BASELINE_DAYS]
            due, reason = ro_log.cip_check(log, m, recent)
            by_day[str(log.log_date)] = (log, m, due, reason)
            history = [] if frappe.utils.cint(log.get("cip_done")) else history + [(m, log)]
            prev = log

        for day in days:
            d = str(day)
            day_kwh, day_sold = kwh.get(d), sold.get((site, d)) or None
            row = {"date": day, "site": site, "sold_m3": round(day_sold, 1) if day_sold else None,
                   "kwh": round(day_kwh, 1) if day_kwh else None}
            if d not in by_day:
                row.update(status="Not logged", issues="No RO log for this day")
                data.append(row)
                continue
            log, m, due, reason = by_day[d]
            issues = list(m.checks) + ([reason] if due else [])
            if not log.permeate_m3 and not log.reject_m3:
                issues.append("Permeate and reject not filled in")
            if m.raw_water_m3 is None and not m.checks:
                issues.append("No borehole reading" if not log.borehole_meter
                              else "No log the day before, so raw water in can't be worked out")
            row.update({
                "log": log.name,
                "raw_water_m3": m.raw_water_m3,
                "permeate_m3": ro_log._f(log.permeate_m3),
                "reject_m3": ro_log._f(log.reject_m3),
                "total_out_m3": m.total_out_m3,
                "balance_gap_pct": m.balance_gap_pct,
                "recovery_pct": m.recovery_pct,
                "sold_pct_of_permeate": (round(100 * day_sold / float(log.permeate_m3), 1)
                                         if day_sold and log.permeate_m3 else None),
                "feed_tds": ro_log._f(log.get("feed_tds")),
                "permeate_tds": ro_log._f(log.get("permeate_tds")),
                "salt_rejection_pct": m.salt_rejection_pct,
                "differential_pressure_bar": m.differential_pressure_bar,
                "kwh_per_m3_pumped": round(day_kwh / m.raw_water_m3, 2) if day_kwh and m.raw_water_m3 else None,
                "status": "CIP due" if due else ("Check" if issues else "OK"),
                "issues": "; ".join(issues) or None,
            })
            data.append(row)

    summary = _summary(data, len(days) * len(sites))
    if filters.only_issues:
        data = [r for r in data if r["status"] != "OK"]
    data.sort(key=lambda r: (r["site"], r["date"]))
    return _columns(), data, _message(), _chart(data), summary


def _summary(data, day_count):
    logged = [r for r in data if r["status"] != "Not logged"]

    def total(k, rows=logged):
        return sum(r.get(k) or 0 for r in rows)

    both = [r for r in logged if r.get("permeate_m3") and r.get("reject_m3")]
    perm, rej = total("permeate_m3", both), total("reject_m3", both)
    paired = [r for r in logged if r.get("kwh") and r.get("raw_water_m3")]
    kwh_per = round(total("kwh", paired) / total("raw_water_m3", paired), 2) if paired else None
    cip = sum(1 for r in data if r["status"] == "CIP due")
    return [
        {"value": f"{len(logged)} of {day_count}", "label": "Days logged", "datatype": "Data",
         "indicator": "Green" if len(logged) == day_count else "Orange"},
        {"value": round(total("raw_water_m3")), "label": "Raw water in (m³)", "datatype": "Float"},
        {"value": round(total("permeate_m3")), "label": "Permeate (m³)", "datatype": "Float"},
        {"value": round(100 * perm / (perm + rej), 1) if perm + rej else None, "label": "Recovery %", "datatype": "Percent"},
        {"value": round(sum(r.get("sold_m3") or 0 for r in data)), "label": "Sold (m³)", "datatype": "Float"},
        {"value": kwh_per, "label": f"kWh per m³ pumped ({len(paired)} days)", "datatype": "Float",
         "indicator": "Red" if kwh_per and kwh_per > 2.1 else "Green"},
        {"value": cip, "label": "Days CIP due", "datatype": "Int", "indicator": "Red" if cip else "Green"},
    ]


def _chart(data):
    rows = [r for r in data if r["status"] != "Not logged"]
    if not rows:
        return None
    labels = [f"{r['date']} {r['site'][:2]}" if len({x['site'] for x in rows}) > 1 else str(r["date"]) for r in rows]
    return {
        "data": {
            "labels": labels,
            "datasets": [
                {"name": "Permeate (m³)", "values": [r.get("permeate_m3") or 0 for r in rows], "chartType": "bar"},
                {"name": "Reject (m³)", "values": [r.get("reject_m3") or 0 for r in rows], "chartType": "bar"},
                {"name": "Raw water in (m³)", "values": [r.get("raw_water_m3") or 0 for r in rows], "chartType": "line"},
            ],
        },
        "type": "axis-mixed",
        "barOptions": {"stacked": 1},
        "colors": ["#3b82f6", "#f59e0b", "#10b981"],
    }


def _columns():
    return [
        {"fieldname": "date", "label": "Date", "fieldtype": "Date", "width": 95},
        {"fieldname": "site", "label": "Site", "fieldtype": "Data", "width": 95},
        {"fieldname": "status", "label": "Status", "fieldtype": "Data", "width": 100},
        {"fieldname": "raw_water_m3", "label": "Raw water in (m³)", "fieldtype": "Float", "precision": 1, "width": 120},
        {"fieldname": "permeate_m3", "label": "Permeate (m³)", "fieldtype": "Float", "precision": 1, "width": 105},
        {"fieldname": "reject_m3", "label": "Reject (m³)", "fieldtype": "Float", "precision": 1, "width": 95},
        {"fieldname": "total_out_m3", "label": "Permeate + reject", "fieldtype": "Float", "precision": 1, "width": 120},
        {"fieldname": "balance_gap_pct", "label": "Off by %", "fieldtype": "Float", "precision": 1, "width": 80},
        {"fieldname": "recovery_pct", "label": "Recovery %", "fieldtype": "Percent", "width": 90},
        {"fieldname": "sold_m3", "label": "Sold (m³)", "fieldtype": "Float", "precision": 1, "width": 90},
        {"fieldname": "sold_pct_of_permeate", "label": "Sold ÷ permeate %", "fieldtype": "Percent", "width": 120},
        {"fieldname": "feed_tds", "label": "Feed TDS", "fieldtype": "Float", "precision": 0, "width": 80},
        {"fieldname": "permeate_tds", "label": "Permeate TDS", "fieldtype": "Float", "precision": 0, "width": 100},
        {"fieldname": "salt_rejection_pct", "label": "Salt rejection %", "fieldtype": "Percent", "width": 110},
        {"fieldname": "differential_pressure_bar", "label": "ΔP (bar)", "fieldtype": "Float", "precision": 2, "width": 80},
        {"fieldname": "kwh", "label": "kWh", "fieldtype": "Float", "precision": 0, "width": 75},
        {"fieldname": "kwh_per_m3_pumped", "label": "kWh per m³ pumped", "fieldtype": "Float", "precision": 2, "width": 130},
        {"fieldname": "issues", "label": "To check", "fieldtype": "Data", "width": 320},
        {"fieldname": "log", "label": "Log", "fieldtype": "Link", "options": "RO Daily Log", "width": 150},
    ]


def _message():
    return (
        "Raw water in is the borehole meter minus the day before's log, so it needs a reading every day. "
        f"Permeate + reject should match it; more than {ro_log.BALANCE_TOLERANCE_PCT}% off is flagged. "
        "Recovery = permeate ÷ (permeate + reject). Sold is from tokens. kWh is the site's GoodWe load "
        "(Valley View only). CIP is due when, against the site's usual since its last CIP, differential "
        "pressure rises 15%, recovery falls 10% or salt passage rises 10%."
    )
