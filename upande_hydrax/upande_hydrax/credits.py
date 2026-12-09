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

Each action is saved on Token Records with who did it, when and why. Only an
Accounts Manager (or System Manager) can run them."""

import frappe
import requests
from frappe import _
from frappe.utils import flt, now_datetime

from upande_hydrax.upande_hydrax.tasks import token_record_fields

ALLOWED_ROLES = {"Accounts Manager", "System Manager"}
CLEAR_CREDIT = "Clear Credit"
CREDIT_GENERATED = "Credit Generated"
ERROR_TITLE = "Hydrax Credit Failed"


class CalinError(Exception):
    pass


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
    settings = _settings()
    done = []

    # 1. The water comes off the meter
    try:
        _calin(settings, "/API/Token/CreditWaterTokenRecord/Cancel", {
            "authorizationPassword": settings.get_password("vending_password"),
            "data": [{"receiptId": int(tr.receipt_id), "remark": reason[:100]}],
            "company": settings.company,
        })
        undone_by = _("Token cancelled in Calin (it had not been entered)")
        clear_record = None
    except (CalinError, ValueError):
        # Already entered on the meter: clear all its credit instead
        clear_record = _clear(tr.meter, settings, reason, related=tr.name)
        undone_by = _("Meter credit cleared with token {0}").format(clear_record.token)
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
            credit_record = _give(tr.meter, keep, settings, reason, related=tr.name)
            done.append(_("Credit generated: token {0} for KES {1}").format(credit_record.token, keep))
        except Exception:
            _log(f"Reversal of {tr.name}: the meter was cleared but the KES {keep} to keep was not given back. "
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
    record = _clear(meter, _settings(), _reason(reason))
    return {"token": record.token, "token_record": record.name}


@frappe.whitelist()
def give_credit(meter: str, amount: float, reason: str):
    """Load water worth `amount` KES (at the meter's tariff) with no payment."""
    _check_role()
    if flt(amount) <= 0:
        frappe.throw(_("Enter an amount above 0."))
    record = _give(meter, flt(amount), _settings(), _reason(reason))
    return {"token": record.token, "units": record.total_unit, "token_record": record.name}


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


def _clear(meter, settings, reason, related=None):
    row = _calin(settings, "/API/Token/ClearCreditToken/Generate", {
        "meterId": meter,
        "company": settings.company,
    })
    record = frappe.get_doc({
        "doctype": "Token Record",
        # Clear-credit receipts are numbered apart from credit receipts
        "receipt_id": f"CLR-{row.get('receiptId') or frappe.generate_hash(length=8)}",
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
        "remark": f"Clear credit: {reason}",
    }).insert(ignore_permissions=True)
    frappe.db.commit()
    return record


def _give(meter, amount, settings, reason, related=None):
    from upande_hydrax.upande_hydrax.vending import _find_receipt_id

    row = _calin(settings, "/API/Token/CreditWaterToken/Generate", {
        "meterId": meter,
        "amount": amount,
        "isVendByTotalPaid": True,
        "isPreview": False,
        "authorizationPassword": settings.get_password("vending_password"),
        "company": settings.company,
    })
    receipt_id = row.get("receiptId") or _find_receipt_id(meter, row, settings, _headers(settings))
    fields = token_record_fields(row)
    fields.update({
        "doctype": "Token Record",
        "receipt_id": str(receipt_id),
        "meter": meter,
        "type": CREDIT_GENERATED,
        # No money came in: Calin's KES value is in the remark, not in revenue
        "amount_paid": 0,
        "related_token": related,
        "reversal_reason": reason,
        "reversed_by": frappe.session.user,
        "remark": f"Credit generated: KES {amount} of water, no payment. {reason}",
    })
    record = frappe.get_doc(fields).insert(ignore_permissions=True)
    frappe.db.commit()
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
    note.remarks = f"Credit generated for token {tr.name} (meter {tr.meter}): {reason}"
    note.insert(ignore_permissions=True)
    note.submit()
    return note.name


def _calin(settings, path, body):
    """POST to Calin and return `result`; CalinError if it refuses."""
    try:
        payload = requests.post(f"{settings.base_url}{path}", json=body, headers=_headers(settings), timeout=60).json()
    except Exception as e:
        raise CalinError(f"No answer from Calin for {path}: {e}")
    if payload.get("code") != 0 or payload.get("result") in (None, [], {}):
        raise CalinError(f"Calin refused {path}: {payload.get('reason') or payload}")
    result = payload["result"]
    return result[0] if isinstance(result, list) else result


def _settings():
    settings = frappe.get_single("URL Setup Settings")
    if not settings.get_password("vending_password", raise_exception=False):
        frappe.throw(_("Vending Authorization Password is not set in URL Setup Settings."))
    return settings


def _headers(settings):
    return {"Authorization": f"Bearer {settings.get_password('api_token')}"}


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
