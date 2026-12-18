frappe.listview_settings["Ausencia Administrativa"] = {
	add_fields: ["docstatus", "n_funcionarios", "total_faltas"],
	get_indicator(doc) {
		if (doc.docstatus === 2) return [__("Cancelada"), "red", "docstatus,=,2"];
		if (doc.docstatus === 0) return [__("Rascunho"), "gray", "docstatus,=,0"];
		return [__("Submetida"), "green", "docstatus,=,1"];
	},
};
