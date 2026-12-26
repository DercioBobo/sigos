"""
Estado filter shared by the payroll reports (Folha Processada, File).

The filter values are Vigilante.status itself, read as it is TODAY — a Salary Slip
does not record the status the guard had that month. Administrativos have no
Vigilante, so theirs is derived from Employee.status.
"""

import frappe

# Expects the aliases `emp` (Employee) and `vig` (Vigilante, LEFT JOINed on
# emp.custom_vigilante).
ESTADO_SQL = """COALESCE(NULLIF(vig.status, ''), CASE emp.status
	WHEN 'Active' THEN 'Activo'
	WHEN 'Left' THEN 'Demitido'
	ELSE 'Inactivo' END)"""


def funcionarios_no_estado(estado):
	"""Names of the Employees currently in this estado."""
	return set(frappe.db.sql_list(
		f"""
		SELECT emp.name
		FROM `tabEmployee` emp
		LEFT JOIN `tabVigilante` vig ON vig.name = emp.custom_vigilante
		WHERE {ESTADO_SQL} = %s
		""",
		(estado,),
	))
