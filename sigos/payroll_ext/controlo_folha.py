"""
Page "Controlo da Folha" — for a payroll period, where each employee stands:
Submetido / Rascunho / Negativo (a draft with negative net pay, which can't be
submitted) / Sem recibo / Congelado / Sem SSA, plus duplicated slips.

Read-only and fast: a handful of queries, nothing simulated (the "Simulação de
Salários" page is for what someone WOULD receive). Same employee resolution and
filters as Previsão de Folha / Simulação.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from sigos.administrativos import PAPEIS_SALARIO

ESTADOS = ("Submetido", "Rascunho", "Negativo", "Sem recibo", "Congelado", "Sem SSA")


@frappe.whitelist()
def dados(mes, ano, filtros=None):
	frappe.only_for(PAPEIS_SALARIO)
	from sigos.abandono import vigilantes_congelados
	from sigos.security_ops.report.previsao_de_folha.previsao_de_folha import _resolver_funcionarios
	from sigos.utils import resolver_periodo_folha

	mes, ano = cint(mes), cint(ano)
	if not (1 <= mes <= 12 and 2000 <= ano <= 2100):
		frappe.throw(_("Mês inválido."))
	inicio, fim = (getdate(d) for d in resolver_periodo_folha(mes, ano))

	f = frappe._dict(frappe.parse_json(filtros) if filtros else {})
	emps = [
		e for e in _resolver_funcionarios(f)
		if (f.tipo != "Vigilantes" or e.custom_vigilante)
		and (f.tipo != "Administrativos" or not e.custom_vigilante)
	]
	vazio = {"inicio": inicio, "fim": fim, "linhas": [], "resumo": {k: 0 for k in ESTADOS}}
	if not emps:
		return vazio
	nomes = [e.name for e in emps]

	extra = {
		e.name: e for e in frappe.get_all(
			"Employee", filters={"name": ["in", nomes]},
			fields=["name", "custom_project"])
	}

	# this period's slips (any non-cancelled), newest first; submitted wins
	slips = {}
	for s in frappe.get_all(
		"Salary Slip",
		filters={"employee": ["in", nomes], "docstatus": ["<", 2],
			"start_date": ["<=", fim], "end_date": [">=", inicio]},
		fields=["name", "employee", "docstatus", "gross_pay", "total_deduction", "net_pay",
			"payroll_entry", "custom_faltas_nao_justificadas", "custom_projecto"],
		order_by="docstatus desc, modified desc",
	):
		slips.setdefault(s.employee, []).append(s)

	congelados = vigilantes_congelados(nomes)
	com_ssa = set(frappe.get_all(
		"Salary Structure Assignment",
		filters={"employee": ["in", nomes], "docstatus": 1, "from_date": ["<=", fim]},
		pluck="employee"))

	linhas, resumo = [], {k: 0 for k in ESTADOS}
	for e in emps:
		lista = slips.get(e.name, [])
		sub = next((s for s in lista if s.docstatus == 1), None)
		s = sub or (lista[0] if lista else None)
		if sub:
			estado = "Submetido"
		elif e.name in congelados:
			estado = "Congelado"
		elif e.name not in com_ssa:
			estado = "Sem SSA"
		elif s:
			estado = "Negativo" if flt(s.net_pay) < 0 else "Rascunho"
		else:
			estado = "Sem recibo"
		resumo[estado] += 1

		linhas.append({
			"name": e.name,
			"nome": e.employee_name or e.name,
			"vigilante": e.custom_vigilante,
			"delegacao": e.custom_delegacao,
			"posto": e.custom_posto,
			"projecto": (s and s.custom_projecto) or (extra.get(e.name) or {}).get("custom_project"),
			"estado": estado,
			"recibo": s.name if s else None,
			"payroll_entry": s.payroll_entry if s else None,
			"bruto": flt(s.gross_pay) if s else 0,
			"deducoes": flt(s.total_deduction) if s else 0,
			"liquido": flt(s.net_pay) if s else 0,
			"faltas": flt(s.custom_faltas_nao_justificadas) if s else 0,
			"duplicado": [x.name for x in lista] if len(lista) > 1 else [],
		})

	return {"inicio": inicio, "fim": fim, "linhas": linhas, "resumo": resumo}

