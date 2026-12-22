import frappe


def execute():
	"""Re-mirror Vigilante.cliente/projecto onto Employee.custom_cliente/custom_project.

	Posto De Vigilancia._propagar_cliente_projecto wrote these to the Vigilante with
	db.set_value, which skips Vigilante.on_update — so sync.vigilante_to_employee
	never ran and the Employee mirror stayed empty/stale (Dec/2026: 317 BCI guards
	with no custom_cliente, invisible to every Employee-filtered payroll view).
	Vigilante owns these fields (sync._OPS_MIRROR, fill-and-clear), so the Employee
	simply takes the Vigilante's value."""
	frappe.db.sql(
		"""
		UPDATE `tabEmployee` e
		INNER JOIN `tabVigilante` v ON v.name = e.custom_vigilante
		SET e.custom_cliente = NULLIF(v.cliente, ''),
		    e.custom_project = NULLIF(v.projecto, '')
		WHERE NOT (IFNULL(e.custom_cliente, '') <=> IFNULL(v.cliente, ''))
		   OR NOT (IFNULL(e.custom_project, '') <=> IFNULL(v.projecto, ''))
		"""
	)
	frappe.db.commit()
