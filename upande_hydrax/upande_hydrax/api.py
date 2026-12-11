from collections import Counter, defaultdict

import frappe

from upande_hydrax.upande_hydrax.sites import SITES, UNASSIGNED, site_group, site_sql

# Site of a token (tariff first, as Calin bills by it), of a meter, and of a
# Daily Water Consumption row; see sites.py
TOKEN_SITE = site_sql("tr.tariff_id", "wm.site")
METER_SITE = site_sql("wm.tariff_id", "wm.site")
USE_SITE = site_sql("wm.tariff_id", "dwc.site")

# A meter is online if its newest real reading is this recent. Calin posts a
# day's reading the next day, so yesterday's reading is the newest to expect.
REPORTING_WINDOW_DAYS = 2


def meter_reporting_status(last_reading):
    """Online, Offline or Never for a meter's newest real reading."""
    if not last_reading:
        return "Never"
    cutoff = frappe.utils.add_days(frappe.utils.nowdate(), -REPORTING_WINDOW_DAYS)
    return "Online" if frappe.utils.getdate(last_reading) >= frappe.utils.getdate(cutoff) else "Offline"


def _meters(site=None):
    """Water meters with their site, optionally only one site's."""
    meters = frappe.get_all(
        "Water Meter",
        fields=["name", "meter_id", "site", "tariff_id", "dcu", "status", "datetime_zrga",
                "house_number", "latitude", "longitude"],
    )
    for m in meters:
        m.site_group = site_group(m.site, m.tariff_id)
    return [m for m in meters if m.site_group == site] if site else meters


def _dcu_sites():
    """Each DCU's site: the site most of its meters belong to. DCU.site_name is
    not filled in, and the DCU names don't follow one pattern."""
    votes = defaultdict(Counter)
    for m in _meters():
        if m.dcu and m.site_group != UNASSIGNED:
            votes[m.dcu][m.site_group] += 1
    return {dcu: c.most_common(1)[0][0] for dcu, c in votes.items()}


def _site_series(rows, labels, site=None, digits=1):
    """Chart data from rows of (day, site, value): one dataset per site that has
    data, and the total per day under "values"."""
    by_site = defaultdict(lambda: defaultdict(float))
    for r in rows:
        by_site[r.site][str(r.day)] += float(r.value or 0)
    names = [n for n in SITES + [UNASSIGNED] if n in by_site and (not site or n == site)]
    datasets = [
        {"name": n, "values": [round(by_site[n].get(d, 0), digits) for d in labels]} for n in names
    ]
    return {
        "labels": labels,
        "datasets": datasets,
        "values": [round(sum(ds["values"][i] for ds in datasets), digits) for i in range(len(labels))],
    }


MAX_RANGE_DAYS = 366


def _day_labels(days=14, from_date=None, to_date=None):
    """Start date and one label per day: from_date to to_date when given,
    otherwise the last `days` days up to to_date or today."""
    getdate = frappe.utils.getdate
    end = getdate(to_date or frappe.utils.nowdate())
    start = getdate(from_date) if from_date else frappe.utils.add_days(end, -(int(days) - 1))
    if start > end:
        start, end = end, start
    count = min((end - start).days + 1, MAX_RANGE_DAYS)
    return start, [str(frappe.utils.add_days(start, i)) for i in range(count)]


def _reporting_counts():
    counts = {"Online": 0, "Offline": 0, "Never": 0}
    for m in _meters():
        if m.status == "Active":
            counts[meter_reporting_status(m.datetime_zrga)] += 1
    return counts


@frappe.whitelist()
def get_meters_online(filters=None):
    """Number card: active meters that sent a real reading recently."""
    return {"value": _reporting_counts()["Online"], "fieldtype": "Int"}


@frappe.whitelist()
def get_meters_offline(filters=None):
    """Number card: active meters with no recent real reading, including those
    that have never sent one."""
    counts = _reporting_counts()
    return {"value": counts["Offline"] + counts["Never"], "fieldtype": "Int"}


@frappe.whitelist()
def get_dashboard_summary(site: str = None):
    meters = _meters(site)
    dcu_site = _dcu_sites()
    dcus = frappe.get_all("DCU", fields=["name", "status"])
    if site:
        dcus = [d for d in dcus if dcu_site.get(d.name) == site]
    online_dcu = sum(1 for d in dcus if d.status == "Online")

    today = frappe.utils.nowdate()
    now = frappe.utils.now_datetime()
    params = {
        "today": today,
        "yesterday": frappe.utils.add_days(today, -1),
        "month_start": frappe.utils.get_first_day(today),
        # Revenue so far today is compared with yesterday up to the same time
        "same_time_yesterday": frappe.utils.add_days(now, -1),
        "site": site,
    }
    meter_cond = f" AND {METER_SITE} = %(site)s" if site else ""
    token_cond = f" AND {TOKEN_SITE} = %(site)s" if site else ""
    use_cond = f" AND {USE_SITE} = %(site)s" if site else ""

    # -1 means the meter did not report that day, so it is not a reading
    active_meters = frappe.db.sql(f"""
        SELECT COUNT(DISTINCT mr.meter) FROM `tabMeter Reading` mr
        LEFT JOIN `tabWater Meter` wm ON wm.name = mr.meter
        WHERE DATE(mr.reading_date) >= %(yesterday)s AND mr.cumulative_reading >= 0 {meter_cond}
    """, params)[0][0] or 0

    # Metered where the meters report, otherwise estimated from tokens (see consumption.py)
    total_consumption_today = frappe.db.sql(f"""
        SELECT SUM(dwc.daily_consumption) FROM `tabDaily Water Consumption` dwc
        LEFT JOIN `tabWater Meter` wm ON wm.name = dwc.meter_id
        WHERE dwc.date = %(today)s {use_cond}
    """, params)[0][0] or 0

    consumption_yesterday = frappe.db.sql(f"""
        SELECT SUM(dwc.daily_consumption) FROM `tabDaily Water Consumption` dwc
        LEFT JOIN `tabWater Meter` wm ON wm.name = dwc.meter_id
        WHERE dwc.date = %(yesterday)s {use_cond}
    """, params)[0][0] or 0

    revenue_same_time_yesterday = frappe.db.sql(f"""
        SELECT SUM(tr.amount_paid - IFNULL(tr.reversed_amount, 0))
        FROM `tabToken Record` tr
        LEFT JOIN `tabWater Meter` wm ON wm.name = tr.meter
        WHERE DATE(tr.created_date) = %(yesterday)s AND tr.created_date <= %(same_time_yesterday)s {token_cond}
    """, params)[0][0] or 0

    revenue_today, revenue_month = frappe.db.sql(f"""
        SELECT SUM(IF(DATE(tr.created_date) = %(today)s, (tr.amount_paid - IFNULL(tr.reversed_amount, 0)), 0)), SUM((tr.amount_paid - IFNULL(tr.reversed_amount, 0)))
        FROM `tabToken Record` tr
        LEFT JOIN `tabWater Meter` wm ON wm.name = tr.meter
        WHERE DATE(tr.created_date) >= %(month_start)s {token_cond}
    """, params)[0]

    return {
        "total_dcu": len(dcus),
        "online_dcu": online_dcu,
        "offline_dcu": len(dcus) - online_dcu,
        "total_meters": len(meters),
        "faulty_meters": sum(1 for m in meters if m.status == "Faulty"),
        "active_meters": active_meters,
        "total_consumption_today": round(total_consumption_today, 1),
        "consumption_yesterday": round(consumption_yesterday, 1),
        "revenue_same_time_yesterday": round(revenue_same_time_yesterday, 2),
        "revenue_today": round(revenue_today or 0, 2),
        "revenue_month": round(revenue_month or 0, 2)
    }


@frappe.whitelist()
def get_map_points(site: str = None):
    dcu_site = _dcu_sites()
    dcus_raw = frappe.db.get_all(
        "DCU",
        fields=["name", "dcu_id", "dcu_name", "latitude", "longitude", "status", "last_seen"],
        filters={"latitude": ["is", "set"], "longitude": ["is", "set"]}
    )
    dcus = [
        d for d in dcus_raw
        if str(d.get("latitude")).replace("°", "").strip() not in ("0", "0.0", "")
        and str(d.get("longitude")).replace("°", "").strip() not in ("0", "0.0", "")
        and (not site or dcu_site.get(d.name) == site)
    ]

    meters = [
        {"meter_id": m.meter_id, "latitude": m.latitude, "longitude": m.longitude,
         "house_number": m.house_number, "site": m.site_group, "status": m.status}
        for m in _meters(site)
        if m.latitude not in (None, 0, 0.0) and m.longitude not in (None, 0, 0.0)
    ]

    return {"dcus": dcus, "meters": meters}


@frappe.whitelist()
def get_site_list():
    """The sites that have meters, one name each (VV, Valley View and the other
    spellings come back as Valley View)."""
    found = {m.site_group for m in _meters()}
    return [{"site": s} for s in SITES if s in found]


@frappe.whitelist()
def get_consumption_trend(days: int = 14, site: str = None, from_date: str = None, to_date: str = None):
    """Water used per day in m³, one series per site. Metered where the meters
    report, otherwise estimated from tokens (see consumption.py).

    "readings" has, for each day, what the meters themselves reported that day
    (Calin's daily data; -1, not read, is left out): how many meters read, the
    sum of their cumulative readings and of the credit left on them."""
    start, labels = _day_labels(days, from_date, to_date)
    params = {"start": start, "end": labels[-1], "site": site}
    rows = frappe.db.sql(f"""
        SELECT dwc.date AS day, {USE_SITE} AS site, SUM(dwc.units_m3) AS value
        FROM `tabDaily Water Consumption` dwc
        LEFT JOIN `tabWater Meter` wm ON wm.name = dwc.meter_id
        WHERE dwc.date BETWEEN %(start)s AND %(end)s
        GROUP BY dwc.date, site
    """, params, as_dict=True)
    result = _site_series(rows, labels, site)

    site_cond = f" AND {METER_SITE} = %(site)s" if site else ""
    by_day = {
        str(r.day): r
        for r in frappe.db.sql(f"""
            SELECT DATE(mr.reading_date) AS day, COUNT(DISTINCT mr.meter) AS meters,
                SUM(mr.cumulative_reading) AS reading,
                SUM(IF(mr.recharge_balance >= 0, mr.recharge_balance, 0)) AS balance
            FROM `tabMeter Reading` mr
            LEFT JOIN `tabWater Meter` wm ON wm.name = mr.meter
            WHERE mr.cumulative_reading >= 0 AND DATE(mr.reading_date) BETWEEN %(start)s AND %(end)s {site_cond}
            GROUP BY DATE(mr.reading_date)
        """, params, as_dict=True)
    }
    result["readings"] = [
        {
            "meters": by_day[d].meters,
            "reading_m3": round(float(by_day[d].reading or 0), 1),
            "balance_m3": round(float(by_day[d].balance or 0), 1),
        } if d in by_day else None
        for d in labels
    ]
    return result


@frappe.whitelist()
def get_revenue_trend(days: int = 14, token_type: str = None, site: str = None,
                      from_date: str = None, to_date: str = None):
    """KES paid per day, one series per site."""
    start, labels = _day_labels(days, from_date, to_date)
    params = {"start": start, "end": labels[-1], "token_type": token_type}
    type_cond = " AND tr.type = %(token_type)s" if token_type else ""
    rows = frappe.db.sql(f"""
        SELECT DATE(tr.created_date) AS day, {TOKEN_SITE} AS site, SUM(tr.amount_paid - IFNULL(tr.reversed_amount, 0)) AS value
        FROM `tabToken Record` tr
        LEFT JOIN `tabWater Meter` wm ON wm.name = tr.meter
        WHERE tr.created_date IS NOT NULL AND DATE(tr.created_date) BETWEEN %(start)s AND %(end)s {type_cond}
        GROUP BY DATE(tr.created_date), site
    """, params, as_dict=True)
    return _site_series(rows, labels, site, digits=2)


@frappe.whitelist()
def get_recent_token_records(limit: int = 10, token_type: str = None, search: str = None, site: str = None):
    conds, params = ["1=1"], {"limit": int(limit)}
    if token_type:
        conds.append("tr.type = %(token_type)s")
        params["token_type"] = token_type
    if search:
        conds.append("(tr.customer_name LIKE %(like)s OR tr.house LIKE %(like)s"
                     " OR tr.meter LIKE %(like)s OR tr.receipt_id LIKE %(like)s)")
        params["like"] = f"%{search}%"
    if site:
        conds.append(f"{TOKEN_SITE} = %(site)s")
        params["site"] = site
    return frappe.db.sql(f"""
        SELECT tr.receipt_id, tr.customer_name, tr.house, tr.meter, tr.amount_paid, tr.token,
            tr.type, tr.created_date, {TOKEN_SITE} AS site
        FROM `tabToken Record` tr
        LEFT JOIN `tabWater Meter` wm ON wm.name = tr.meter
        WHERE {" AND ".join(conds)}
        ORDER BY tr.created_date DESC
        LIMIT %(limit)s
    """, params, as_dict=True)


@frappe.whitelist()
def assign_house_number(meter_id: str, house_number: str):
    house_number = (house_number or "").strip()
    if not house_number:
        frappe.throw("House number is required")

    meter = frappe.get_doc("Water Meter", meter_id)

    existing_house = frappe.db.exists("House", {"house_number": house_number})
    if existing_house and existing_house != meter.house_number:
        frappe.throw(f"House number '{house_number}' is already assigned to another house")

    if existing_house:
        house_name = existing_house
    else:
        house = frappe.get_doc({
            "doctype": "House",
            "house_number": house_number,
            "calin_customer_id": meter.calin_customer_id,
            "site": meter.site,
            "status": "Active"
        })
        house.insert()
        house_name = house.name

    meter.house_number = house_name
    meter.save()

    return {"house": house_name}


@frappe.whitelist()
def get_bought_vs_used(days: int = 30, site: str = None, house: str = None,
                       from_date: str = None, to_date: str = None):
    """Water bought (m3 loaded by tokens, on the day of purchase) against water
    used (Daily Water Consumption: metered where the meters report, estimated
    from tokens elsewhere), per day, per site and per house.

    "daily" has a row per day: m3 bought, tokens, KES paid, m3 used and how many
    houses' use was metered; for one house also its meter's reading and the
    credit left on it that day (when the meter reported)."""
    start_date, labels = _day_labels(days, from_date, to_date)
    params = {"start": start_date, "end": labels[-1], "site": site, "house": house}
    token_cond, use_cond = "", ""
    if site:
        token_cond += f" AND {TOKEN_SITE} = %(site)s"
        use_cond += f" AND {USE_SITE} = %(site)s"
    if house:
        token_cond += " AND tr.house = %(house)s"
        use_cond += " AND dwc.house = %(house)s"

    bought = frappe.db.sql(f"""
        SELECT DATE(tr.created_date) AS day, {TOKEN_SITE} AS site, IFNULL(tr.house, '') AS house,
            SUM(IF(IFNULL(tr.reversed_amount, 0) > 0, 0, tr.total_unit)) AS m3, SUM(tr.amount_paid - IFNULL(tr.reversed_amount, 0)) AS paid, SUM(tr.type <> 'Clear Credit') AS tokens,
            MAX(tr.created_date) AS last_token
        FROM `tabToken Record` tr
        LEFT JOIN `tabWater Meter` wm ON wm.name = tr.meter
        WHERE tr.is_preview = 0 AND DATE(tr.created_date) BETWEEN %(start)s AND %(end)s {token_cond}
        GROUP BY DATE(tr.created_date), site, IFNULL(tr.house, '')
    """, params, as_dict=True)
    used = frappe.db.sql(f"""
        SELECT dwc.date AS day, {USE_SITE} AS site, IFNULL(dwc.house, '') AS house,
            SUM(dwc.units_m3) AS m3, SUM(dwc.source = 'Metered') AS metered_days
        FROM `tabDaily Water Consumption` dwc
        LEFT JOIN `tabWater Meter` wm ON wm.name = dwc.meter_id
        WHERE dwc.date BETWEEN %(start)s AND %(end)s {use_cond}
        GROUP BY dwc.date, site, IFNULL(dwc.house, '')
    """, params, as_dict=True)

    bought_by_day, used_by_day = defaultdict(float), defaultdict(float)
    day_rows = defaultdict(lambda: frappe._dict(tokens=0, paid=0.0, houses_used=0, metered=0))
    sites = defaultdict(lambda: frappe._dict(bought=0.0, used=0.0, paid=0.0, tokens=0, houses=set()))
    houses = defaultdict(lambda: frappe._dict(
        site=None, bought=0.0, used=0.0, paid=0.0, tokens=0, last_token=None, metered_days=0))

    for r in bought:
        m3 = float(r.m3 or 0)
        bought_by_day[str(r.day)] += m3
        dr = day_rows[str(r.day)]
        dr.tokens += int(r.tokens or 0)
        dr.paid += float(r.paid or 0)
        st = sites[r.site]
        st.bought += m3
        st.paid += float(r.paid or 0)
        st.tokens += r.tokens
        if r.house:
            st.houses.add(r.house)
        h = houses[r.house]
        h.site = h.site or r.site
        h.bought += m3
        h.paid += float(r.paid or 0)
        h.tokens += r.tokens
        h.last_token = max(filter(None, (h.last_token, r.last_token)), default=None)

    for r in used:
        m3 = float(r.m3 or 0)
        used_by_day[str(r.day)] += m3
        dr = day_rows[str(r.day)]
        dr.houses_used += 1
        dr.metered += 1 if r.metered_days else 0
        sites[r.site].used += m3
        h = houses[r.house]
        h.site = h.site or r.site
        h.used += m3
        h.metered_days += int(r.metered_days or 0)

    house_rows = [
        {
            "house": name or None,
            "site": h.site,
            "bought": round(h.bought, 3),
            "used": round(h.used, 3),
            "paid": round(h.paid, 2),
            "tokens": h.tokens,
            "last_token": h.last_token,
            "metered_days": h.metered_days,
        }
        for name, h in houses.items()
    ]
    house_rows.sort(key=lambda h: (h["used"], h["bought"]), reverse=True)

    site_rows = [
        {
            "site": n,
            "bought": round(sites[n].bought, 1),
            "used": round(sites[n].used, 1),
            "paid": round(sites[n].paid, 2),
            "tokens": sites[n].tokens,
            "houses": len(sites[n].houses),
        }
        for n in SITES + [UNASSIGNED] if n in sites
    ]

    readings = {}
    if house:
        readings = {
            str(r.day): r
            for r in frappe.db.sql("""
                SELECT DATE(mr.reading_date) AS day, MAX(mr.cumulative_reading) AS reading,
                    MAX(mr.recharge_balance) AS balance
                FROM `tabMeter Reading` mr
                JOIN `tabWater Meter` wm ON wm.name = mr.meter
                WHERE wm.house_number = %(house)s AND mr.cumulative_reading >= 0
                    AND DATE(mr.reading_date) BETWEEN %(start)s AND %(end)s
                GROUP BY DATE(mr.reading_date)
            """, params, as_dict=True)
        }

    daily = []
    for d in labels:
        dr, rd = day_rows.get(d) or frappe._dict(tokens=0, paid=0.0, houses_used=0, metered=0), readings.get(d)
        daily.append({
            "day": d,
            "bought": round(bought_by_day.get(d, 0), 3),
            "tokens": dr.tokens,
            "paid": round(dr.paid, 2),
            "used": round(used_by_day.get(d, 0), 3),
            "houses_used": dr.houses_used,
            "metered": dr.metered,
            "reading": float(rd.reading) if rd else None,
            "balance": float(rd.balance) if rd and rd.balance is not None and rd.balance >= 0 else None,
        })

    return {
        "labels": labels,
        "bought": [round(bought_by_day.get(d, 0), 3) for d in labels],
        "used": [round(used_by_day.get(d, 0), 3) for d in labels],
        "sites": site_rows,
        "houses": house_rows,
        "daily": daily,
    }


# The RO log's borehole meter is cumulative; a jump bigger than this between two
# days is a meter swap or a typing error, not water pumped
MAX_PUMPED_PER_DAY_M3 = 1000


@frappe.whitelist()
def get_energy_and_pumping(days: int = 30, site: str = None, from_date: str = None, to_date: str = None):
    """Energy used, solar produced, water pumped and water sold per day, for one
    site or all, and kWh per m³ pumped and sold over the days that have both.

    - Energy used: the site's load from GoodWe (load_power_kw, logged every
      15 minutes), averaged over the day and times 24 h.
    - From the grid: the same for power drawn from the grid (negative grid_power_kw).
    - Solar: GoodWe's official daily total.
    - Pumped: the day's rise in the RO Daily Log borehole meter, when the day
      before was logged too.
    - Sold: m³ loaded by tokens."""
    start, labels = _day_labels(days, from_date, to_date)
    end = labels[-1]
    rows = defaultdict(lambda: defaultdict(lambda: frappe._dict(
        used_kwh=None, grid_kwh=None, solar_kwh=None, pumped_m3=None, sold_m3=0.0)))

    def add(day, st, field, value):
        if value is None or (site and st != site):
            return
        r = rows[str(day)][st]
        r[field] = (r[field] or 0) + float(value)

    if frappe.db.table_exists("GoodWe Daily Energy") and frappe.db.table_exists("Solar Site"):
        for r in frappe.db.sql("""
            SELECT e.energy_date AS day, s.site_name, SUM(e.energy_kwh) AS kwh
            FROM `tabGoodWe Daily Energy` e
            LEFT JOIN `tabSolar Site` s ON s.name = e.solar_site
            WHERE e.energy_date BETWEEN %(start)s AND %(end)s
            GROUP BY e.energy_date, s.site_name
        """, {"start": start, "end": end}, as_dict=True):
            add(r.day, site_group(r.site_name), "solar_kwh", r.kwh)

    if frappe.db.table_exists("GoodWe Reading") and frappe.db.table_exists("GoodWe Device"):
        # Both inverters log the same site load at the same time, so average per
        # timestamp first
        now = frappe.utils.now_datetime()
        for r in frappe.db.sql("""
            SELECT day, site_name, AVG(load_kw) AS load_kw, AVG(import_kw) AS import_kw, COUNT(*) AS n
            FROM (
                SELECT DATE(r.reading_time) AS day, s.site_name, r.reading_time,
                    AVG(r.load_power_kw) AS load_kw, AVG(GREATEST(-r.grid_power_kw, 0)) AS import_kw
                FROM `tabGoodWe Reading` r
                JOIN `tabGoodWe Device` d ON d.name = r.inverter
                LEFT JOIN `tabSolar Site` s ON s.name = d.solar_site
                WHERE r.reading_time >= %(start)s AND DATE(r.reading_time) <= %(end)s
                    AND IFNULL(r.is_stale, 0) = 0 AND r.load_power_kw IS NOT NULL
                GROUP BY DATE(r.reading_time), s.site_name, r.reading_time
            ) t
            GROUP BY day, site_name
        """, {"start": start, "end": end}, as_dict=True):
            hours = 24.0
            if str(r.day) == str(now.date()):
                hours = now.hour + now.minute / 60.0
            st = site_group(r.site_name)
            add(r.day, st, "used_kwh", (r.load_kw or 0) * hours)
            add(r.day, st, "grid_kwh", (r.import_kw or 0) * hours)

    if frappe.db.table_exists("RO Daily Log"):
        logs = frappe.db.sql("""
            SELECT site, log_date, borehole_meter FROM `tabRO Daily Log`
            WHERE log_date BETWEEN %(before)s AND %(end)s AND borehole_meter > 0
            ORDER BY site, log_date
        """, {"before": frappe.utils.add_days(start, -1), "end": end}, as_dict=True)
        for prev, cur in zip(logs, logs[1:]):
            if (cur.site == prev.site and (cur.log_date - prev.log_date).days == 1
                    and str(cur.log_date) >= str(start)):
                pumped = float(cur.borehole_meter) - float(prev.borehole_meter)
                if 0 <= pumped <= MAX_PUMPED_PER_DAY_M3:
                    add(cur.log_date, site_group(cur.site), "pumped_m3", pumped)

    for r in frappe.db.sql(f"""
        SELECT DATE(tr.created_date) AS day, {TOKEN_SITE} AS site,
            SUM(IF(IFNULL(tr.reversed_amount, 0) > 0, 0, tr.total_unit)) AS m3
        FROM `tabToken Record` tr
        LEFT JOIN `tabWater Meter` wm ON wm.name = tr.meter
        WHERE tr.is_preview = 0 AND DATE(tr.created_date) BETWEEN %(start)s AND %(end)s
        GROUP BY DATE(tr.created_date), site
    """, {"start": start, "end": end}, as_dict=True):
        add(r.day, r.site, "sold_m3", r.m3)

    fields = ("used_kwh", "grid_kwh", "solar_kwh", "pumped_m3", "sold_m3")
    series = {f: [] for f in fields}
    for d in labels:
        for f in fields:
            vals = [getattr(r, f) for r in rows[d].values() if getattr(r, f) is not None]
            series[f].append(round(sum(vals), 1) if vals else None)

    def ratio(num, den):
        # Pair energy and water within the same site and day: only some sites
        # have energy data, so dividing all-site sums would mix sites
        pairs, days = [], set()
        for d in labels:
            for r in rows[d].values():
                n, m = getattr(r, num), getattr(r, den)
                if n and m:
                    pairs.append((n, m))
                    days.add(d)
        total = sum(m for _, m in pairs)
        return (round(sum(n for n, _ in pairs) / total, 2) if total else None), len(days)

    per_pumped, days_pumped = ratio("used_kwh", "pumped_m3")
    per_sold, days_sold = ratio("used_kwh", "sold_m3")
    # Water efficiency: m³ sold for every m³ pumped, on the days a site logged
    # its borehole meter
    sold_per_pumped, days_sold_pumped = ratio("sold_m3", "pumped_m3")
    return {
        "labels": labels,
        **series,
        "totals": {f: round(sum(v for v in series[f] if v), 1) for f in fields},
        "kwh_per_m3_pumped": per_pumped,
        "days_with_kwh_and_pumped": days_pumped,
        "kwh_per_m3_sold": per_sold,
        "days_with_kwh_and_sold": days_sold,
        "sold_per_pumped_pct": round(sold_per_pumped * 100, 1) if sold_per_pumped is not None else None,
        "days_with_sold_and_pumped": days_sold_pumped,
    }


@frappe.whitelist()
def get_meter_balances(site: str = None):
    """What the meters themselves last reported (see tasks._update_last_reading):
    how many sent a real reading, when the newest one was, the m³ of credit
    left on them and the m³ they have counted in total."""
    meters = [m for m in _meters(site) if m.status == "Active"]
    names = [m.name for m in meters]
    reported = frappe.get_all(
        "Water Meter",
        filters={"name": ["in", names or [""]], "datetime_zrga": ["is", "set"]},
        fields=["name", "datetime_zrga", "token_balance", "cumulative_reading"],
    )
    latest = max((r.datetime_zrga for r in reported), default=None)
    recent_cutoff = frappe.utils.add_days(frappe.utils.nowdate(), -REPORTING_WINDOW_DAYS)
    recent = [r for r in reported if frappe.utils.getdate(r.datetime_zrga) >= frappe.utils.getdate(recent_cutoff)]
    return {
        "active_meters": len(meters),
        "meters_with_reading": len(reported),
        "meters_reporting_now": len(recent),
        "latest_reading": latest,
        "balance_m3": round(sum(r.token_balance or 0 for r in reported), 1),
        "balance_m3_reporting_now": round(sum(r.token_balance or 0 for r in recent), 1),
    }


@frappe.whitelist()
def get_inactive_houses(site: str = None, days: int = 14, limit: int = 200):
    """Houses whose meter hasn't had a paid token in `days` days, the ones that
    stopped most recently first. Without meter readings this is the best sign
    of a problem: a house that stops buying may have a fault, a leak or a
    bypass, or be empty. Houses that never bought are counted apart."""
    days = int(days)
    params = {"cutoff": frappe.utils.add_days(frappe.utils.nowdate(), -days), "site": site, "limit": int(limit)}
    site_cond = f" AND {METER_SITE} = %(site)s" if site else ""
    rows = frappe.db.sql(f"""
        SELECT wm.name AS meter, IFNULL(wm.house_number, wm.calin_customer_id) AS house,
            wm.customer_name, {METER_SITE} AS site,
            MAX(tr.created_date) AS last_bought,
            SUBSTRING_INDEX(GROUP_CONCAT(tr.amount_paid ORDER BY tr.created_date DESC), ',', 1) AS last_amount
        FROM `tabWater Meter` wm
        LEFT JOIN `tabToken Record` tr ON tr.meter = wm.name AND tr.is_preview = 0 AND tr.amount_paid > 0
        WHERE IFNULL(wm.status, '') != 'Inactive' {site_cond}
        GROUP BY wm.name
        HAVING last_bought IS NULL OR DATE(last_bought) < %(cutoff)s
    """, params, as_dict=True)

    today = frappe.utils.getdate(frappe.utils.nowdate())
    stopped = sorted((r for r in rows if r.last_bought), key=lambda r: r.last_bought, reverse=True)
    for r in stopped:
        r.days_since = (today - frappe.utils.getdate(r.last_bought)).days
        r.last_amount = frappe.utils.flt(r.last_amount)
    return {
        "days": days,
        "stopped_count": len(stopped),
        "never_count": sum(1 for r in rows if not r.last_bought),
        "stopped": stopped[: int(limit)],
    }


# Vend errors after which Calin may already have issued the token: retrying
# could sell it twice, so staff must check Calin first
UNSAFE_TO_RETRY = ("check Calin", "issued by Calin", "No response from Calin")


@frappe.whitelist()
def get_failed_payments(days: int = 30):
    """M-Pesa payments of the last `days` days that bought no token: submitted
    ones whose vend failed (with Calin's reason and whether a retry is safe),
    and ones still in draft because they matched no customer. A payment that
    only paid the service charge leaves nothing unallocated and isn't listed."""
    frappe.has_permission("Mpesa C2B Payment Register", "read", throw=True)
    since = frappe.utils.add_days(frappe.utils.nowdate(), -int(days))
    rows = frappe.db.sql("""
        SELECT c.name, c.transid, c.billrefnumber, c.transamount, c.full_name, c.docstatus, c.creation,
            pe.unallocated_amount
        FROM `tabMpesa C2B Payment Register` c
        LEFT JOIN `tabToken Record` tr ON tr.mpesa_receipt_number = c.transid
        LEFT JOIN `tabPayment Entry` pe ON pe.name = c.payment_entry
        WHERE c.creation >= %(since)s AND c.docstatus < 2 AND tr.name IS NULL
        ORDER BY c.creation DESC
    """, {"since": since}, as_dict=True)

    failed = []
    for r in rows:
        if r.docstatus == 1 and r.unallocated_amount is not None and r.unallocated_amount <= 0:
            continue
        if r.docstatus == 0:
            r.reason = "Not matched to a customer; open it and set the customer"
            r.can_retry = False
        else:
            error = frappe.db.sql("""
                SELECT error FROM `tabError Log`
                WHERE method = 'Calin Token Vend Error' AND creation >= %(since)s AND error LIKE %(like)s
                ORDER BY creation DESC LIMIT 1
            """, {"since": r.creation, "like": f"C2B {r.name},%"})
            text = error[0][0] if error else ""
            # The reason is on the line after "C2B ..., M-Pesa ..., KES ..., account ..."
            lines = [ln for ln in text.splitlines() if ln.strip()]
            r.reason = (lines[1] if len(lines) > 1 else "No token yet; the vend may still be running")[:200]
            r.can_retry = not any(flag in text for flag in UNSAFE_TO_RETRY)
        failed.append(r)
    return failed
