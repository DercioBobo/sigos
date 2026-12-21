import frappe


def execute():
	"""Salário Base Actual / Estrutura / Em Vigor Desde wiped by saving an Employee form
	opened before the SSA was submitted: refresh them from the SSA in force."""
	from sigos.administrativos import sincronizar_salario

	for emp in frappe.get_all(
		"Salary Structure Assignment", filters={"docstatus": 1}, pluck="employee", distinct=True
	):
		sincronizar_salario(emp)
