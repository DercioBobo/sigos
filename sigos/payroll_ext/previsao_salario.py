"""
Previsão de salário — everything an employee (vigilante or administrativo) earns and
has deducted in the current payroll period, for the Employee tab "Salário & INSS"
(HR only).

Not a second implementation of payroll: it builds the real HRMS Salary Slip in
preview mode (unsaved; same path as Salary Structure's "Preview Salary Slip"), runs
the exact SIGOS payroll steps on it (salary_slip_hooks.passos_folha — the list
before_validate itself runs) and recalculates like a real save does. Each step tags
the rows it adds/changes, which gives every line its "Origem". Everything runs inside
a savepoint that is rolled back, so nothing a step might write survives.

If the current period was already processed (a submitted slip overlaps it), that
slip is shown instead of a preview.
"""

import frappe
from frappe import _
from frappe.utils import add_months, flt, getdate, today

ORIGEM_ESTRUTURA = "Estrutura Salarial"
ORIGEM_HRMS = "Calculado (HRMS)"


def periodo_actual(ref=None):
	"""(inicio, fim) of the payroll period containing ref, honouring dia_corte_folha."""
	from sigos.utils import resolver_periodo_folha

	ref = getdate(ref or today())
	for delta in (0, 1):
		m = add_months(ref, delta)
		ini, fim = resolver_periodo_folha(m.month, m.year)
		if getdate(ini) <= ref <= getdate(fim):
			return getdate(ini), getdate(fim)
	ini, fim = resolver_periodo_folha(ref.month, ref.year)
	return getdate(ini), getdate(fim)


@frappe.whitelist()
def get_previsao_salario(employee):
	from sigos.administrativos import PAPEIS_TAB_SALARIO

	frappe.only_for(PAPEIS_TAB_SALARIO)
	inicio, fim = periodo_actual()
	res = prever(employee, inicio, fim)
	res["ultima"] = _ultima_folha(employee, excluir=res["processada"].name if res["processada"] else None)
	return res


def prever(employee, inicio, fim, ajustes=None, usar_slip=None, ignorar_processada=False):
	"""One employee's slip for a period: the submitted one if there is one ("processada"),
	else a simulation ("previsao"), else "aviso" says why not. Nothing is ever saved.

	ajustes = what-if values (sigos.payroll_ext.simulacao). usar_slip(doc) is called with
	the simulated Salary Slip before everything is rolled back (e.g. to print it).
	ignorar_processada: simulate even when the month was already processed ("E se…?" on a
	paid month — the caller passes that slip's faltas in ajustes, since they're already
	stamped as processed and a fresh simulation would otherwise see none)."""
	emp = frappe.db.get_value(
		"Employee", employee, ["name", "custom_vigilante", "custom_categoria", "company"], as_dict=True
	)
	if not emp:
		frappe.throw(_("Funcionário {0} não encontrado.").format(employee))

	res = {
		"periodo": {"inicio": inicio, "fim": fim},
		"estado": None,
		"previsao": None,
		"processada": None,
		"ultima": None,
		"aviso": None,
	}

	processada = frappe.get_all(
		"Salary Slip",
		filters={"employee": employee, "docstatus": 1, "start_date": ["<=", fim], "end_date": [">=", inicio]},
		pluck="name", order_by="start_date desc", limit=1,
	)
	if processada and not ignorar_processada:
		res["estado"] = "Processada"
		res["processada"] = _resumo_folha(processada[0])
		return res

	ssa = frappe.get_all(
		"Salary Structure Assignment",
		filters={"employee": employee, "docstatus": 1, "from_date": ["<=", fim]},
		fields=["salary_structure", "base", "from_date"],
		order_by="from_date desc", limit=1,
	)
	if not ssa:
		res["estado"] = "Sem Estrutura"
		res["aviso"] = _("Sem Estrutura Salarial atribuída para este período — defina o salário primeiro.")
		return res

	if emp.custom_vigilante:
		from sigos.abandono import vigilantes_congelados
		if vigilantes_congelados([employee]).get(employee):
			res["estado"] = "Congelado"
			res["aviso"] = _("Salário <b>congelado</b> (Abandono de Posto) — não é processado enquanto não for descongelado no Vigilante.")
			return res

	erro = None
	frappe.db.savepoint("sigos_previsao_salario")
	try:
		if ajustes and ajustes.get("base") is not None:
			_aplicar_base(emp.name, ssa[0], ajustes["base"])
		doc, origens = _montar_slip(emp, ssa[0], inicio, fim, ajustes)
		res["previsao"] = _resumo_simulacao(doc, origens, ssa[0])
		if usar_slip:
			usar_slip(doc)
		res["estado"] = "OK"
	except Exception as e:
		erro = frappe.get_traceback()
		res["estado"], res["previsao"] = "Erro", None
		res["aviso"] = _("Não foi possível calcular a previsão: {0}").format(
			frappe.utils.escape_html(frappe.utils.strip_html(str(e))))
	finally:
		frappe.db.rollback(save_point="sigos_previsao_salario")
		frappe.local.message_log = []  # step msgprints are not for this screen
	if erro:  # after the rollback, or the log entry would be undone with it
		frappe.log_error(title="SIGOS Previsão de Salário", message=erro)
	return res


def _aplicar_base(employee, ssa, base):
	"""What-if base salary: written to the employee's SSAs INSIDE the savepoint, so the
	structure's formulas and every SIGOS step (faltas, dobras…) read it, then undone."""
	frappe.db.sql(
		"UPDATE `tabSalary Structure Assignment` SET base = %s WHERE employee = %s AND docstatus = 1",
		(flt(base), employee),
	)
	ssa.base = flt(base)


def _montar_slip(emp, ssa, inicio, fim, ajustes=None):
	"""(Salary Slip in memory, {id(row): (origem, variavel)}). ajustes: `faltas` replaces the
	unjustified faltas; `subsidio` {componente, valor} is one more earning."""
	ajustes = ajustes or {}
	from hrms.payroll.doctype.salary_structure.salary_structure import make_salary_slip
	from sigos.payroll_ext import salary_slip_hooks as h

	alvo = frappe.new_doc("Salary Slip")
	alvo.employee = emp.name
	alvo.posting_date = fim
	alvo.start_date = inicio
	alvo.end_date = fim

	doc = make_salary_slip(
		ssa.salary_structure, target_doc=alvo, employee=emp.name, posting_date=fim, for_preview=1,
	)
	# fetch_from isn't applied to an unsaved doc — set what the SIGOS steps read.
	doc.custom_vigilante = emp.custom_vigilante
	doc.custom_categoria = emp.custom_categoria

	h.before_insert(doc, None)

	origens = {}  # id(row) -> (origem, variavel)
	ignorar = {h._bloquear_salario_congelado, h._validar_periodo_sem_sobreposicao}  # handled above
	for passo, origem, variavel in h.passos_folha():
		if passo in ignorar:
			continue
		antes = {id(r): flt(r.amount) for t in ("earnings", "deductions") for r in doc.get(t)}
		passo(doc)
		if passo is h._compute_faltas_nao_justificadas and ajustes.get("faltas") is not None:
			doc.custom_faltas_nao_justificadas = flt(ajustes["faltas"])
			doc.custom_faltas_no_mes = flt(ajustes["faltas"]) + flt(doc.custom_faltas_justificadas)
		if not origem:
			continue
		for t in ("earnings", "deductions"):
			for r in doc.get(t):
				if id(r) not in antes or antes[id(r)] != flt(r.amount):
					origens[id(r)] = (origem, variavel)

	subsidio = ajustes.get("subsidio")
	if subsidio:
		linha = doc.append("earnings", {
			"salary_component": subsidio["componente"], "amount": flt(subsidio["valor"])})
		origens[id(linha)] = ("E se…?", False)

	doc.calculate_net_pay()  # same recalculation a real save runs after before_validate
	h.reaplicar_faltas_sigos(doc)  # ...and the validate hook that undoes the structure's Faltas formula
	return doc, origens


def _resumo_simulacao(doc, origens, ssa):
	estrutura = frappe.get_cached_doc("Salary Structure", ssa.salary_structure)
	da_estrutura = {r.salary_component for t in ("earnings", "deductions") for r in estrutura.get(t)}

	def linhas(tipo):
		out = []
		for r in doc.get(tipo):
			if not flt(r.amount):
				continue
			origem, variavel = origens.get(id(r), (None, False))
			out.append({
				"componente": r.salary_component,
				"valor": flt(r.amount),
				"origem": origem or (ORIGEM_ESTRUTURA if r.salary_component in da_estrutura else ORIGEM_HRMS),
				"variavel": variavel,
				"informativo": bool(r.do_not_include_in_total),
			})
		return out

	return {
		"estrutura": ssa.salary_structure,
		"base": flt(ssa.base),
		"rendimentos": linhas("earnings"),
		"descontos": linhas("deductions"),
		"bruto": flt(doc.gross_pay),
		"total_descontos": flt(doc.total_deduction) + flt(doc.get("total_loan_repayment")),
		"liquido": flt(doc.net_pay),
		"info": {
			"dias_de_trabalho": doc.get("custom_dias_de_trabalho"),
			"dias_trabalhados": doc.get("custom_dias_trabalhados"),
			"faltas": doc.get("custom_faltas_no_mes") or 0,
			"faltas_justificadas": doc.get("custom_faltas_justificadas") or 0,
			"faltas_nao_justificadas": doc.get("custom_faltas_nao_justificadas") or 0,
			"dobras": doc.get("custom_dobras_no_mes") or 0,
			"meias_dobras": doc.get("custom_meias_dobras_no_mes") or 0,
			"horas_extras": doc.get("custom_horas_extras_no_mes") or 0,
		},
	}


def _resumo_folha(nome):
	s = frappe.db.get_value(
		"Salary Slip", nome,
		["name", "employee", "start_date", "end_date", "gross_pay", "total_deduction", "net_pay", "salary_structure",
			"custom_dias_de_trabalho", "custom_dias_trabalhados", "custom_faltas_no_mes",
			"custom_faltas_justificadas", "custom_faltas_nao_justificadas"],
		as_dict=True,
	)
	s.info = {
		"dias_de_trabalho": s.custom_dias_de_trabalho,
		"dias_trabalhados": s.custom_dias_trabalhados,
		"faltas": flt(s.custom_faltas_no_mes),
		"faltas_justificadas": flt(s.custom_faltas_justificadas),
		"faltas_nao_justificadas": flt(s.custom_faltas_nao_justificadas),
	}
	s.base = flt(frappe.db.get_value(
		"Salary Structure Assignment",
		{"employee": s.employee, "salary_structure": s.salary_structure, "docstatus": 1,
			"from_date": ["<=", s.end_date]},
		"base", order_by="from_date desc",
	))
	detalhe = frappe.get_all(
		"Salary Detail",
		filters={"parenttype": "Salary Slip", "parent": nome},
		fields=["parentfield", "salary_component", "amount", "do_not_include_in_total"],
		order_by="parentfield asc, idx asc",
	)

	def linhas(campo):
		return [
			{"componente": d.salary_component, "valor": flt(d.amount), "informativo": bool(d.do_not_include_in_total)}
			for d in detalhe if d.parentfield == campo and flt(d.amount)
		]

	s.rendimentos = linhas("earnings")
	s.descontos = linhas("deductions")
	return s


def _ultima_folha(employee, excluir=None):
	filtros = {"employee": employee, "docstatus": 1}
	if excluir:
		filtros["name"] = ["!=", excluir]
	nome = frappe.get_all("Salary Slip", filters=filtros, pluck="name", order_by="start_date desc", limit=1)
	return _resumo_folha(nome[0]) if nome else None
