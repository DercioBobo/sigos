frappe.ui.form.on("Demissao", {

	after_submit(frm) {
		if (frm.doc.tipo === "Administrativo") return; // no escala
		sigos.wizard_actualizar_escalas({
			vigilante: frm.doc.vigilante,
			tipo: "demissao",
		});
	},

	onload(frm) {
		frm.set_query("vigilante", () => ({
			filters: { status: "Activo" },
		}));
		frm.set_query("funcionario", () => ({
			filters: { status: ["!=", "Left"], custom_vigilante: ["is", "not set"] },
		}));
	},

	// The server fills these again on save; here it's only so RH sees who they picked.
	tipo(frm) {
		["vigilante", "funcionario", "nome", "mecanografico", "uniforme"].forEach((f) => frm.set_value(f, null));
	},
	vigilante(frm) {
		_nome(frm, "Vigilante", "vigilante", ["nome_completo"], (r) => ({ nome: r.nome_completo }));
	},
	funcionario(frm) {
		_nome(frm, "Employee", "funcionario", ["employee_name", "custom_mecanografico"],
			(r) => ({ nome: r.employee_name, mecanografico: r.custom_mecanografico }));
	},
});

function _nome(frm, doctype, campo, campos, valores) {
	const nome = frm.doc[campo];
	if (!nome) return;
	frappe.db.get_value(doctype, nome, campos).then(({ message }) => {
		if (message && frm.doc[campo] === nome) frm.set_value(valores(message));
	});
}
