# Copyright (c) 2026, edwin@upande.com and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class CalinServer(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		api_token: DF.Password | None
		api_type: DF.Literal["Calin Water", "Calin Prepay"]
		base_url: DF.Data
		company: DF.Data | None
		default_site: DF.Data | None
		enabled: DF.Check
		password: DF.Password | None
		payment_method: DF.Data | None
		receipt_prefix: DF.Data | None
		remote_token_flag: DF.Data | None
		remote_token_protocol_id: DF.Int
		server_name: DF.Data
		username: DF.Data | None
		vending_password: DF.Password | None
	# end: auto-generated types

	def validate(self):
		self.base_url = (self.base_url or "").strip().rstrip("/")
		self.receipt_prefix = (self.receipt_prefix or "").strip()

		# Token Records are named by receipt number, and every server counts
		# from 1, so two servers sharing a prefix would overwrite each other
		clash = frappe.db.get_value(
			"Calin Server",
			{"name": ["!=", self.name], "receipt_prefix": self.receipt_prefix or ["is", "not set"]},
			"name",
		)
		if clash:
			frappe.throw(
				_("Calin Server {0} already uses receipt prefix {1!r}; give each server its own.").format(
					clash, self.receipt_prefix
				)
			)

		if (
			self.api_type == "Calin Prepay"
			and not self.username
			and not self.get_password("api_token", raise_exception=False)
		):
			frappe.throw(_("A Calin Prepay server needs an API Token, or the Username and Password it logs in with."))

	def on_update(self):
		# New credentials take effect on the next call, not after the cached login expires
		from upande_hydrax.upande_hydrax.calin import forget_login

		forget_login(self.name)
