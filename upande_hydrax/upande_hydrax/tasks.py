import frappe

from upande_hydrax.upande_hydrax.calin import WATER, CalinClient, enabled_servers


def _fetch_all_pages(calin, path, base_body, log_title, page_size=500):
    """POST to a Calin `/read` endpoint, following pageNumber until every row
    reported in result.total has been collected. Returns None (after logging
    and notifying) if the API reports a non-zero code on any page."""
    rows = []
    page_number = 1

    while True:
        body = {**base_body, "pageNumber": page_number, "pageSize": page_size}
        payload = calin.post(path, body, timeout=30)

        if payload.get("code") != 0:
            frappe.log_error(f"Calin Server {calin.name}: {payload}", log_title)
            frappe.msgprint(f"Sync from {calin.name} failed: {payload.get('reason')}")
            return None

        page_rows = payload["result"]["data"]
        rows.extend(page_rows)

        total = payload["result"].get("total") or 0
        if not page_rows or len(rows) >= total:
            break
        page_number += 1

    return rows


def _servers(api_type=None):
    """A client per enabled Calin Server (only those of api_type, if given)."""
    clients = [CalinClient(name) for name in enabled_servers()]
    return [c for c in clients if not api_type or c.api_type == api_type]


def _each_server(job, log_title, api_type=None):
    """Run job(client) for every enabled server; one server failing (down,
    bad password) is logged and never stops the others."""
    for calin in _servers(api_type):
        try:
            job(calin)
        except Exception:
            frappe.db.rollback()
            frappe.log_error(f"Calin Server {calin.name}\n{frappe.get_traceback()}", log_title)


@frappe.whitelist()
def sync_server(server: str):
    """Pull one server's meters and tokens now (the Calin Server form's button)."""
    frappe.only_for("System Manager")
    calin = CalinClient(server)
    _sync_dcus(calin)
    _sync_water_meters(calin)
    _sync_token_records(calin)


@frappe.whitelist()
def sync_all_dcus():
    _each_server(_sync_dcus, "DCU Sync Failed")


def _sync_dcus(calin):
    if not calin.is_water:
        return _sync_gateways(calin)

    loc_rows = _fetch_all_pages(calin, "/api/concentrator/read", {
        "concentratorId": None, "name": None, "lat": None, "lng": None, "remark": None,
        "createDateRange": None, "updateDateRange": None, "orderBy": "concentratorId asc",
        "searchTerm": None, **calin.company("Company")
    }, "DCU Location Fetch Failed")
    if loc_rows is None:
        return

    locations = {}
    for row in loc_rows:
        locations[row["concentratorId"]] = {
            "dcu_name": row.get("name"),
            "latitude": row.get("lat"),
            "longitude": row.get("lng")
        }

    status_rows = _fetch_all_pages(calin, "/api/concentratorOnlineStatus/read", {
        "lang": "en", "concentratorId": None, "status": None, "remark": None,
        "orderBy": "concentratorId asc", "searchTerm": None, **calin.company("Company")
    }, "DCU Status Fetch Failed")
    if status_rows is None:
        return

    statuses = {}
    for row in status_rows:
        statuses[row["concentratorId"]] = {
            "status": "Online" if row.get("status") else "Offline",
            "last_seen": frappe.utils.get_datetime(row["statusUpdateDate"]) if row.get("statusUpdateDate") else None
        }

    all_ids = set(locations.keys()) | set(statuses.keys())
    created, updated = 0, 0

    for dcu_id in all_ids:
        loc = locations.get(dcu_id, {})
        stat = statuses.get(dcu_id, {})
        has_location = loc.get("latitude") and loc.get("longitude")
        exists = frappe.db.exists("DCU", dcu_id)

        if not exists:
            doc = frappe.get_doc({
                "doctype": "DCU",
                "dcu_id": dcu_id,
                "dcu_name": loc.get("dcu_name") or dcu_id,
                "latitude": loc.get("latitude"),
                "longitude": loc.get("longitude"),
                "status": stat.get("status") or "Offline",
                "last_seen": stat.get("last_seen")
            })
            doc.insert(ignore_permissions=True)
            created += 1
        else:
            if has_location:
                doc = frappe.get_doc("DCU", dcu_id)
                doc.dcu_name = loc.get("dcu_name") or doc.dcu_name
                doc.latitude = loc.get("latitude")
                doc.longitude = loc.get("longitude")
                if stat:
                    doc.status = stat.get("status")
                    doc.last_seen = stat.get("last_seen")
                doc.save(ignore_permissions=True)
            elif stat:
                frappe.db.set_value("DCU", dcu_id, {
                    "status": stat.get("status"),
                    "last_seen": stat.get("last_seen")
                })
            updated += 1

    frappe.db.commit()
    frappe.msgprint(f"DCU sync from {calin.name}: {created} created, {updated} updated")


def _sync_gateways(calin):
    """Calin Prepay calls its DCUs gateways; save each one as a DCU, named by
    its gateway ID (the MAC address Calin shows)."""
    rows = _fetch_all_pages(calin, "/api/gateway/read", {
        "gateWayId": None, "gateWayName": None, "status": None, "remark": None,
        "createDateRange": None, "updateDateRange": None, "orderBy": "gateWayId asc", "searchTerm": None,
    }, "DCU Status Fetch Failed")
    if rows is None:
        return

    created, updated = 0, 0
    for row in rows:
        dcu_id = row.get("gateWayId")
        if not dcu_id:
            continue
        fields = {
            "dcu_name": row.get("gateWayName") or dcu_id,
            "status": "Online" if row.get("status") else "Offline",
        }
        # DCU.site_name links to a Site record, which is named by hash
        site = calin.server.default_site and frappe.db.get_value(
            "Site", {"site_name": calin.server.default_site}, "name"
        )
        if site:
            fields["site_name"] = site
        if frappe.db.exists("DCU", dcu_id):
            frappe.db.set_value("DCU", dcu_id, fields)
            updated += 1
        else:
            frappe.get_doc({"doctype": "DCU", "dcu_id": dcu_id, **fields}).insert(ignore_permissions=True)
            created += 1

    frappe.db.commit()
    frappe.msgprint(f"DCU sync from {calin.name}: {created} created, {updated} updated")


def ensure_house(customer_id, site=None):
    """Return the House whose number is this Calin customer ID, creating it if
    needed. Returns None when the meter has no customer ID."""
    house_number = (customer_id or "").strip()
    if not house_number:
        return None

    existing = frappe.db.get_value("House", {"house_number": house_number}, "name")
    if existing:
        return existing

    house = frappe.get_doc({
        "doctype": "House",
        "house_number": house_number,
        "calin_customer_id": house_number,
        "site": site,
        "status": "Active",
    })
    house.insert(ignore_permissions=True)
    return house.name


def ensure_customer(customer_id):
    """Make sure an ERPNext Customer named after the Calin customer ID exists.
    The paybill account number is that ID, and frappe_mpsa_payments only
    submits (and so only vends for) a payment whose account names a Customer.
    New ones match the 2026-10-27 import: Individual type and group."""
    customer_id = (customer_id or "").strip()
    if not customer_id or frappe.db.exists("Customer", customer_id) or frappe.db.exists(
        "Customer", {"customer_name": customer_id}
    ):
        return

    group = "Individual" if frappe.db.exists("Customer Group", "Individual") else (
        frappe.db.get_single_value("Selling Settings", "customer_group")
    )
    customer = frappe.new_doc("Customer")
    customer.customer_name = customer_id
    customer.customer_type = "Individual"
    customer.customer_group = group
    # Named by the ID whatever the site's naming setting, so the paybill
    # account number finds it
    customer.insert(ignore_permissions=True, set_name=customer_id)


@frappe.whitelist()
def sync_all_water_meters():
    _each_server(_sync_water_meters, "Water Meter Sync Failed")


def _sync_water_meters(calin):
    rows = _fetch_all_pages(calin, calin.paths["accounts"], {
        "customerId": None, "meterId": None, "tariffId": None, "remark": None,
        "createDateRange": None, "updateDateRange": None, "orderBy": "customerId asc",
        "searchTerm": None, **calin.company("Company")
    }, "Water Meter Sync Failed")
    if rows is None:
        return

    created, updated = 0, 0

    for row in rows:
        meter_id = row.get("meterId")
        if not meter_id:
            continue

        concentrator_id = row.get("concentratorId")
        dcu_link = concentrator_id if concentrator_id and frappe.db.exists("DCU", concentrator_id) else None

        updated_date = frappe.utils.get_datetime(row["updateDate"]) if row.get("updateDate") else None
        created_date = frappe.utils.get_datetime(row["createDate"]) if row.get("createDate") else None

        site = row.get("site") or calin.server.default_site
        fields = {
            "calin_server": calin.name,
            "calin_customer_id": row.get("customerId"),
            "customer_name": row.get("customerName"),
            "tariff_id": row.get("tariffId"),
            "meter_type": row.get("meterType"),
            "protocol_version": row.get("protocolVersion"),
            "site": site,
            "remark": row.get("remark"),
            "updated_date": updated_date,
            "created_date": created_date,
            "dcu": dcu_link
        }

        exists = frappe.db.exists("Water Meter", meter_id)
        ensure_customer(row.get("customerId"))

        # Staff look meters up by house (VV034, Yamin26), which is the Calin
        # customer ID; keep a house someone assigned by hand
        if not (exists and frappe.db.get_value("Water Meter", meter_id, "house_number")):
            fields["house_number"] = ensure_house(row.get("customerId"), site)

        if not exists:
            fields["doctype"] = "Water Meter"
            fields["meter_id"] = meter_id
            doc = frappe.get_doc(fields)
            doc.insert(ignore_permissions=True)
            created += 1
        else:
            frappe.db.set_value("Water Meter", meter_id, fields)
            updated += 1

    frappe.db.commit()
    frappe.msgprint(f"Water Meter sync from {calin.name}: {created} created, {updated} updated")


# Calin writes a day's reading the next day or later, so each hourly run
# re-reads the last week and picks up readings that arrived late
READING_SYNC_DAYS = 7
# Backfill asks Calin for this many days per request series, saving after each
BACKFILL_WINDOW_DAYS = 7


@frappe.whitelist()
def sync_all_meter_readings(days=READING_SYNC_DAYS):
    """Save Calin's daily readings for the last `days` days."""
    today = frappe.utils.getdate(frappe.utils.nowdate())
    created, updated, skipped = _sync_meter_readings(frappe.utils.add_days(today, -int(days)), today)
    _update_last_reading()
    frappe.msgprint(f"Meter Reading sync complete: {created} created, {updated} updated, {skipped} skipped")


def backfill_meter_readings(start_date, end_date=None):
    """Save every daily reading Calin holds from start_date to end_date (default
    today), a week at a time so a slow or failed request loses at most a week.
    Then rebuild daily consumption so the metered days take effect."""
    from upande_hydrax.upande_hydrax.consumption import rebuild

    start = frappe.utils.getdate(start_date)
    end = frappe.utils.getdate(end_date or frappe.utils.nowdate())
    totals = [0, 0, 0]

    window_start = start
    while window_start <= end:
        window_end = min(frappe.utils.add_days(window_start, BACKFILL_WINDOW_DAYS - 1), end)
        counts = _sync_meter_readings(window_start, window_end)
        totals = [a + b for a, b in zip(totals, counts)]
        window_start = frappe.utils.add_days(window_end, 1)

    _update_last_reading()
    rebuild(start, end)
    return dict(zip(("created", "updated", "skipped"), totals))


def _sync_meter_readings(start, end):
    """Fetch Calin's daily readings for start..end (both inclusive) and save one
    Meter Reading per meter per day, updating rows that already exist. A reading
    of -1 means the meter did not report that day; it is kept as Calin sent it.
    Only the Calin Water system keeps daily readings."""
    rows = []
    for calin in _servers(WATER):
        # Calin's range end is exclusive: [d, d] returns nothing, [d, d+1] returns day d
        server_rows = _fetch_all_pages(calin, "/api/dailydatawater/read", {
            "lang": "en", "meterId": None, "remark": None, "createDateRange": None,
            "currentDateRange": [str(start), str(frappe.utils.add_days(end, 1))],
            "updateDateRange": None, "orderBy": None, "searchTerm": None,
            **calin.company("Company")
        }, "Meter Reading Sync Failed")
        rows.extend(server_rows or [])
    if not rows:
        return 0, 0, 0

    known_meters = set(frappe.get_all("Water Meter", pluck="name"))
    existing = {
        (r.meter, r.reading_date): r.name
        for r in frappe.get_all(
            "Meter Reading",
            filters={"reading_date": ["between", [f"{start} 00:00:00", f"{end} 23:59:59"]]},
            fields=["name", "meter", "reading_date"],
        )
    }

    created, updated, skipped = 0, 0, 0

    for row in rows:
        meter_id = row.get("meterId")
        if not meter_id or meter_id not in known_meters or not row.get("currentDate"):
            skipped += 1
            continue

        reading_date = frappe.utils.get_datetime(row["currentDate"])
        updated_date = frappe.utils.get_datetime(row["updateDate"]) if row.get("updateDate") else None

        fields = {
            "customer_name": row.get("customerName"),
            "cumulative_reading": row.get("total"),
            "recharge_balance": row.get("currentRechargeBalance"),
            "total_recharge_balance": row.get("totalRechargeBalance"),
            "concentrator_id": row.get("concentratorId"),
            "remark": row.get("remark"),
            "valve_status": 1 if row.get("valveStatus") else 0,
            "magnetic_interference": 1 if row.get("magneticInterference") else 0,
            "battery_status": 1 if row.get("batteryStatus") else 0,
            "updated_date": updated_date
        }

        name = existing.get((meter_id, reading_date))
        if name:
            frappe.db.set_value("Meter Reading", name, fields, update_modified=False)
            updated += 1
        else:
            fields.update({"doctype": "Meter Reading", "meter": meter_id, "reading_date": reading_date})
            doc = frappe.get_doc(fields)
            doc.insert(ignore_permissions=True)
            existing[(meter_id, reading_date)] = doc.name
            created += 1

    frappe.db.commit()
    return created, updated, skipped


def _update_last_reading():
    """Copy each Water Meter's newest real reading onto the meter: "Last
    Synced" (its date), "Cumulative Reading" (m³ through the meter) and
    "Token Balance" (m³ of credit left on the meter, Calin's
    currentRechargeBalance). Days the meter sent -1 do not count, so a stale
    date flags a meter that has stopped reporting; a meter that never sent a
    real reading gets an empty date and 0."""
    frappe.db.sql("""
        UPDATE `tabWater Meter` wm
        LEFT JOIN (
            SELECT mr.meter, MAX(mr.reading_date) AS reading_date,
                MAX(mr.cumulative_reading) AS cumulative_reading, MAX(mr.recharge_balance) AS recharge_balance
            FROM `tabMeter Reading` mr
            JOIN (
                SELECT meter, MAX(reading_date) AS last_reading
                FROM `tabMeter Reading`
                WHERE cumulative_reading >= 0
                GROUP BY meter
            ) newest ON newest.meter = mr.meter AND newest.last_reading = mr.reading_date
            WHERE mr.cumulative_reading >= 0
            GROUP BY mr.meter
        ) r ON r.meter = wm.name
        SET wm.datetime_zrga = r.reading_date,
            wm.cumulative_reading = IFNULL(r.cumulative_reading, 0),
            wm.token_balance = IF(r.recharge_balance >= 0, r.recharge_balance, 0)
    """)
    frappe.db.commit()


def token_record_fields(row):
    """Map a Calin credit-water-token row (from the record read or from
    token generation) onto Token Record fields."""
    created_date = frappe.utils.get_datetime(row["createDate"]) if row.get("createDate") else None
    update_date = frappe.utils.get_datetime(row["updateDate"]) if row.get("updateDate") else None

    return {
        "customer_id": row.get("customerId"),
        "customer_name": row.get("customerName"),
        "tariff_id": row.get("tariffId"),
        "amount_paid": row.get("totalPaid"),
        "token": row.get("token"),
        "token_first": row.get("tokenFirst"),
        "token_second": row.get("tokenSecond"),
        "total_unit": row.get("totalUnit"),
        "repayment_amount": row.get("repaymentAmount"),
        "debt_remaining": row.get("debtRemaining"),
        "closing_balance": row.get("closingBalance"),
        "remark": row.get("remark"),
        "created_date": created_date,
        "updated_dat": update_date
    }


@frappe.whitelist()
def sync_all_token_records():
    _each_server(_sync_token_records, "Token Record Sync Failed")


def _sync_token_records(calin):
    from upande_hydrax.upande_hydrax.calin import water_shape

    body = {
        "receiptId": None, "customerId": None, "customerName": None,
        "meterId": None, "meterType": None, "tariffId": None, "remark": None, "token": None,
        "createDateRange": None, "updateDateRange": None, "orderBy": "receiptId desc",
        "searchTerm": None, **calin.company("Company")
    }
    if calin.is_water:
        body["status"] = True
    rows = _fetch_all_pages(calin, calin.paths["records"], body, "Token Record Sync Failed")
    if rows is None:
        return

    created, updated, skipped = 0, 0, 0

    for row in rows:
        meter_id = row.get("meterId")

        if not row.get("receiptId") or not meter_id:
            skipped += 1
            continue

        if not frappe.db.exists("Water Meter", meter_id):
            skipped += 1
            continue

        receipt_id = calin.record_name(row["receiptId"])
        fields = token_record_fields(water_shape(row))

        if not frappe.db.exists("Token Record", receipt_id):
            fields["doctype"] = "Token Record"
            fields["receipt_id"] = receipt_id
            fields["calin_server"] = calin.name
            fields["meter"] = meter_id
            doc = frappe.get_doc(fields)
            doc.insert(ignore_permissions=True)
            created += 1
        else:
            skipped += 1
            continue

    frappe.db.commit()
    frappe.msgprint(f"Token Record sync from {calin.name}: {created} created, {updated} updated, {skipped} skipped")
