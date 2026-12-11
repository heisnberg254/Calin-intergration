frappe.query_reports["Meter Reporting"] = {
	filters: [
		{
			fieldname: "site",
			label: __("Site"),
			fieldtype: "Select",
			options: ["", "Valley View", "Yamin", "Mavoko", "Paradise Park", "Unassigned"],
		},
		{
			fieldname: "reporting",
			label: __("Show"),
			fieldtype: "Select",
			options: ["", "Online", "Offline"],
		},
	],
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (column.fieldname === "reporting" && data) {
			const color = data.reporting === "Online" ? "green" : "red";
			value = `<span class="indicator-pill ${color}">${value}</span>`;
		}
		return value;
	},
};
