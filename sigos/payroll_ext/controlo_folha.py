"""
Page "Controlo da Folha" — for a payroll period, where each employee stands:
Submetido / Rascunho / Negativo (a draft with negative net pay, which can't be
submitted) / Sem recibo / Congelado / Sem SSA, plus duplicated slips.

Read-only and fast: a handful of queries, nothing simulated (the "Simulação de
Salários" page is for what someone WOULD receive). Same employee resolution as
Previsão de Folha / Simulação, plus Categoria and the guard's estado (Reserva, …).
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from sigos.administrativos import PAPEIS_SALARIO

ESTADOS = ("Submetido", "Rascunho", "Negativo", "Sem recibo", "Congelado", "Sem SSA")
# Situação values _resolver_funcionarios handles itself (by Employee.status); any other
# value is a Vigilante.status (see estado_funcionario).
SITUACOES_EMPLOYEE = ("Activos", "Demitidos", "Todos")


@frappe.whitelist()
def dados(mes, ano, filtros=None):
	frappe.only_for(PAPEIS_SALARIO)
	from sigos.abandono import vigilantes_congelados
	from sigos.payroll_ext.estado_funcionario import funcionarios_no_estado
	from sigos.security_ops.report.previsao_de_folha.previsao_de_folha import _resolver_funcionarios
	from sigos.utils import resolver_periodo_folha

	mes, ano = cint(mes), cint(ano)
	if not (1 <= mes <= 12 and 2000 <= ano <= 2100):
		frappe.throw(_("Mês inválido."))
	inicio, fim = (getdate(d) for d in resolver_periodo_folha(mes, ano))

	f = frappe._dict(frappe.parse_json(filtros) if filtros else {})
	no_estado = None
	if f.situacao and f.situacao not in SITUACOES_EMPLOYEE:
		no_estado = funcionarios_no_estado(f.situacao)
		f.situacao = "Todos"
	emps = [
		e for e in _resolver_funcionarios(f)
		if (f.tipo != "Vigilantes" or e.custom_vigilante)
		and (f.tipo != "Administrativos" or not e.custom_vigilante)
		and (not f.categoria or e.custom_categoria == f.categoria)
		and (no_estado is None or e.name in no_estado)
	]
	vazio = {"inicio": inicio, "fim": fim, "linhas": [], "resumo": {k: 0 for k in ESTADOS}}
	if not emps:
		return vazio
	nomes = [e.name for e in emps]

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

	# Cliente: the slip's own contract says who it was that month; else the current one
	projectos = {s.custom_projecto for lista in slips.values() for s in lista if s.custom_projecto}
	cliente_do_projecto = dict(frappe.get_all(
		"Project", filters={"name": ["in", list(projectos)]},
		fields=["name", "customer"], as_list=True)) if projectos else {}
	clientes = {c for c in cliente_do_projecto.values() if c} | {e.custom_cliente for e in emps if e.custom_cliente}
	nome_cliente = dict(frappe.get_all(
		"Customer", filters={"name": ["in", list(clientes)]},
		fields=["name", "customer_name"], as_list=True)) if clientes else {}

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
		cliente = (s and cliente_do_projecto.get(s.custom_projecto)) or e.custom_cliente

		linhas.append({
			"name": e.name,
			"nome": e.employee_name or e.name,
			"vigilante": e.custom_vigilante,
			"delegacao": e.custom_delegacao,
			"posto": e.custom_posto,
			"categoria": e.custom_categoria,
			"cliente": nome_cliente.get(cliente) or cliente,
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


@frappe.whitelist()
def detalhe(recibo):
	"""One slip (draft or submitted) with every remuneração and dedução, for the modal."""
	frappe.only_for(PAPEIS_SALARIO)
	from sigos.payroll_ext.previsao_salario import _resumo_folha

	employee = frappe.db.get_value("Salary Slip", recibo, "employee")
	if not employee:
		frappe.throw(_("Recibo {0} não encontrado.").format(frappe.utils.escape_html(recibo)))
	frappe.has_permission("Employee", "read", employee, throw=True)

	s = _resumo_folha(recibo)
	bruto, liquido = flt(s.gross_pay), flt(s.net_pay)
	# HRMS takes loan repayments off the net without a deduction row — show them
	emprestimo = flt(bruto - flt(s.total_deduction) - liquido, 2)
	if emprestimo > 0:
		s.descontos.append({"componente": _("Reembolso de empréstimo"), "valor": emprestimo, "informativo": False})
	return {
		"inicio": s.start_date, "fim": s.end_date, "base": s.base, "info": s.info,
		"rendimentos": s.rendimentos, "descontos": s.descontos,
		"bruto": bruto, "total_descontos": flt(bruto - liquido, 2), "liquido": liquido,
	}

