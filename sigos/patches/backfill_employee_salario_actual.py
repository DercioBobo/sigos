import frappe


def execute():
	"""Fill the Employee tab "Salário & INSS" read-only mirrors (base / estrutura /
	desde) from each employee's SSA in force, and default Regime INSS to Normal.
	The custom fields are created by after_migrate, which runs AFTER post_model_sync
	patches on a first migrate — so create them here first."""
	from sigos.install import _load_custom_fields
	from sigos.administrativos import sincronizar_salario

	_load_custom_fields()
	frappe.clear_cache(doctype="Employee")

	frappe.db.sql("""
		UPDATE `tabEmployee` SET custom_regime_inss = 'Normal'
		WHERE IFNULL(custom_regime_inss, '') = ''
	""")
	for emp in frappe.get_all(
		"Salary Structure Assignment", filters={"docstatus": 1}, pluck="employee", distinct=True
	):
		sincronizar_salario(emp)
