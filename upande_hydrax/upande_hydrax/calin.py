"""One way to talk to every Calin server Hydrax vends through.

Each site's meters live on a Calin Server record (Valley View, Yamin and Mavoko
on the original Calin Water system; Paradise Park on a Calin Prepay system).
Each Water Meter names its server, so a payment for any meter goes to the
right one, and adding a site is a new Calin Server record, not a code change.

The two Calin products do the same jobs through different endpoints:

- Calin Water: /API/Token/CreditWaterToken/..., a Calin company on every call,
  and a fixed API token.
- Calin Prepay: /api/token/creditToken/..., no company, and a JWT got by
  logging in with a username and password. Generating a token also needs the
  account's customer, tariff and protocol, and a payment method.

CalinClient hides that: callers ask for credit_token(), token_records() and so
on, and get rows in the Calin Water shape back."""

import frappe
import requests
from frappe import _

WATER = "Calin Water"
PREPAY = "Calin Prepay"

# Calin answers these codes when the login token has expired or been revoked
LOGGED_OUT_CODES = {50008, 50012, 50014}

PATHS = {
    WATER: {
        "generate": "/API/Token/CreditWaterToken/Generate",
        "records": "/API/Token/CreditWaterTokenRecord/Read",
        "cancel": "/API/Token/CreditWaterTokenRecord/Cancel",
        "clear_credit": "/API/Token/ClearCreditToken/Generate",
        "tariff": "/API/Tariff/Read",
        "customer": "/API/Customer/Read",
        "accounts": "/api/account/read",
    },
    PREPAY: {
        "generate": "/api/token/creditToken/generate",
        "records": "/api/token/creditTokenRecord/read",
        "tariff": "/api/tariff/read",
        "customer": "/api/customer/read",
        "accounts": "/api/account/read",
    },
}


class CalinError(Exception):
    pass


def enabled_servers():
    return frappe.get_all("Calin Server", filters={"enabled": 1}, pluck="name", order_by="creation asc")


def client_for_meter(meter_id):
    """The client for the Calin server a Water Meter lives on. A meter synced
    before servers existed has none; if Hydrax has only one server, that's it."""
    server = frappe.db.get_value("Water Meter", meter_id, "calin_server")
    if not server:
        servers = enabled_servers()
        if len(servers) != 1:
            raise CalinError(f"Water Meter {meter_id} has no Calin Server; sync meters or set it on the meter")
        server = servers[0]
    return CalinClient(server)


class CalinClient:
    def __init__(self, server):
        self.server = server if not isinstance(server, str) else frappe.get_doc("Calin Server", server)
        self.name = self.server.name
        self.api_type = self.server.api_type
        self.base_url = (self.server.base_url or "").rstrip("/")
        self.paths = PATHS[self.api_type]

    @property
    def is_water(self):
        return self.api_type == WATER

    # --- plumbing -------------------------------------------------------

    def company(self, key="company"):
        """The Calin company argument, for spreading into a request body; Calin
        Prepay has no companies."""
        return {key: self.server.company} if self.is_water else {}

    def vending_password(self):
        return self.server.get_password("vending_password", raise_exception=False)

    def post(self, path, body, timeout=60):
        """POST to Calin and return its whole reply ({code, reason, result}).
        Logs in again once if a Calin Prepay login has expired."""
        payload = self._post(path, body, timeout)
        if not self.is_water and self.server.username and payload.get("code") in LOGGED_OUT_CODES:
            # A saved API token Calin no longer accepts, or an expired login:
            # log in afresh with the username and password, and keep using that
            forget_login(self.name)
            payload = self._post(path, body, timeout, force_login=True)
        return payload

    def _post(self, path, body, timeout, force_login=False):
        response = requests.post(
            f"{self.base_url}{path}", json=body, headers=self._headers(force_login), timeout=timeout
        )
        if response.status_code == 401 and not self.is_water:
            return {"code": 50008, "reason": "Unauthorized"}
        return response.json()

    def result(self, path, body, timeout=60):
        """POST and return `result`; CalinError if Calin refuses."""
        try:
            payload = self.post(path, body, timeout)
        except Exception as e:
            raise CalinError(f"No answer from Calin server {self.name} for {path}: {e}")
        if payload.get("code") != 0 or payload.get("result") in (None, [], {}):
            raise CalinError(f"Calin server {self.name} refused {path}: {payload.get('reason') or payload}")
        result = payload["result"]
        return result[0] if isinstance(result, list) else result

    def _headers(self, force_login=False):
        # An API token entered on the server is used as it is (a pasted
        # "Bearer " prefix or spaces are dropped); a Calin Prepay server without
        # one, or whose token was refused, logs in with its username and password
        token = (self.server.get_password("api_token", raise_exception=False) or "").strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        if not self.is_water and (force_login or not token):
            token = self._login()
        return {"Authorization": f"Bearer {token}"}

    def _login(self):
        key = _login_key(self.name)
        token = frappe.cache().get_value(key)
        if token:
            return token

        response = requests.post(
            f"{self.base_url}/api/user/login",
            json={
                "userId": self.server.username,
                "password": self.server.get_password("password", raise_exception=False),
            },
            timeout=30,
        )
        payload = response.json()
        token = (payload.get("result") or {}).get("token")
        if payload.get("code") != 0 or not token:
            raise CalinError(f"Login to Calin server {self.name} failed: {payload.get('reason') or payload}")

        # Calin's tokens last years; a day keeps a changed password from
        # being ignored for long
        frappe.cache().set_value(key, token, expires_in_sec=24 * 60 * 60)
        return token

    # --- naming ---------------------------------------------------------

    def record_name(self, receipt_id):
        """Token Record name for one of this server's receipt numbers."""
        return f"{self.server.receipt_prefix or ''}{receipt_id}"

    def calin_receipt_id(self, record_name):
        """Calin's own receipt number from a Token Record name."""
        prefix = self.server.receipt_prefix or ""
        name = str(record_name)
        return int(name[len(prefix):] if prefix and name.startswith(prefix) else name)

    # --- jobs -----------------------------------------------------------

    def credit_token(self, meter_id, amount, preview):
        """Generate (or, with preview, price) a credit token worth `amount`.
        Returns Calin's reply; the row is in the Calin Water shape."""
        body = {
            "meterId": meter_id,
            "amount": amount,
            "isVendByTotalPaid": True,
            "isPreview": bool(preview),
            **self.company(),
        }
        # Only sent when set: Calin Water refuses a sale without it ("Incorrect
        # authorization password"); a server that doesn't check it needs none
        if not preview and self.vending_password():
            body["authorizationPassword"] = self.vending_password()

        if not self.is_water:
            # The Prepay system wants the whole account, as its own page sends it
            meter = frappe.db.get_value(
                "Water Meter",
                meter_id,
                ["calin_customer_id", "customer_name", "tariff_id", "protocol_version"],
                as_dict=True,
            ) or {}
            body.update({
                "customerId": meter.get("calin_customer_id"),
                "customerName": meter.get("customer_name"),
                "tariffId": meter.get("tariff_id"),
                "protocolVersion": meter.get("protocol_version"),
                "payDebtPercent": 0,
                "paymentMethod": self.server.payment_method or "Cash",
            })

        payload = self.post(self.paths["generate"], body)
        if isinstance(payload.get("result"), dict):
            payload["result"] = water_shape(payload["result"])
        return payload

    def token_records(self, meter_id=None, page_size=10, page_number=1):
        """One page of the server's credit-token records, newest first."""
        body = {
            "meterId": meter_id,
            "orderBy": "receiptId desc",
            "pageNumber": page_number,
            "pageSize": page_size,
            **self.company(),
        }
        if self.is_water:
            body["status"] = True
        payload = self.post(self.paths["records"], body, timeout=30)
        if payload.get("code") == 0:
            payload["result"]["data"] = [water_shape(r) for r in payload["result"]["data"]]
        return payload

    def find_receipt_id(self, meter_id, row):
        """Calin's receipt number for a sale it has just recorded, matching the
        meter's newest records on token (or, for a sale with no token, on time
        and amount). Raises if it can't be found, so the sale is logged for
        staff rather than saved under a made-up number."""
        for record in self.token_records(meter_id)["result"]["data"]:
            if row.get("token"):
                if record.get("token") == row["token"]:
                    return record["receiptId"]
            elif record.get("createDate") == row.get("createDate") and record.get("totalPaid") == row.get("totalPaid"):
                return record["receiptId"]

        raise LookupError(f"No record on Calin server {self.name} for meter {meter_id} matches the sale just made")

    def tariff_price(self, tariff_id):
        """Price per unit for a tariff, for the record; None if Calin can't say."""
        try:
            payload = self.post(
                self.paths["tariff"],
                {"tariffId": tariff_id, "pageNumber": 1, "pageSize": 1, **self.company()},
                timeout=30,
            )
            rows = payload["result"]["data"]
        except Exception:
            return None
        return _unit_price(rows[0].get("price")) if rows else None

    def customer_phone(self, customer_id):
        try:
            payload = self.post(
                self.paths["customer"],
                {"customerId": customer_id, "pageNumber": 1, "pageSize": 1, **self.company()},
                timeout=30,
            )
            rows = payload["result"]["data"]
        except Exception:
            return None
        return rows[0].get("phone") if rows else None

    def path(self, job):
        """Endpoint for a job this server's API type supports; CalinError otherwise."""
        if job not in self.paths:
            raise CalinError(
                _("{0} on Calin server {1} ({2}) isn't supported by Hydrax yet; do it in Calin directly.").format(
                    job.replace("_", " ").title(), self.name, self.api_type
                )
            )
        return self.paths[job]


def water_shape(row):
    """A Calin Prepay token row with the Calin Water field names Hydrax reads.
    Prepay calls the debt repaid payDebt and the debt left remainingDebt; Water
    calls them repaymentAmount and debtRemaining, and its closingBalance (the
    debt shown on the token SMS) is the same figure."""
    if "payDebt" in row or "remainingDebt" in row:
        row.setdefault("repaymentAmount", row.get("payDebt"))
        row.setdefault("debtRemaining", row.get("remainingDebt"))
        row.setdefault("closingBalance", row.get("remainingDebt"))
    return row


def _unit_price(price):
    """Calin tariff prices are tiers, "from~to~price" joined by commas (the
    Prepay system sends "0~999999~5"); the first tier's price is the price per
    unit. A plain number is returned as it is."""
    if price is None or not isinstance(price, str) or "~" not in price:
        return price
    try:
        return float(price.split(",")[0].split("~")[2])
    except (IndexError, ValueError):
        return None


def _login_key(server):
    return f"calin_login_token::{server}"


def forget_login(server):
    frappe.cache().delete_value(_login_key(server))


@frappe.whitelist()
def test_connection(server: str):
    """Log in to a Calin server and count its accounts. Read-only on Calin."""
    frappe.only_for("System Manager")
    client = CalinClient(server)
    try:
        payload = client.post(
            client.paths["accounts"],
            {"pageNumber": 1, "pageSize": 1, **client.company("Company")},
            timeout=30,
        )
    except Exception as e:
        frappe.throw(_("No answer from {0}: {1}").format(client.base_url, e))
    if payload.get("code") != 0:
        frappe.throw(_("Calin refused: {0}").format(payload.get("reason") or payload))
    return _("Connected to {0}: {1} accounts (customer + meter) on this server.").format(
        client.name, payload["result"].get("total")
    )
