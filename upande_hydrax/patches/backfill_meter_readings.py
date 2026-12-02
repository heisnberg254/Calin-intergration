import frappe

# Calin holds no daily water data before this
CALIN_DATA_FROM = "2025-01-01"


def execute():
    """Save Calin's daily readings since its data began, in the background:
    it is about 260k rows and would hold up the migrate."""
    frappe.enqueue(
        "upande_hydrax.upande_hydrax.tasks.backfill_meter_readings",
        queue="long",
        timeout=4 * 60 * 60,
        start_date=CALIN_DATA_FROM,
    )
