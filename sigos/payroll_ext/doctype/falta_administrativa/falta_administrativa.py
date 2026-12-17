import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import date_diff, flt, getdate


@frappe.whitelist()
def get_contexto(funcionario, data=None, excluir=None):
	"""Deck context: who the employee is, their faltas in the payroll period that
	contains `data` (dia_corte_folha aware) and the estimated value of one falta,
	priced like the payslip does (SIGOS Settings.metodo_calculo_faltas)."""
	frappe.has_permission("Falta Administrativa", "read", throw=True)
	from sigos.administrativos import ssa_em_vigor
	from sigos.payroll_ext.previsao_salario import periodo_actual

	emp = frappe.db.get_value(
		"Employee", funcionario,
		["employee_name", "department", "designation", "custom_vigilante", "status"], as_dict=True,
	)
	if not emp:
		return None
	ini, fim = periodo_actual(data)
	faltas = frappe.get_all(
		"Falta Administrativa",
		filters={
			"funcionario": funcionario, "docstatus": 1,
			"data_inicio": ["between", [ini, fim]], "name": ["!=", excluir or ""],
		},
		fields=["n_de_faltas", "justificada"],
	)

	s = frappe.get_cached_doc("SIGOS Settings")
	if (s.metodo_calculo_faltas or "Proporcional ao Salário") == "Valor Fixo por Falta":
		valor_falta = flt(s.valor_fixo_por_falta)
	else:
		ssa = ssa_em_vigor(funcionario)
		base = flt(ssa.base) if ssa else 0
		divisor = 30 if (s.base_dias_de_trabalho or "30 Dias (Mês Comercial)") == "30 Dias (Mês Comercial)" \
			else date_diff(fim, ini) + 1
		valor_falta = base / divisor if divisor else 0

	return {
		"employee_name": emp.employee_name,
		"department": emp.department,
		"designation": emp.designation,
		"vigilante": emp.custom_vigilante,
		"periodo": {"inicio": ini, "fim": fim},
		"faltas_periodo": sum(flt(f.n_de_faltas) for f in faltas),
		"nao_justificadas_periodo": sum(flt(f.n_de_faltas) for f in faltas if not f.justificada),
		"valor_por_falta": round(valor_falta, 2),
	}


class FaltaAdministrativa(Document):
	"""A falta of an administrativo (Employee with no Vigilante). One kind of falta
	only: each calendar day = 1 falta (no turno weighting, unlike Ausencias). Read by
	the Salary Slip hooks (salary_slip_hooks._faltas_admin_pendentes) into the same
	Faltas deduction the vigilantes use; justified ones count but are not deducted."""

	def validate(self):
		self._validar_administrativo()
		if not self.data_fim:
			self.data_fim = self.data_inicio
		if getdate(self.data_fim) < getdate(self.data_inicio):
			frappe.throw(_("A data final não pode ser anterior à data de início."))
		self.n_de_faltas = date_diff(self.data_fim, self.data_inicio) + 1
		self._validar_sobreposicao()

	def _validar_administrativo(self):
		vig = frappe.db.get_value("Employee", self.funcionario, "custom_vigilante")
		if vig:
			frappe.throw(
				_("<b>{0}</b> é vigilante (<b>{1}</b>) — as faltas dos vigilantes registam-se em "
				  "<b>Ausências</b>.").format(self.funcionario, vig),
				title=_("Não é Administrativo"),
			)

	def _validar_sobreposicao(self):
		conflito = frappe.db.get_value(
			"Falta Administrativa",
			{
				"funcionario": self.funcionario,
				"docstatus": ["<", 2],
				"name": ["!=", self.name or ""],
				"data_inicio": ["<=", self.data_fim],
				"data_fim": [">=", self.data_inicio],
			},
			"name",
		)
		if conflito:
			frappe.throw(
				_("Já existe a falta <b>{0}</b> para este funcionário num período que se sobrepõe.").format(conflito),
				title=_("Falta Duplicada"),
			)

	def before_update_after_submit(self):
		before = self.get_doc_before_save()
		if before and before.justificada != self.justificada and self._folha_submetida():
			frappe.throw(
				_("Esta falta já foi processada na folha <b>{0}</b>. Cancele a folha antes de "
				  "alterar a justificação.").format(self.processado_em_folha)
			)

	def before_cancel(self):
		if self._folha_submetida():
			frappe.throw(
				_("Esta falta já foi processada na folha <b>{0}</b>. Cancele a folha primeiro.").format(
					self.processado_em_folha
				)
			)

	def on_submit(self):
		self._comentar(_("Falta registada: <b>{0}</b> dia(s) ({1}{2}){3}.").format(
			frappe.format_value(self.n_de_faltas, {"fieldtype": "Float"}),
			frappe.format_value(self.data_inicio, {"fieldtype": "Date"}),
			"" if self.data_fim == self.data_inicio
			else " – " + frappe.format_value(self.data_fim, {"fieldtype": "Date"}),
			" — justificada" if self.justificada else "",
		))

	def on_cancel(self):
		self._comentar(_("Falta {0} cancelada.").format(self.name))

	def _folha_submetida(self):
		return bool(
			self.processado_em_folha
			and frappe.db.get_value("Salary Slip", self.processado_em_folha, "docstatus") == 1
		)

	def _comentar(self, texto):
		try:
			frappe.get_doc("Employee", self.funcionario).add_comment(
				"Info", f'{texto} <a href="/app/falta-administrativa/{self.name}">{self.name}</a>'
			)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "SIGOS Falta Administrativa")
