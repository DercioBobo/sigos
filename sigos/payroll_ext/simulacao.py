"""
Page "Simulação de Salários" — what each employee would receive in a month, with
filters, what-if values ("E se…?") and printing.

Each slip comes from previsao_salario.prever: the real payroll code, inside a savepoint
that is rolled back. No Salary Slip is saved and no falta or loan is marked as processed.
The page calls simular/imprimir in small batches, so it can show progress and be stopped.
"""

import json

import frappe
from frappe import _
from frappe.utils import cint, flt, fmt_money, format_datetime, formatdate, getdate, now_datetime

from sigos.administrativos import PAPEIS_SALARIO
from sigos.payroll_ext.previsao_salario import prever

MAX_LOTE = 25


def _json(valor, padrao):
	if isinstance(valor, str):
		valor = json.loads(valor) if valor else None
	return valor or padrao


def _lote(employees):
	nomes = _json(employees, [])
	if not nomes or len(nomes) > MAX_LOTE:
		frappe.throw(_("Indique entre 1 e {0} funcionários de cada vez.").format(MAX_LOTE))
	return nomes


@frappe.whitelist()
def listar(mes, ano, filtros=None):
	"""The period and who is in it; the page then simulates them in batches."""
	frappe.only_for(PAPEIS_SALARIO)
	from sigos.security_ops.report.previsao_de_folha.previsao_de_folha import _resolver_funcionarios
	from sigos.utils import resolver_periodo_folha

	mes, ano = cint(mes), cint(ano)
	if not (1 <= mes <= 12 and 2000 <= ano <= 2100):
		frappe.throw(_("Mês inválido."))
	inicio, fim = resolver_periodo_folha(mes, ano)

	f = frappe._dict(_json(filtros, {}))
	if f.funcionario:  # one person asked for by name: the other filters don't apply
		f = frappe._dict(funcionario=f.funcionario, situacao="Todos")
	linhas = [
		dict(name=e.name, nome=e.employee_name or e.name, vigilante=e.custom_vigilante,
			delegacao=e.custom_delegacao, posto=e.custom_posto)
		for e in _resolver_funcionarios(f)
		if (not f.funcionario or e.name == f.funcionario)
		and (f.tipo != "Vigilantes" or e.custom_vigilante)
		and (f.tipo != "Administrativos" or not e.custom_vigilante)
	]
	return {"inicio": inicio, "fim": fim, "funcionarios": linhas}


@frappe.whitelist()
def simular(employees, inicio, fim, ajustes=None):
	"""{employee: {estado, aviso, slip, base, bruto, total_descontos, liquido, …}}"""
	frappe.only_for(PAPEIS_SALARIO)
	ajustes = _ajustes(ajustes)
	return {nome: _linha(nome, getdate(inicio), getdate(fim), ajustes) for nome in _lote(employees)}


def _linha(employee, inicio, fim, ajustes=None):
	if not frappe.has_permission("Employee", "read", employee):
		return {"estado": "Erro", "aviso": _("Sem permissão para este funcionário.")}
	ajustes, pago = _ajustes_sobre_pago(employee, inicio, fim, ajustes)
	r = prever(employee, inicio, fim, ajustes, ignorar_processada=bool(pago))
	out = {"estado": r["estado"], "aviso": r["aviso"]}
	if r["processada"]:
		p = r["processada"]
		out.update(slip=p.name, estrutura=p.salary_structure, rendimentos=p.rendimentos,
			descontos=p.descontos, bruto=flt(p.gross_pay), base=p.base, info=p.info,
			total_descontos=flt(p.gross_pay) - flt(p.net_pay), liquido=flt(p.net_pay))
	elif r["previsao"]:
		out.update(r["previsao"])
		if pago:
			out["simulou_pago"] = pago.name
		if ajustes and "base" in ajustes and not _estrutura_usa_base(out["estrutura"]):
			out["aviso"] = _("A estrutura <b>{0}</b> não usa o salário base nas suas fórmulas (o valor "
				"está fixo nela), por isso mudar o salário base não altera os rendimentos.").format(
				frappe.utils.escape_html(out["estrutura"]))
	return out


def _ajustes_sobre_pago(employee, inicio, fim, ajustes):
	"""(ajustes, paid slip or None). "E se…?" on a month already processed simulates it
	again from the same faltas the paid slip had — they're stamped as processed, so a
	fresh run would see none and the comparison would be meaningless."""
	if not ajustes:
		return ajustes, None
	pago = frappe.get_all("Salary Slip", filters={"employee": employee, "docstatus": 1,
		"start_date": ["<=", fim], "end_date": [">=", inicio]},
		fields=["name", "custom_faltas_nao_justificadas"], order_by="start_date desc", limit=1)
	if not pago:
		return ajustes, None
	if "faltas" not in ajustes:
		ajustes = dict(ajustes, faltas=flt(pago[0].custom_faltas_nao_justificadas))
	return ajustes, pago[0]


def _estrutura_usa_base(estrutura):
	return any(
		"base" in (r.formula or "")
		for r in frappe.get_cached_doc("Salary Structure", estrutura).earnings if r.amount_based_on_formula
	)


def _ajustes(valor):
	"""Validated what-if values, or None: {base, faltas, subsidio: {componente, valor}}."""
	a = _json(valor, {})
	out = {}
	for campo, rotulo in (("base", _("Salário base")), ("faltas", _("Faltas"))):
		if a.get(campo) in (None, ""):
			continue
		out[campo] = flt(a[campo])
		if out[campo] < 0:
			frappe.throw(_("{0}: o valor não pode ser negativo.").format(rotulo))
	sub = a.get("subsidio") or {}
	if flt(sub.get("valor")):
		if flt(sub["valor"]) < 0:
			frappe.throw(_("O subsídio não pode ser negativo."))
		if frappe.db.get_value("Salary Component", sub.get("componente"), "type") != "Earning":
			frappe.throw(_("Escolha o componente do subsídio extra (um rendimento)."))
		out["subsidio"] = {"componente": sub["componente"], "valor": flt(sub["valor"])}
	return out or None


# ─── Print ──────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def imprimir(employees, inicio, fim, formato=None, timbre=1, ajustes=None):
	"""Simulated slips on the chosen Salary Slip print format:
	{cabeca, folhas: [html], ignorados: [names]} — the page joins the batches."""
	frappe.only_for(PAPEIS_SALARIO)
	from frappe.www.printview import get_print_format_doc, get_print_style, get_rendered_template

	inicio, fim, ajustes = getdate(inicio), getdate(fim), _ajustes(ajustes)
	meta = frappe.get_meta("Salary Slip")
	pf = get_print_format_doc(formato, meta)
	if pf and pf.doc_type != "Salary Slip":
		frappe.throw(_("O formato <b>{0}</b> não é de Salary Slip.").format(pf.name))

	folhas, ignorados = [], []

	def desenhar(doc):
		doc.name = _("SIMULAÇÃO")
		_preencher_fetch_from(doc)
		html = get_rendered_template(
			doc, print_format=pf, meta=meta, no_letterhead=0 if cint(timbre) else 1,
			# it stays a draft: this only lets it print whatever Print Settings says
			settings={"allow_print_for_draft": 1, "add_draft_heading": 0},
		)
		folhas.append(_folha(html, ajustes))

	antes = frappe.flags.ignore_print_permissions
	frappe.flags.ignore_print_permissions = True  # an unsaved slip has none; roles checked above
	try:
		for nome in _lote(employees):
			if not frappe.has_permission("Employee", "read", nome):
				ignorados.append(frappe.db.get_value("Employee", nome, "employee_name") or nome)
				continue
			a, pago = _ajustes_sobre_pago(nome, inicio, fim, ajustes)
			if prever(nome, inicio, fim, a, usar_slip=desenhar, ignorar_processada=bool(pago))["estado"] != "OK":
				ignorados.append(frappe.db.get_value("Employee", nome, "employee_name") or nome)
	finally:
		frappe.flags.ignore_print_permissions = antes

	css = frappe.get_jenv().from_string("{{ include_style('print.bundle.css') }}").render()
	return {
		"cabeca": f"{css}<style>{get_print_style(print_format=pf)}</style>",
		"folhas": folhas,
		"ignorados": ignorados,
	}


def _folha(html, ajustes):
	notas = []
	if ajustes:
		if "base" in ajustes:
			notas.append(_("salário base {0}").format(fmt_money(ajustes["base"], 2)))
		if "faltas" in ajustes:
			notas.append(_("faltas {0}").format(f"{ajustes['faltas']:g}"))
		if "subsidio" in ajustes:
			s = ajustes["subsidio"]
			notas.append(f"{s['componente']} + {fmt_money(s['valor'], 2)}")
	valores = ""
	if notas:
		valores = f'<div>{_("Valores hipotéticos")}: {frappe.utils.escape_html("; ".join(notas))}</div>'
	return f"""<div class="sim-folha print-format">
		<div class="sim-marca">{_("SIMULAÇÃO")}</div>
		{html}
		<div class="sim-rodape"><b>{_("SIMULAÇÃO — documento sem valor oficial.")}</b>
			{_("Gerado em {0}.").format(format_datetime(now_datetime()))}{valores}</div>
	</div>"""


def _preencher_fetch_from(doc):
	"""fetch_from only runs on save: fill what the payslip layout shows (name, department…)."""
	for df in doc.meta.fields:
		if not df.fetch_from or "." not in df.fetch_from or doc.get(df.fieldname):
			continue
		link, campo = df.fetch_from.split(".", 1)
		alvo = doc.meta.get_field(link)
		if alvo and alvo.fieldtype == "Link" and doc.get(link) and frappe.get_meta(alvo.options).has_field(campo):
			doc.set(df.fieldname, frappe.db.get_value(alvo.options, doc.get(link), campo))


# ─── Excel ──────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def exportar(linhas, inicio, fim):
	"""Excel of the simulated rows on screen, one column per component."""
	frappe.only_for(PAPEIS_SALARIO)
	from frappe.utils.xlsxutils import make_xlsx

	linhas = _json(linhas, [])
	comps = {"rendimentos": [], "descontos": []}
	for l in linhas:
		for tipo, nomes in comps.items():
			for c in l.get(tipo) or []:
				if not c.get("informativo") and c["componente"] not in nomes:
					nomes.append(c["componente"])

	def soma(l, tipo, nome):
		return sum(flt(c["valor"]) for c in l.get(tipo) or []
			if c["componente"] == nome and not c.get("informativo"))

	dados = [
		[_("SIMULAÇÃO — documento sem valor oficial. Período {0} a {1}.").format(
			formatdate(inicio), formatdate(fim))],
		[_("Funcionário"), _("Nome"), _("Delegação"), _("Posto"), _("Estado"), _("Faltas"),
			*comps["rendimentos"], _("Total Rendimentos"),
			*comps["descontos"], _("Total Descontos"), _("Líquido")],
	]
	for l in linhas:
		dados.append([
			l.get("name"), l.get("nome"), l.get("delegacao"), l.get("posto"), l.get("estado"),
			(l.get("info") or {}).get("faltas"),
			*[soma(l, "rendimentos", c) for c in comps["rendimentos"]], flt(l.get("bruto")),
			*[soma(l, "descontos", c) for c in comps["descontos"]], flt(l.get("total_descontos")),
			flt(l.get("liquido")),
		])
	frappe.response["filename"] = f"Simulacao de Salarios {inicio} a {fim}.xlsx"
	frappe.response["filecontent"] = make_xlsx(dados, "Simulação").getvalue()
	frappe.response["type"] = "binary"
