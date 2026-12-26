import frappe
from frappe import _
from frappe.utils import getdate

from sigos.payroll_ext.estado_funcionario import ESTADO_SQL

MESES_PT = {
	1: "Janeiro", 2: "Fevereiro", 3: "Março", 4: "Abril",
	5: "Maio", 6: "Junho", 7: "Julho", 8: "Agosto",
	9: "Setembro", 10: "Outubro", 11: "Novembro", 12: "Dezembro",
}


def execute(filters=None):
	filters = filters or {}
	if not filters.get("start_date") or not filters.get("end_date"):
		return _columns(), []
	de = getdate(filters["start_date"])
	ate = getdate(filters["end_date"])

	cond = ""
	params = {"de": de, "ate": ate}
	if filters.get("company"):
		cond += " AND ss.company = %(company)s"
		params["company"] = filters["company"]
	if filters.get("project"):
		cond += " AND ss.custom_projecto = %(project)s"
		params["project"] = filters["project"]
	if filters.get("customer"):
		cond += " AND proj.customer = %(customer)s"
		params["customer"] = filters["customer"]
	if filters.get("customer_group"):
		cond += " AND cust.customer_group = %(customer_group)s"
		params["customer_group"] = filters["customer_group"]

	if filters.get("estado") and filters["estado"] != "Todos":
		cond += f" AND {ESTADO_SQL} = %(estado)s"
		params["estado"] = filters["estado"]

	if filters.get("categorias"):
		# the slip's own categoria (as it was that month); older slips may not have it
		cond += " AND COALESCE(NULLIF(ss.custom_categoria, ''), emp.custom_categoria, '') {} %(categorias)s".format(
			"NOT IN" if filters.get("excluir_categorias") else "IN")
		params["categorias"] = tuple(frappe.parse_json(filters["categorias"]))

	# custom_contanib (NIB) lives on Employee, not Salary Slip — the old script
	# assumed it was on the slip itself, which never worked; joined here instead.
	# Project is joined (left, since custom_projecto can be blank) to filter by
	# customer — a Salary Slip only carries the project, not the customer. Customer
	# is joined (left, off Project) to filter by customer_group — neither the slip
	# nor the project carries the group directly.
	rows = frappe.db.sql(
		f"""
		SELECT
			emp.custom_contanib AS conta,
			ROUND(ss.net_pay, 2) AS valor,
			ss.employee_name AS nome_beneficiario
		FROM `tabSalary Slip` ss
		INNER JOIN `tabEmployee` emp ON emp.name = ss.employee
		LEFT JOIN `tabVigilante` vig ON vig.name = emp.custom_vigilante
		LEFT JOIN `tabProject` proj ON proj.name = ss.custom_projecto
		LEFT JOIN `tabCustomer` cust ON cust.name = proj.customer
		WHERE ss.docstatus = 1
		  AND ss.start_date >= %(de)s
		  AND ss.end_date <= %(ate)s
		  {cond}
		ORDER BY ss.employee_name
		""",
		params,
		as_dict=True,
	)

	# A payroll period is filed under the month it ends in (resolver_periodo_folha).
	descritivo_debito = _("Pag do Salário {0}").format(_(MESES_PT[ate.month]))
	descritivo_credito = _("Pag de Salario")

	data = []
	for i, r in enumerate(rows, start=1):
		data.append({
			"seq": i,
			"conta": r.conta or "",
			"valor": r.valor,
			"descritivo_debito": descritivo_debito,
			"descritivo_credito": descritivo_credito,
			"nome_beneficiario": r.nome_beneficiario,
		})

	return _columns(), data


def _columns():
	return [
		{"label": _("Seq"), "fieldname": "seq", "fieldtype": "Int", "width": 60},
		{"label": _("Conta"), "fieldname": "conta", "fieldtype": "Data", "width": 160},
		{"label": _("Valor"), "fieldname": "valor", "fieldtype": "Currency", "width": 120},
		{"label": _("Descritivo a Débito"), "fieldname": "descritivo_debito", "fieldtype": "Data", "width": 180},
		{"label": _("Descritivo a Crédito"), "fieldname": "descritivo_credito", "fieldtype": "Data", "width": 150},
		{"label": _("Nome Beneficiário"), "fieldname": "nome_beneficiario", "fieldtype": "Data", "width": 220},
	]
