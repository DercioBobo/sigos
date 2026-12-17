frappe.ui.form.on("Falta Administrativa", {
	setup(frm) {
		// Only administrativos (no Vigilante) — vigilantes' faltas go through Ausencias.
		frm.set_query("funcionario", () => ({
			filters: { custom_vigilante: ["is", "not set"], status: "Active" },
		}));
	},
	data_inicio(frm) { _fa_contar(frm); },
	data_fim(frm) { _fa_contar(frm); },
});

function _fa_contar(frm) {
	const ini = frm.doc.data_inicio;
	const fim = frm.doc.data_fim || ini;
	if (!ini) return;
	const n = frappe.datetime.get_diff(fim, ini) + 1;
	frm.set_value("n_de_faltas", n > 0 ? n : 0);
}
