import frappe


def execute():
    """Fill the new SMS Wording boxes with the standard messages, so staff see
    the current wording and can edit it instead of starting from blank."""
    from upande_hydrax.upande_hydrax.vending import DEFAULT_CHARGE_SMS, DEFAULT_TOKEN_SMS

    for fieldname, default in (("token_sms_template", DEFAULT_TOKEN_SMS), ("charge_sms_template", DEFAULT_CHARGE_SMS)):
        if not frappe.db.get_single_value("URL Setup Settings", fieldname):
            frappe.db.set_single_value("URL Setup Settings", fieldname, default)
