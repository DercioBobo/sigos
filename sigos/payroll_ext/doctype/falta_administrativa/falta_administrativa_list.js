frappe.listview_settings["Falta Administrativa"] = {
	add_fields: ["justificada", "processado_em_folha", "docstatus", "n_de_faltas"],
	get_indicator(doc) {
		if (doc.docstatus === 2) return [__("Cancelada"), "red", "docstatus,=,2"];
		if (doc.docstatus === 0) return [__("Rascunho"), "gray", "docstatus,=,0"];
		if (doc.processado_em_folha) return [__("Processada"), "blue", "processado_em_folha,is,set"];
		return doc.justificada
			? [__("Justificada"), "green", "justificada,=,1"]
			: [__("Desconta"), "orange", "justificada,=,0"];
	},
};
