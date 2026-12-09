"""Checks on the RO Daily Log (a GoodWe-app doctype; the extra fields come
from this app's Custom Field fixtures).

On every save, and in the RO Plant Efficiency report:
- Raw water in = today's borehole meter minus the previous day's log.
- Water balance: permeate + reject should equal the raw water in. More than
  BALANCE_TOLERANCE_PCT off either way is flagged (a misread meter or a leak).
- Recovery = permeate / (permeate + reject).
- Salt rejection = 1 - permeate TDS / feed TDS.
- Differential pressure = feed pressure - reject pressure.
- CIP due: compared with the median of the site's logs since its last CIP
  (up to BASELINE_DAYS back, at least BASELINE_MIN_DAYS of them), the
  standard membrane-cleaning signs: differential pressure up 15%, recovery
  down 10%, or salt passage up 10%."""

from statistics import median

import frappe
from frappe.utils import add_days, getdate

from upande_hydrax.upande_hydrax.sites import site_group

BALANCE_TOLERANCE_PCT = 10
BASELINE_DAYS = 30
BASELINE_MIN_DAYS = 5
DP_RISE = 1.15
RECOVERY_DROP = 0.90
SALT_PASSAGE_RISE = 1.10
MAX_RAW_PER_DAY_M3 = 1000


def _f(v):
    return float(v) if v not in (None, "") else None


def measures(log, prev_borehole=None):
    """What one day's log works out to. `log` is a dict or doc; a missing
    input leaves the measures that need it as None."""
    g = (lambda k: _f(log.get(k)))
    borehole, permeate, reject = g("borehole_meter"), g("permeate_m3"), g("reject_m3")
    m = frappe._dict(raw_water_m3=None, total_out_m3=None, balance_gap_pct=None, recovery_pct=None,
                     salt_rejection_pct=None, differential_pressure_bar=None, sold_pct_of_permeate=None,
                     checks=[])

    if borehole and prev_borehole:
        raw = borehole - prev_borehole
        if raw < 0:
            m.checks.append(f"Borehole meter went down by {-raw:g} m³ since the day before")
        elif raw > MAX_RAW_PER_DAY_M3:
            m.checks.append(f"Borehole meter rose {raw:g} m³ in a day; check the reading")
        else:
            m.raw_water_m3 = round(raw, 2)

    # Both empty or both 0 means not filled in, not "no water made"
    if permeate is not None and reject is not None and (permeate or reject):
        m.total_out_m3 = round(permeate + reject, 2)
        if m.total_out_m3 > 0:
            m.recovery_pct = round(100 * permeate / m.total_out_m3, 1)
        if m.raw_water_m3:
            m.balance_gap_pct = round(100 * (m.total_out_m3 - m.raw_water_m3) / m.raw_water_m3, 1)
            if abs(m.balance_gap_pct) > BALANCE_TOLERANCE_PCT:
                m.checks.append(
                    f"Permeate + reject ({m.total_out_m3:g} m³) is {m.balance_gap_pct:+g}% off the raw water in "
                    f"({m.raw_water_m3:g} m³)")

    feed_tds, perm_tds = g("feed_tds"), g("permeate_tds")
    if feed_tds and perm_tds is not None:
        m.salt_rejection_pct = round(100 * (1 - perm_tds / feed_tds), 1)

    feed_p, reject_p = g("feed_pressure_bar"), g("reject_pressure_bar")
    if feed_p is not None and reject_p is not None:
        m.differential_pressure_bar = round(feed_p - reject_p, 2)

    sold = g("units_sold")
    if sold and permeate:
        m.sold_pct_of_permeate = round(100 * sold / permeate, 1)
    return m


def cip_check(log, m, history):
    """(due, reason) for a day, given the site's earlier days since its last
    CIP: a list of (measures, log) oldest first."""
    if frappe.utils.cint(log.get("cip_done")):
        return False, "CIP done this day"
    if len(history) < BASELINE_MIN_DAYS:
        return False, None

    def base(key):
        vals = [h[key] for h, _ in history if h[key] is not None]
        return median(vals) if len(vals) >= BASELINE_MIN_DAYS else None

    reasons = []
    dp = base("differential_pressure_bar")
    if dp and m.differential_pressure_bar is not None and m.differential_pressure_bar >= DP_RISE * dp:
        reasons.append(f"differential pressure {m.differential_pressure_bar:g} bar, usual {dp:g}")
    rec = base("recovery_pct")
    if rec and m.recovery_pct is not None and m.recovery_pct <= RECOVERY_DROP * rec:
        reasons.append(f"recovery {m.recovery_pct:g}%, usual {rec:g}%")
    sr = base("salt_rejection_pct")
    if sr is not None and m.salt_rejection_pct is not None and sr < 100:
        passage, usual = 100 - m.salt_rejection_pct, 100 - sr
        if usual > 0 and passage >= SALT_PASSAGE_RISE * usual:
            reasons.append(f"salt passage {passage:.1f}%, usual {usual:.1f}%")
    return (True, "CIP due: " + "; ".join(reasons)) if reasons else (False, None)


def _history(site, log_date, name=None):
    """The site's logs in the BASELINE_DAYS before log_date, since its last
    CIP, each with its measures."""
    logs = frappe.get_all(
        "RO Daily Log",
        filters={"site": site, "log_date": ["between", [add_days(log_date, -BASELINE_DAYS - 1), add_days(log_date, -1)]],
                 "name": ["!=", name or ""]},
        fields=["*"],
        order_by="log_date asc",
    )
    return with_measures(logs)


def with_measures(logs):
    """[(measures, log)] for a site's logs in date order, each since the last CIP."""
    out, prev = [], None
    for log in logs:
        prev_b = prev.borehole_meter if prev and (getdate(log.log_date) - getdate(prev.log_date)).days == 1 else None
        m = measures(log, _f(prev_b))
        if frappe.utils.cint(log.get("cip_done")):
            out = []
        else:
            out.append((m, log))
        prev = log
    return out


def validate(doc, method=None):
    prev_b = frappe.db.get_value("RO Daily Log", {"site": doc.site, "log_date": add_days(doc.log_date, -1)}, "borehole_meter")
    m = measures(doc, _f(prev_b))
    for k in ("raw_water_m3", "total_out_m3", "balance_gap_pct", "recovery_pct", "salt_rejection_pct",
              "differential_pressure_bar", "sold_pct_of_permeate"):
        if doc.meta.has_field(k):
            doc.set(k, m[k])

    due, reason = cip_check(doc, m, _history(doc.site, doc.log_date, doc.name))
    doc._cip_newly_due = due and not frappe.utils.cint(doc.get_db_value("cip_alert") if not doc.is_new() else 0)
    if doc.meta.has_field("cip_alert"):
        doc.cip_alert = 1 if due else 0
        doc.cip_reason = reason
    if doc.meta.has_field("log_checks"):
        doc.log_checks = "\n".join(m.checks) or None

    for c in m.checks:
        frappe.msgprint(c, title="Check this log", indicator="orange", alert=True)
    if due:
        frappe.msgprint(reason, title=f"{site_group(doc.site)} RO", indicator="red", alert=True)


def on_update(doc, method=None):
    """Tell the System Managers (and whoever logged it) the first time a day's
    log shows CIP is due."""
    if not getattr(doc, "_cip_newly_due", False):
        return
    users = set(frappe.get_all("Has Role", filters={"role": "System Manager", "parenttype": "User"}, pluck="parent"))
    users = {u for u in users if u not in ("Administrator", "Guest")
             and frappe.db.get_value("User", u, "enabled")}
    if doc.logged_by:
        users.add(doc.logged_by)
    for user in users:
        frappe.get_doc({
            "doctype": "Notification Log",
            "for_user": user,
            "type": "Alert",
            "document_type": "RO Daily Log",
            "document_name": doc.name,
            "subject": f"{site_group(doc.site)} RO: {doc.cip_reason} ({doc.log_date})",
        }).insert(ignore_permissions=True)
