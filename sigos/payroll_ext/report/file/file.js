frappe.query_reports["File"] = {
	filters: [
		{ fieldname: "start_date", label: __("Início do Período"), fieldtype: "Date", reqd: 1 },
		{ fieldname: "end_date", label: __("Fim do Período"), fieldtype: "Date", reqd: 1 },
		{
			fieldname: "company",
			label: __("Empresa"),
			fieldtype: "Link",
			options: "Company",
		},
		{
			fieldname: "customer_group",
			label: __("Grupo de Cliente"),
			fieldtype: "Link",
			options: "Customer Group",
			on_change: (report) => {
				const grupo = report.get_filter_value("customer_group");
				const cliente = report.get_filter_value("customer");
				if (grupo && cliente) {
					frappe.db.get_value("Customer", cliente, "customer_group").then((r) => {
						if (r.message && r.message.customer_group !== grupo) {
							report.set_filter_value("customer", "");
							report.refresh();
						}
					});
				} else {
					report.refresh();
				}
			},
		},
		{
			fieldname: "customer",
			label: __("Cliente"),
			fieldtype: "Link",
			options: "Customer",
			get_query: () => {
				const grupo = frappe.query_report.get_filter_value("customer_group");
				return grupo ? { filters: { customer_group: grupo } } : {};
			},
			on_change: (report) => {
				report.set_filter_value("project", "");
				report.refresh();
			},
		},
		{
			fieldname: "project",
			label: __("Projecto"),
			fieldtype: "Link",
			options: "Project",
			get_query: () => {
				const cliente = frappe.query_report.get_filter_value("customer");
				return cliente ? { filters: { customer: cliente } } : {};
			},
		},
		{
			// Vigilante.status, minus the Pre-Adimissão ones (no payslip yet)
			fieldname: "estado", label: __("Estado"), fieldtype: "Select", default: "Todos",
			options: [
				{ value: "Todos", label: __("Todos") },
				{ value: "Activo", label: __("Activos") },
				{ value: "Reserva", label: __("Reservas") },
				{ value: "Abandono de Posto", label: __("Abandono de Posto") },
				{ value: "Doente", label: __("Doentes") },
				{ value: "Suspenso Preventivamente", label: __("Suspensos Preventivamente") },
				{ value: "Inactivo", label: __("Inactivos") },
				{ value: "Demitido", label: __("Demitidos") },
			],
		},
		{
			fieldname: "categorias",
			label: __("Categoria"),
			fieldtype: "MultiSelectList",
			get_data: (txt) => frappe.db.get_link_options("Categoria Vigilante", txt),
		},
		{ fieldname: "excluir_categorias", label: __("Todos excepto estas categorias"), fieldtype: "Check" },
	],

	// Suggest the current payroll period, honouring SIGOS Settings.dia_corte_folha.
	onload(report) {
		const hoje = frappe.datetime.get_today().split("-");
		frappe.call({
			method: "sigos.api.sugerir_periodo_folha",
			args: { ano: parseInt(hoje[0], 10), mes: parseInt(hoje[1], 10) },
			callback: (r) => {
				if (!r.message) return;
				report.set_filter_value("start_date", r.message.data_de_inicio);
				report.set_filter_value("end_date", r.message.data_de_fim);
			},
		});
	},
};
