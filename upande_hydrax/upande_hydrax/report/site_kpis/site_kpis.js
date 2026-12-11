frappe.query_reports["Site KPIs"] = {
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
			options: ["", "Valley View", "Yamin", "Mavoko", "Paradise Park", "Unassigned"],
		},
		{
			fieldname: "group_by",
			label: __("Per"),
			fieldtype: "Select",
			options: ["Day", "Month"],
			default: "Day",
		},
	],
};
