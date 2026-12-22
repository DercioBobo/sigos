import frappe


def execute():
	"""Seed the new Outras Deducoes.projecto/cliente fields (fetch_from the
	Employee's custom_project/custom_cliente) on existing records — fetch_from
	only fires on change/save, and submitted records are never re-saved."""
	frappe.reload_doc("payroll_ext", "doctype", "outras_deducoes")
	frappe.db.sql(
		"""
		UPDATE `tabOutras Deducoes` d
		INNER JOIN `tabEmployee` e ON e.name = d.funcionario
		SET d.projecto = IFNULL(NULLIF(d.projecto, ''), e.custom_project),
		    d.cliente = IFNULL(NULLIF(d.cliente, ''), e.custom_cliente)
		WHERE IFNULL(d.projecto, '') = '' OR IFNULL(d.cliente, '') = ''
		"""
	)
	frappe.db.commit()
