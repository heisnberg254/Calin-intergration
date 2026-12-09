frappe.query_reports["RO Plant Efficiency"] = {
	filters: [
		{
			fieldname: "from_date",
			label: __("From"),
			fieldtype: "Date",
			default: frappe.datetime.add_days(frappe.datetime.get_today(), -29),
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "site",
			label: __("Site"),
			fieldtype: "Select",
			options: ["", "Valley View", "Yamin"],
		},
		{
			fieldname: "only_issues",
			label: __("Only days to check"),
			fieldtype: "Check",
		},
	],
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (!data) return value;
		if (column.fieldname === "status") {
			const color = { "Not logged": "gray", "CIP due": "red", "Check": "orange", "OK": "green" }[data.status] || "gray";
			return `<span class="indicator-pill ${color}">${frappe.utils.escape_html(data.status || "")}</span>`;
		}
		if (column.fieldname === "balance_gap_pct" && data.balance_gap_pct != null && Math.abs(data.balance_gap_pct) > 10) {
			return `<span style="color: var(--red-600); font-weight: 600">${value}</span>`;
		}
		return value;
	},
};
