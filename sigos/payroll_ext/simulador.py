"""
Page "Simulador de Salário" — a salary for ANYONE (no real employee needed), for
negotiation: from the gross find the net, or from the net the gross.

Uses the platform's own rules: the chosen Salary Structure's rows are evaluated with
its formulas and conditions — Salário Base, INSS, IRPS, Sindicato, whatever it has —
in the same order and with the same names HRMS gives them (component abbreviations,
base, gross_pay, …). The INSS/IRPS bases leave out the earnings ticked "Não Sujeito a
INSS / IRPS" on their Salary Component, exactly as sigos.payroll_ext.salary_slip does
on a real slip. Subsídios come from the platform's earning components; extra
deductions are free; any deduction of the structure can be left out (e.g. Sindicato).

Assumes a full month (no faltas, every day paid). Nothing is saved.
"""

import builtins
import json
import math

import frappe
from frappe import _
from frappe.utils import ceil, cint, flt, floor, get_first_day, get_last_day, getdate, rounded

from sigos.administrativos import PAPEIS_SALARIO, REGIMES_INSS

DIAS = 30
# the same helpers HRMS lets a Salary Structure formula call
FUNCOES = {
	"int": int, "float": float, "long": int, "round": round, "rounded": rounded,
	"date": getdate, "getdate": getdate, "get_first_day": get_first_day,
	"get_last_day": get_last_day, "ceil": ceil, "floor": floor,
}
_NOMES_RESERVADOS = set(FUNCOES) | set(dir(builtins)) | {"frappe", "True", "False", "None"}


def _json(v, padrao):
	if isinstance(v, str):
		return json.loads(v) if v else padrao
	return v if v is not None else padrao


@frappe.whitelist()
def opcoes():
	"""Structures to choose from (default = SIGOS Settings), earning components (subsídios)
	with their INSS/IRPS exemption, and the INSS regimes."""
	frappe.only_for(PAPEIS_SALARIO)
	padrao = frappe.db.get_single_value("SIGOS Settings", "estrutura_salarial_padrao")
	estruturas = frappe.get_all("Salary Structure", filters={"docstatus": 1, "is_active": "Yes"},
		pluck="name", order_by="name")
	return {
		"estruturas": estruturas,
		"padrao": padrao if padrao in estruturas else (estruturas[0] if estruturas else None),
		"subsidios": [
			{"name": c.name, "nao_inss": cint(c.get("custom_nao_sujeito_inss")), "nao_irps": cint(c.get("custom_nao_sujeito_irps"))}
			for c in _componentes(tipo="Earning").values()
		],
		"regimes_inss": list(REGIMES_INSS),
	}


@frappe.whitelist()
def calcular(dados):
	"""dados: {estrutura, modo: "bruto" | "liquido", base, liquido, regime_inss,
	subsidios: [{componente, valor}], descontos: [{descricao, valor}], remover: [componente]}.
	modo "liquido" finds the base salary that gives that net (bisection — net grows with
	the base) and returns the full calculation at that base."""
	frappe.only_for(PAPEIS_SALARIO)
	d = frappe._dict(_json(dados, {}))
	if not d.estrutura or not frappe.db.exists("Salary Structure", {"name": d.estrutura, "docstatus": 1}):
		frappe.throw(_("Escolha uma Estrutura Salarial submetida."))
	subsidios = [
		{"componente": s.get("componente"), "valor": flt(s.get("valor"))}
		for s in _json(d.subsidios, []) if s.get("componente") and flt(s.get("valor"))
	]
	descontos = [
		{"descricao": (s.get("descricao") or "").strip() or _("Outro desconto"), "valor": flt(s.get("valor"))}
		for s in _json(d.descontos, []) if flt(s.get("valor"))
	]
	for v in [s["valor"] for s in subsidios] + [s["valor"] for s in descontos]:
		if v < 0:
			frappe.throw(_("Os valores não podem ser negativos."))
	remover = set(_json(d.remover, []))
	regime = d.regime_inss if d.regime_inss in REGIMES_INSS else "Normal"
	args = (d.estrutura, subsidios, descontos, remover, regime)

	if d.modo == "liquido":
		alvo = flt(d.liquido)
		if alvo <= 0:
			frappe.throw(_("Indique o líquido pretendido."))
		res = _base_para_liquido(alvo, *args)
		res["alvo"] = alvo
	else:
		base = flt(d.base)
		if base < 0:
			frappe.throw(_("O salário base não pode ser negativo."))
		res = _calcular(base, *args)
	res["modo"] = d.modo or "bruto"
	return res


# ─── Engine ─────────────────────────────────────────────────────────────────────

def _componentes(tipo=None, nomes=None):
	meta = frappe.get_meta("Salary Component")
	campos = ["name", "salary_component_abbr", "type"] + [
		f for f in ("custom_nao_sujeito_inss", "custom_nao_sujeito_irps") if meta.has_field(f)]
	filtros = {}
	if tipo:
		filtros["type"] = tipo
	if nomes is not None:
		filtros["name"] = ["in", list(nomes) or [""]]
	if meta.has_field("disabled"):
		filtros["disabled"] = 0
	return {c.name: c for c in frappe.get_all("Salary Component", filters=filtros, fields=campos, order_by="name")}


def _avaliar(expr, dados, em_falta):
	"""HRMS-style evaluation. Names a formula uses that don't exist outside a real slip
	(an employee field, a SIGOS counter) count as 0 and are reported."""
	expr = (expr or "").strip().replace("\n", " ")
	if not expr:
		return None
	for nome in compile(expr, "<formula>", "eval").co_names:
		if nome not in dados and nome not in _NOMES_RESERVADOS:
			dados[nome] = 0
			em_falta.add(nome)
	return frappe.safe_eval(expr, dict(FUNCOES), dados)


def _linha(row, dados, em_falta):
	"""Amount of a structure row, or None when its condition is false."""
	if row.condition and not _avaliar(row.condition, dados, em_falta):
		return None
	if row.amount_based_on_formula and row.formula:
		return flt(_avaliar(row.formula, dados, em_falta), 2)
	return flt(row.amount, 2)


def _calcular(base, estrutura, subsidios, descontos, remover, regime):
	est = frappe.get_cached_doc("Salary Structure", estrutura)
	comps = _componentes(nomes={r.salary_component for r in est.earnings + est.deductions}
		| {s["componente"] for s in subsidios})
	em_falta, avisos = set(), []
	dados = {
		"base": flt(base), "variable": 0,
		"payment_days": DIAS, "total_working_days": DIAS,
		"custom_dias_de_trabalho": DIAS, "custom_dias_trabalhados": DIAS,
		"custom_faltas_no_mes": 0, "custom_faltas_justificadas": 0, "custom_faltas_nao_justificadas": 0,
		"custom_regime_inss": regime,
	}
	for r in est.earnings + est.deductions:
		if r.abbr:
			dados.setdefault(r.abbr, 0)

	rendimentos = []
	for r in est.earnings:
		v = _linha(r, dados, em_falta)
		if v is None:
			continue
		if r.abbr:
			dados[r.abbr] = v
		rendimentos.append({"componente": r.salary_component, "valor": v, "origem": _("Estrutura"),
			"informativo": bool(r.statistical_component or r.do_not_include_in_total)})
	for s in subsidios:
		c = comps.get(s["componente"])
		if not c or c.type != "Earning":
			frappe.throw(_("{0} não é um componente de rendimento.").format(frappe.bold(s["componente"])))
		if c.salary_component_abbr:
			dados[c.salary_component_abbr] = flt(dados.get(c.salary_component_abbr)) + s["valor"]
		rendimentos.append({"componente": c.name, "valor": s["valor"], "origem": _("Subsídio"), "informativo": False})

	somam = [x for x in rendimentos if not x["informativo"]]
	bruto = flt(sum(x["valor"] for x in somam), 2)
	isento = lambda campo: flt(sum(x["valor"] for x in somam if cint((comps.get(x["componente"]) or {}).get(campo))), 2)
	nao_inss, nao_irps = isento("custom_nao_sujeito_inss"), isento("custom_nao_sujeito_irps")
	dados.update(gross_pay=bruto, custom_nao_sujeito_inss=nao_inss, custom_nao_sujeito_irps=nao_irps,
		custom_taxable_earnings=flt(bruto - nao_irps, 2))

	descontos_out, da_estrutura = [], []
	for r in est.deductions:
		da_estrutura.append(r.salary_component)
		if r.salary_component in remover:
			continue
		if r.get("variable_based_on_taxable_salary"):
			avisos.append(_("{0} é calculado pela tabela de imposto do HRMS, que este simulador não reproduz — ficou de fora.")
				.format(frappe.bold(r.salary_component)))
			continue
		v = _linha(r, dados, em_falta)
		if v is None:
			continue
		if r.abbr:
			dados[r.abbr] = v
		descontos_out.append({"componente": r.salary_component, "valor": v, "origem": _("Estrutura"),
			"informativo": bool(r.statistical_component or r.do_not_include_in_total)})
	for s in descontos:
		descontos_out.append({"componente": s["descricao"], "valor": s["valor"], "origem": _("Adicional"), "informativo": False})

	total = flt(sum(x["valor"] for x in descontos_out if not x["informativo"]), 2)
	if em_falta:
		avisos.append(_("As fórmulas usam {0}, que só existe num recibo real — considerado 0.")
			.format(", ".join(sorted(em_falta))))
	return {
		"estrutura": estrutura, "base": flt(base, 2),
		"rendimentos": rendimentos, "descontos": descontos_out,
		"bruto": bruto, "total_descontos": total, "liquido": flt(bruto - total, 2),
		"base_inss": flt(bruto - nao_inss, 2), "base_irps": flt(bruto - nao_irps, 2),
		"descontos_estrutura": da_estrutura, "removidos": sorted(remover & set(da_estrutura)),
		"avisos": avisos,
	}


def _base_para_liquido(alvo, *args):
	"""Smallest base (to the cent) whose net reaches `alvo`."""
	lo, hi = 0.0, max(alvo, 1.0)
	for _i in range(40):  # grow until the net passes the target
		if _calcular(hi, *args)["liquido"] >= alvo:
			break
		lo, hi = hi, hi * 2
	else:
		frappe.throw(_("Não foi possível chegar a esse líquido com estes descontos."))
	for _i in range(60):
		if hi - lo < 0.005:
			break
		meio = (lo + hi) / 2
		if _calcular(meio, *args)["liquido"] >= alvo:
			hi = meio
		else:
			lo = meio
	res = _calcular(math.ceil(hi * 100) / 100, *args)
	return res
