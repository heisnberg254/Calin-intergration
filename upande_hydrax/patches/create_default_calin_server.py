import frappe

DEFAULT_SERVER = "Hydrax Water"


def execute():
    """Move the one Calin connection URL Setup Settings held onto a Calin
    Server record, and put every meter and token Hydrax already has on it.
    Its receipt prefix stays empty, so existing Token Record names don't
    change; servers added later (Paradise Park) need their own prefix."""
    settings = frappe.get_single("URL Setup Settings")

    server = frappe.db.get_value("Calin Server", {"receipt_prefix": ["is", "not set"]}, "name")
    if not server:
        if not settings.base_url:
            return
        server = frappe.get_doc({
            "doctype": "Calin Server",
            "server_name": DEFAULT_SERVER,
            "enabled": 1,
            "api_type": "Calin Water",
            "base_url": settings.base_url,
            "company": settings.company,
            "api_token": settings.get_password("api_token", raise_exception=False),
            "vending_password": settings.get_password("vending_password", raise_exception=False),
            "remote_token_protocol_id": settings.get("remote_token_protocol_id"),
            "remote_token_flag": settings.get("remote_token_flag"),
        }).insert(ignore_permissions=True).name

    for doctype in ("Water Meter", "Token Record"):
        frappe.db.sql(
            f"UPDATE `tab{doctype}` SET calin_server = %s WHERE IFNULL(calin_server, '') = ''",
            (server,),
        )
