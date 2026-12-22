import frappe


def execute():
	"""Ausência Administrativa Linha.numero_mecanografico was fetched from HRMS's
	employee_number; SIGOS keeps the número in Employee.custom_mecanografico.
	Re-fill existing lines (submitted included — it's a display copy)."""
	frappe.reload_doc("payroll_ext", "doctype", "ausencia_administrativa_linha")
	frappe.db.sql(
		"""
		UPDATE `tabAusencia Administrativa Linha` l
		JOIN `tabEmployee` e ON e.name = l.funcionario
		SET l.numero_mecanografico = e.custom_mecanografico
		WHERE IFNULL(e.custom_mecanografico, '') != ''
		  AND NOT (IFNULL(l.numero_mecanografico, '') <=> e.custom_mecanografico)
		"""
	)
	frappe.db.commit()
