"""Credits on a water meter, from the Water Meter's Credit menu.

- Reverse a token: a customer bought too much (KES 20,000 instead of 2,000).
  The token comes off the meter: cancelled in Calin if it hasn't been entered
  yet, otherwise the meter's credit is cleared with a clear-credit token. The
  part the customer keeps comes back as a new token ("Credit Generated"), and
  the refunded part gets a Credit Note against the token's water invoice, so
  revenue and KRA see the net amount. The refund itself is paid out by hand.
- Clear credit: a clear-credit token that wipes all credit on the meter.
- Give credit: a token that no payment bought, e.g. to restore credit after a
  clear. It carries no revenue (amount_paid 0).

Each token is also sent straight to the meter through its DCU (Calin's
remote token task) once the remote-token protocol is set on the meter's Calin
Server; until then staff enter it on the meter by hand. Credits go to the
meter's own Calin Server, and only Calin Water servers support them so far. Staff see house
numbers, not meter numbers.

Each action is saved on Token Records with who did it, when and why. Only an
Accounts Manager (or System Manager) can run them."""

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from upande_hydrax.upande_hydrax.calin import CalinError, client_for_meter
from upande_hydrax.upande_hydrax.tasks import token_record_fields

ALLOWED_ROLES = {"Accounts Manager", "System Manager"}
CLEAR_CREDIT = "Clear Credit"
CREDIT_GENERATED = "Credit Generated"
ERROR_TITLE = "Hydrax Credit Failed"


@frappe.whitelist()
def reverse_token(token_record: str, keep_amount: float, reason: str):
    """Take a token's water off its meter, give back the part the customer
    keeps as a new token, and credit-note the rest."""
    _check_role()
    reason = _reason(reason)
    tr = frappe.get_doc("Token Record", token_record)
    paid, keep = flt(tr.amount_paid), flt(keep_amount)
    if tr.type != "Top Up" or paid <= 0:
        frappe.throw(_("Only a paid top-up can be reversed."))
    if flt(tr.get("reversed_amount")):
        frappe.throw(_("Token {0} was already reversed.").format(tr.name))
    if keep < 0 or keep >= paid:
        frappe.throw(_("The amount to keep must be at least 0 and less than the KES {0} paid.").format(paid))
    refund = paid - keep
    calin = _client(tr.meter)
    done = []

    # 1. The water comes off the meter
    try:
        calin.result(calin.path("cancel"), {
            "authorizationPassword": calin.vending_password(),
            "data": [{"receiptId": calin.calin_receipt_id(tr.receipt_id), "remark": reason[:100]}],
            **calin.company(),
        })
        undone_by = _("Token cancelled in Calin (it had not been entered)")
        clear_record = None
    except (CalinError, ValueError):
        # Already entered on the meter: clear all its credit instead
        clear_record = _clear(tr.meter, calin, reason, related=tr.name)
        undone_by = _("House {0}: credit cleared with token {1} ({2})").format(
            _house(tr.meter), clear_record.token, clear_record.remote_task_status)
    done.append(undone_by)

    # 2. The record says so straight away, whatever happens next
    tr.db_set({
        "reversed_amount": refund,
        "reversal_reason": reason,
        "reversed_by": frappe.session.user,
        "reversed_on": now_datetime(),
    })
    frappe.db.commit()

    # 3. What the customer keeps comes back as a new token
    credit_record = None
    if keep > 0:
        try:
            credit_record = _give(tr.meter, keep, calin, reason, related=tr.name)
            done.append(_("Credit generated for house {0}: token {1} for KES {2} ({3})").format(
                _house(tr.meter), credit_record.token, keep, credit_record.remote_task_status))
        except Exception:
            _log(f"Reversal of {tr.name} (house {_house(tr.meter)}): the meter was cleared but the KES {keep} to keep was not given back. "
                 f"Give credit by hand.\n{frappe.get_traceback()}")
            done.append(_("Could not give back KES {0}: use Give credit on the meter").format(keep))

    # 4. The refunded part leaves revenue
    if tr.sales_invoice:
        try:
            note = _credit_note(tr, refund, reason)
            tr.db_set("credit_note", note)
            frappe.db.commit()
            done.append(_("Credit generated: Credit Note {0} for KES {1}").format(note, refund))
        except Exception:
            frappe.db.rollback()
            _log(f"Reversal of {tr.name}: no Credit Note for KES {refund}\n{frappe.get_traceback()}")
            done.append(_("Credit Note failed (see Error Log); raise it by hand for KES {0}").format(refund))
    else:
        done.append(_("No water invoice on this token, so no Credit Note was made"))

    return {
        "house": _house(tr.meter),
        "refund": refund,
        "keep": keep,
        "clear_token": clear_record.token if clear_record else None,
        "credit_token": credit_record.token if credit_record else None,
        "steps": done,
    }


@frappe.whitelist()
def clear_credit(meter: str, reason: str):
    """Wipe all credit on a meter. Returns the clear-credit token to enter."""
    _check_role()
    record = _clear(meter, _client(meter), _reason(reason))
    return {"house": _house(meter), "token": record.token, "token_record": record.name,
            "sent": record.remote_task_status}


@frappe.whitelist()
def give_credit(meter: str, amount: float, reason: str):
    """Load water worth `amount` KES (at the meter's tariff) with no payment."""
    _check_role()
    if flt(amount) <= 0:
        frappe.throw(_("Enter an amount above 0."))
    record = _give(meter, flt(amount), _client(meter), _reason(reason))
    return {"house": _house(meter), "token": record.token, "units": record.total_unit,
            "token_record": record.name, "sent": record.remote_task_status}


@frappe.whitelist()
def get_reversible_tokens(meter: str):
    """The meter's recent paid top-ups that haven't been reversed."""
    _check_role()
    return frappe.get_all(
        "Token Record",
        filters={"meter": meter, "type": "Top Up", "amount_paid": [">", 0], "is_preview": 0,
                 "reversed_amount": 0},
        fields=["name", "created_date", "amount_paid", "total_unit", "token", "mpesa_receipt_number"],
        order_by="created_date desc",
        limit_page_length=20,
    )


def _clear(meter, calin, reason, related=None):
    row = calin.result(calin.path("clear_credit"), {
        "meterId": meter,
        **calin.company(),
    })
    record = frappe.get_doc({
        "doctype": "Token Record",
        # Clear-credit receipts are numbered apart from credit receipts
        "receipt_id": f"CLR-{calin.record_name(row.get('receiptId') or frappe.generate_hash(length=8))}",
        "calin_server": calin.name,
        "meter": meter,
        "type": CLEAR_CREDIT,
        "token": row.get("token"),
        "customer_id": row.get("customerId"),
        "customer_name": row.get("customerName"),
        "tariff_id": row.get("tariffId"),
        "amount_paid": 0,
        "total_unit": 0,
        "created_date": frappe.utils.get_datetime(row["createDate"]) if row.get("createDate") else now_datetime(),
        "related_token": related,
        "reversal_reason": reason,
        "reversed_by": frappe.session.user,
        "remark": f"Clear credit for house {_house(meter)}: {reason}",
    }).insert(ignore_permissions=True)
    frappe.db.commit()
    _send_to_meter(record, calin)
    return record


def _give(meter, amount, calin, reason, related=None):
    payload = calin.credit_token(meter, amount, preview=False)
    if payload.get("code") != 0 or not payload.get("result"):
        raise CalinError(f"Calin server {calin.name} refused the token: {payload.get('reason') or payload}")
    row = payload["result"]
    receipt_id = row.get("receiptId") or calin.find_receipt_id(meter, row)
    fields = token_record_fields(row)
    fields.update({
        "doctype": "Token Record",
        "receipt_id": calin.record_name(receipt_id),
        "calin_server": calin.name,
        "meter": meter,
        "type": CREDIT_GENERATED,
        # No money came in: Calin's KES value is in the remark, not in revenue
        "amount_paid": 0,
        "related_token": related,
        "reversal_reason": reason,
        "reversed_by": frappe.session.user,
        "remark": f"Credit generated for house {_house(meter)}: KES {amount} of water, no payment. {reason}",
    })
    record = frappe.get_doc(fields).insert(ignore_permissions=True)
    frappe.db.commit()
    _send_to_meter(record, calin)
    return record


def _credit_note(tr, refund, reason):
    """A return (Credit Note) against the token's water invoice for the
    refunded KES, labelled "Credit generated"."""
    from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

    note = make_sales_return(tr.sales_invoice)
    for item in note.items:
        item.qty = -1
        item.rate = refund
        item.description = f"Credit generated: KES {refund} refunded on token {tr.name}"
    note.remarks = f"Credit generated for token {tr.name} (house {_house(tr.meter)}): {reason}"
    note.insert(ignore_permissions=True)
    note.submit()
    return note.name


def _send_to_meter(record, calin):
    """Queue the token on Calin to go to the meter through its DCU. Never
    raises: the token is already issued, and staff can still enter it by
    hand. The outcome is saved on the Token Record."""
    protocol_id = frappe.utils.cint(calin.server.get("remote_token_protocol_id"))
    if not record.token:
        status = "No token to send"
    elif not protocol_id:
        status = f"Not sent to the meter: the remote token protocol isn't set on Calin Server {calin.name}; enter it by hand"
    else:
        try:
            task = calin.result("/API/RemoteMeterTask/CreateTokenTask", [{
                "customerId": record.customer_id or frappe.db.get_value("Water Meter", record.meter, "calin_customer_id"),
                "meterId": record.meter,
                "flag": calin.server.get("remote_token_flag") or "",
                "protocolId": protocol_id,
                "data": str(record.token).replace(" ", "").replace("-", ""),
                **calin.company(),
            }])
            record.db_set("remote_task_id", str(task.get("id") or ""))
            status = f"Sent to the meter (Calin task {task.get('id')}); it loads when the DCU next reaches the meter"
        except Exception as e:
            _log(f"Token Record {record.name} (house {_house(record.meter)}): not sent to the meter\n{e}")
            status = "Sending to the meter failed (see Error Log); enter it by hand"
    record.db_set("remote_task_status", status)
    record.remote_task_status = status
    frappe.db.commit()


@frappe.whitelist()
def get_meter_token_tasks(meter: str):
    """Calin's remote token tasks for a meter, newest first: what was sent
    and whether it reached the meter. Read-only on Calin."""
    _check_role()
    calin = _client(meter, vending=False)
    try:
        payload = calin.post("/API/RemoteMeterTask/GetTokenTask", {
            "meterId": meter, "pageNumber": 1, "pageSize": 20, "orderBy": "id desc", **calin.company(),
        })
    except Exception as e:
        frappe.throw(_("No answer from Calin: {0}").format(e))
    result = payload.get("result") or {}
    return {"code": payload.get("code"), "reason": payload.get("reason"),
            "tasks": result.get("data", result) if isinstance(result, dict) else result}


def _house(meter):
    return frappe.db.get_value("Water Meter", meter, "house_number") or meter


def _client(meter, vending=True):
    """The Calin client for the meter's server. Credits use Calin Water's
    cancel, clear-credit and remote-token calls, which Hydrax hasn't been
    shown for Calin Prepay yet, so those meters are refused up front rather
    than half-done."""
    try:
        calin = client_for_meter(meter)
    except CalinError as e:
        frappe.throw(str(e))
    if not calin.is_water:
        frappe.throw(_("House {0} is on Calin Server {1} ({2}); credits there aren't supported from Hydrax yet. "
                       "Do it in Calin directly.").format(_house(meter), calin.name, calin.api_type))
    if vending and not calin.vending_password():
        frappe.throw(_("Vending Authorization Password is not set on Calin Server {0}.").format(calin.name))
    return calin


def _check_role():
    if not ALLOWED_ROLES & set(frappe.get_roles()):
        frappe.throw(_("Only an Accounts Manager can change a meter's credit."), frappe.PermissionError)


def _reason(reason):
    reason = (reason or "").strip()
    if not reason:
        frappe.throw(_("Give a reason; it is saved with the record."))
    return reason


def _log(message):
    frappe.log_error(message, ERROR_TITLE)
