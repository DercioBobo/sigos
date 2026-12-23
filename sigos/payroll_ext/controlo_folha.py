"""
Page "Controlo da Folha" — for a payroll period, where each employee stands:
Submetido / Rascunho / Negativo (a draft with negative net pay, which can't be
submitted) / Sem recibo / Congelado / Sem SSA, plus duplicated slips and earlier
months left without a submitted slip ("em atraso" — the snowball that let
Sep–Nov drafts sit unnoticed).

Read-only and fast: a handful of queries, nothing simulated (the "Simulação de
Salários" page is for what someone WOULD receive). Same employee resolution and
filters as Previsão de Folha / Simulação.
"""

import frappe
from frappe import _
from frappe.utils import add_months, cint, flt, getdate

from sigos.administrativos import PAPEIS_SALARIO

MESES_ATRASO = 6
ESTADOS = ("Submetido", "Rascunho", "Negativo", "Sem recibo", "Congelado", "Sem SSA")
MESES = ("Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez")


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
			fields=["name", "date_of_joining", "relieving_date", "custom_project"])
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

	atrasos = _meses_em_atraso(nomes, extra, inicio, mes, ano, resolver_periodo_folha)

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
			"atraso": atrasos.get(e.name, []),
		})

	return {"inicio": inicio, "fim": fim, "linhas": linhas, "resumo": resumo}


def _meses_em_atraso(nomes, extra, inicio, mes, ano, resolver_periodo_folha):
	"""{employee: ["Set/26", ...]} — earlier periods (up to MESES_ATRASO back) with
	no submitted slip, counted only from when the employee joined AND from the
	first payroll ever submitted in the system (months before go-live aren't late)."""
	primeiro = frappe.get_all("Salary Slip", filters={"docstatus": 1}, pluck="start_date",
		order_by="start_date asc", limit=1)
	if not primeiro:
		return {}
	primeiro = getdate(primeiro[0])
	ref = getdate(f"{ano}-{mes:02d}-01")
	periodos = []
	for i in range(1, MESES_ATRASO + 1):
		m = add_months(ref, -i)
		ini, fim_p = (getdate(d) for d in resolver_periodo_folha(m.month, m.year))
		if fim_p >= primeiro:
			periodos.append((ini, fim_p, f"{MESES[m.month - 1]}/{str(m.year)[2:]}"))
	if not periodos:
		return {}

	pagos = {}
	for s in frappe.get_all(
		"Salary Slip",
		filters={"employee": ["in", nomes], "docstatus": 1,
			"end_date": [">=", min(p[0] for p in periodos)], "start_date": ["<", inicio]},
		fields=["employee", "start_date", "end_date"],
	):
		pagos.setdefault(s.employee, []).append((getdate(s.start_date), getdate(s.end_date)))

	out = {}
	for emp in nomes:
		x = extra.get(emp) or {}
		entrou = getdate(x.get("date_of_joining")) if x.get("date_of_joining") else None
		saiu = getdate(x.get("relieving_date")) if x.get("relieving_date") else None
		falta = [
			rotulo for ini, fim_p, rotulo in reversed(periodos)
			if (not entrou or entrou <= fim_p) and (not saiu or saiu >= ini)
			and not any(a <= fim_p and b >= ini for a, b in pagos.get(emp, []))
		]
		if falta:
			out[emp] = falta
	return out
