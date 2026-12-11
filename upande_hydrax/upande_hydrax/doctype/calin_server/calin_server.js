// Copyright (c) 2026, edwin@upande.com and contributors
// For license information, please see license.txt

frappe.ui.form.on("Calin Server", {
	refresh(frm) {
		if (frm.is_new()) return;

		// Read-only: logs in and counts the server's accounts; issues nothing
		frm.add_custom_button(__("Test Connection"), () => {
			frappe.call({
				method: "upande_hydrax.upande_hydrax.calin.test_connection",
				args: { server: frm.doc.name },
				freeze: true,
				freeze_message: __("Asking Calin..."),
				callback(r) {
					frappe.msgprint(r.message);
				},
			});
		});

		frm.add_custom_button(__("Sync Meters and Tokens"), () => {
			frappe.call({
				method: "upande_hydrax.upande_hydrax.tasks.sync_server",
				args: { server: frm.doc.name },
				freeze: true,
				freeze_message: __("Syncing from Calin..."),
			});
		});
	},
});
