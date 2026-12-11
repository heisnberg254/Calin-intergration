frappe.query_reports["House Consumption"] = {
	filters: [
		{
			fieldname: "from_date",
			label: __("From"),
			fieldtype: "Date",
			default: frappe.datetime.month_start(),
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
			options: ["", "Valley View", "Yamin", "Mavoko", "Paradise Park", "Unassigned"],
		},
		{
			fieldname: "house",
			label: __("House"),
			fieldtype: "Link",
			options: "House",
		},
		{
			fieldname: "group_by",
			label: __("Per"),
			fieldtype: "Select",
			options: ["Period", "Month"],
			default: "Period",
		},
		{
			fieldname: "only_flagged",
			label: __("Only houses to check"),
			fieldtype: "Check",
		},
	],
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (column.fieldname === "flag" && data && data.flag) {
			value = `<span class="indicator-pill orange">${value}</span>`;
		}
		return value;
	},
};
