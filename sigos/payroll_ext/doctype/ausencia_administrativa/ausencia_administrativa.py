"""
Ausencia Administrativa — the administrativos' equivalent of Ausencias: one sheet per
date, many employees on it (child table Ausencia Administrativa Linha). One kind of falta
only: each day = 1 falta (no turno weighting). A row may span several consecutive days
(`dias`) starting at the sheet's date.

Payroll reads the rows (salary_slip_hooks._faltas_admin_pendentes): justified rows
count but aren't deducted; each row is stamped processado_em_folha on slip submit.
"""

import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, date_diff, flt, getdate

LINHA = "Ausencia Administrativa Linha"


class AusenciaAdministrativa(Document):

	def validate(self):
		if not self.faltas:
			frappe.throw(_("Adicione pelo menos um funcionário."), title=_("Sem Funcionários"))
		vistos = set()
		for r in self.faltas:
			if r.funcionario in vistos:
				frappe.throw(_("<b>{0}</b> aparece mais de uma vez nesta folha.").format(
					r.nome_do_funcionario or r.funcionario))
			vistos.add(r.funcionario)
			self._validar_administrativo(r)
			r.dias = max(cint(r.dias) or 1, 1)
			r.data_inicio = self.data
			r.data_fim = add_days(self.data, r.dias - 1)
			r.n_de_faltas = r.dias
		self._validar_sobreposicao()
		self.n_funcionarios = len(self.faltas)
		self.total_faltas = sum(flt(r.n_de_faltas) for r in self.faltas)

	def _validar_administrativo(self, r):
		vig = frappe.db.get_value("Employee", r.funcionario, "custom_vigilante")
		if vig:
			frappe.throw(
				_("<b>{0}</b> é vigilante (<b>{1}</b>) — as faltas dos vigilantes registam-se em "
				  "<b>Ausências</b>.").format(r.nome_do_funcionario or r.funcionario, vig),
				title=_("Não é Administrativo"),
			)

	def _validar_sobreposicao(self):
		for r in self.faltas:
			conflito = frappe.db.sql(f"""
				SELECT p.name FROM `tab{LINHA}` l
				JOIN `tabAusencia Administrativa` p ON p.name = l.parent
				WHERE l.funcionario = %(f)s AND p.docstatus < 2 AND p.name != %(me)s
				  AND l.data_inicio <= %(fim)s AND l.data_fim >= %(ini)s
				LIMIT 1
			""", {"f": r.funcionario, "me": self.name or "", "ini": r.data_inicio, "fim": r.data_fim})
			if conflito:
				frappe.throw(
					_("<b>{0}</b> já tem falta registada na folha <b>{1}</b> num período que se sobrepõe.").format(
						r.nome_do_funcionario or r.funcionario, conflito[0][0]),
					title=_("Falta Duplicada"),
				)

	def before_update_after_submit(self):
		antes = self.get_doc_before_save()
		if not antes:
			return
		antigas = {r.name: r for r in antes.faltas}
		for r in self.faltas:
			a = antigas.get(r.name)
			if a and a.justificada != r.justificada and _folha_submetida(r.processado_em_folha):
				frappe.throw(_("A falta de <b>{0}</b> já foi processada na folha <b>{1}</b>. Cancele a folha "
				               "antes de alterar a justificação.").format(
					r.nome_do_funcionario or r.funcionario, r.processado_em_folha))
		self.total_faltas = sum(flt(r.n_de_faltas) for r in self.faltas)

	def before_cancel(self):
		for r in self.faltas:
			if _folha_submetida(r.processado_em_folha):
				frappe.throw(_("A falta de <b>{0}</b> já foi processada na folha <b>{1}</b>. Cancele a folha "
				               "primeiro.").format(r.nome_do_funcionario or r.funcionario, r.processado_em_folha))

	def on_submit(self):
		for r in self.faltas:
			_comentar(r.funcionario, self.name, _("Falta registada: <b>{0}</b> dia(s) a partir de {1}{2}.").format(
				cint(r.dias), frappe.format_value(self.data, {"fieldtype": "Date"}),
				" — justificada" if r.justificada else ""))

	def on_cancel(self):
		for r in self.faltas:
			_comentar(r.funcionario, self.name, _("Falta de {0} cancelada.").format(
				frappe.format_value(self.data, {"fieldtype": "Date"})))


def _folha_submetida(slip):
	return bool(slip and frappe.db.get_value("Salary Slip", slip, "docstatus") == 1)


def _comentar(employee, nome, texto):
	try:
		frappe.get_doc("Employee", employee).add_comment(
			"Info", f'{texto} <a href="/app/ausencia-administrativa/{nome}">{nome}</a>')
	except Exception:
		frappe.log_error(frappe.get_traceback(), "SIGOS Ausencia Administrativa")


# ─── Deck endpoints ──────────────────────────────────────────────────────────────

@frappe.whitelist()
def get_administrativos(data, excluir=None):
	"""Roster for the deck search: every active administrativo, flagged when they
	already have a falta covering `data` in another sheet (ja_registado) or are on an
	approved leave that day (licenca) — both shown greyed, like Ausências."""
	frappe.has_permission("Ausencia Administrativa", "read", throw=True)
	data = getdate(data)
	rows = frappe.get_all(
		"Employee",
		filters={"status": "Active", "custom_vigilante": ["is", "not set"]},
		# SIGOS keeps the número mecanográfico in custom_mecanografico (sigos.mecanografico),
		# not HRMS's employee_number — aliased so the deck JS keeps reading employee_number.
		fields=["name", "employee_name", "custom_mecanografico as employee_number", "department", "designation"],
		order_by="department asc, employee_name asc",
		limit_page_length=0,
	)
	if not rows:
		return []

	registados = {
		r.funcionario: r.parent for r in frappe.db.sql(f"""
			SELECT l.funcionario, l.parent FROM `tab{LINHA}` l
			JOIN `tabAusencia Administrativa` p ON p.name = l.parent
			WHERE p.docstatus < 2 AND p.name != %(me)s
			  AND l.data_inicio <= %(d)s AND l.data_fim >= %(d)s
		""", {"d": data, "me": excluir or ""}, as_dict=True)
	}
	licencas = {
		l.employee: l.leave_type for l in frappe.get_all(
			"Leave Application",
			filters={"docstatus": 1, "status": "Approved", "from_date": ["<=", data], "to_date": [">=", data]},
			fields=["employee", "leave_type"],
		)
	}
	for r in rows:
		r.ja_registado = registados.get(r.name)
		r.licenca = licencas.get(r.name)
	return rows


@frappe.whitelist()
def get_valores(funcionarios, data, excluir=None):
	"""Per employee: faltas already in the payroll period containing `data` (other
	sheets) and the estimated value of one falta, priced like the payslip does
	(SIGOS Settings.metodo_calculo_faltas). Feeds the deck tiles."""
	frappe.has_permission("Ausencia Administrativa", "read", throw=True)
	from sigos.administrativos import ssa_em_vigor
	from sigos.payroll_ext.previsao_salario import periodo_actual

	if isinstance(funcionarios, str):
		funcionarios = json.loads(funcionarios or "[]")
	if not funcionarios:
		return {"periodo": None, "por_funcionario": {}}
	ini, fim = periodo_actual(data)

	s = frappe.get_cached_doc("SIGOS Settings")
	fixo = (s.metodo_calculo_faltas or "Proporcional ao Salário") == "Valor Fixo por Falta"
	divisor = 30 if (s.base_dias_de_trabalho or "30 Dias (Mês Comercial)") == "30 Dias (Mês Comercial)" \
		else date_diff(fim, ini) + 1

	anteriores = {}
	for r in frappe.db.sql(f"""
		SELECT l.funcionario, SUM(l.n_de_faltas) AS n,
		       SUM(CASE WHEN l.justificada = 0 THEN l.n_de_faltas ELSE 0 END) AS nao_just
		FROM `tab{LINHA}` l JOIN `tabAusencia Administrativa` p ON p.name = l.parent
		WHERE p.docstatus = 1 AND p.name != %(me)s AND l.funcionario IN %(f)s
		  AND l.data_inicio BETWEEN %(ini)s AND %(fim)s
		GROUP BY l.funcionario
	""", {"f": tuple(funcionarios), "ini": ini, "fim": fim, "me": excluir or ""}, as_dict=True):
		anteriores[r.funcionario] = r

	out = {}
	for f in funcionarios:
		if fixo:
			valor = flt(s.valor_fixo_por_falta)
		else:
			ssa = ssa_em_vigor(f)
			valor = (flt(ssa.base) / divisor) if (ssa and divisor) else 0
		a = anteriores.get(f)
		out[f] = {
			"valor_por_falta": round(valor, 2),
			"faltas_periodo": flt(a.n) if a else 0,
			"nao_justificadas_periodo": flt(a.nao_just) if a else 0,
		}
	return {"periodo": {"inicio": ini, "fim": fim}, "por_funcionario": out}
