import frappe


def execute():
	"""One-time cleanup of the live contract chain (Dec/2026), all _OPS_MIRROR fields.

	Posto De Vigilancia._propagar_cliente_projecto wrote cliente/projecto to the
	Vigilante with db.set_value, which skips Vigilante.on_update — so the Employee
	mirror stayed empty/stale (317 BCI guards with no custom_cliente, invisible to
	every Employee-filtered payroll view). Realign Posto/Vigilante/Escala clients to
	their contract, then every _OPS_MIRROR field Vigilante → Employee. Same helpers
	the daily safety net (sigos.sync.reparar_tudo) runs."""
	from sigos.sync import actualizar_ssa_contrato, alinhar_clientes_ao_contrato, reparar_employees

	alinhar_clientes_ao_contrato()
	reparar_employees()
	actualizar_ssa_contrato()  # SSA in force → current contract (past slips untouched)
	frappe.db.commit()
