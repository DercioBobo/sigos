import frappe
from frappe import _
from frappe.model.document import Document


ADMINISTRATIVO = "Administrativo"


class Demissao(Document):
	"""Leaving the company. tipo Vigilante (default: every automatic Demissão, from the
	Processo Disciplinar, Denúncia or Rotatividade) or Administrativo — an Employee with
	no Vigilante, dismissed directly here by RH."""

	def validate(self):
		self.tipo = self.tipo or "Vigilante"
		if self.tipo == ADMINISTRATIVO:
			self._validar_administrativo()
			return
		self.funcionario = None
		if not self.vigilante:
			frappe.throw(_("Indique o <b>Vigilante</b>."))
		self.nome = frappe.db.get_value("Vigilante", self.vigilante, "nome_completo")

	def _validar_administrativo(self):
		if not self.funcionario:
			frappe.throw(_("Indique o <b>Funcionário</b>."))
		emp = frappe.db.get_value("Employee", self.funcionario,
			["employee_name", "status", "custom_vigilante", "custom_mecanografico"], as_dict=True)
		if emp.custom_vigilante:
			frappe.throw(_("<b>{0}</b> é vigilante ({1}), não administrativo.").format(
				emp.employee_name, emp.custom_vigilante))
		if emp.status == "Left":
			frappe.throw(_("<b>{0}</b> já está demitido.").format(emp.employee_name))
		self.vigilante = self.delegacao = self.regime = self.uniforme = None
		self.nome = emp.employee_name
		self.mecanografico = emp.custom_mecanografico

	def _demitir_administrativo(self):
		emp = frappe.get_doc("Employee", self.funcionario)
		emp.status = "Left"
		emp.relieving_date = self.data_de_demissao
		emp.save(ignore_permissions=True)
		emp.add_comment("Info", _("Demissão registada — data <b>{0}</b> · motivo: {1} · {2}").format(
			frappe.utils.formatdate(self.data_de_demissao), self.motivo,
			frappe.utils.get_link_to_form("Demissao", self.name)))

	def on_cancel(self):
		"""Administrativo: active again — unless the Employee was changed since."""
		if self.tipo != ADMINISTRATIVO:
			return
		emp = frappe.get_doc("Employee", self.funcionario)
		if emp.status != "Left" or frappe.utils.getdate(emp.relieving_date) != frappe.utils.getdate(self.data_de_demissao):
			return
		emp.status = "Active"
		emp.relieving_date = None
		emp.save(ignore_permissions=True)
		emp.add_comment("Info", _("Demissão {0} cancelada — funcionário activo de novo").format(self.name))

	def on_submit(self):
		if self.tipo == ADMINISTRATIVO:
			self._demitir_administrativo()
			return

		# Validate no duplicate submitted Demissao for same vigilante
		existing = frappe.get_all(
			"Demissao",
			filters={
				"vigilante": self.vigilante,
				"name": ["!=", self.name],
				"docstatus": 1
			},
			limit=1
		)
		if existing:
			frappe.throw(
				_("Já existe uma Demissão submetida para o vigilante {0}.").format(self.vigilante)
			)

		# Update Vigilante — never let this fail silently: a Demissão that ends up
		# "Submitted" while the guard is still Activo is a real operational risk
		# (still on the posto/escala, could still be paid). Log for the audit
		# trail, then re-raise so the submit itself fails/rolls back instead of
		# looking successful.
		try:
			vigilante_doc = frappe.get_doc("Vigilante", self.vigilante)
			vigilante_doc.delegacao = None
			vigilante_doc.projecto = None
			vigilante_doc.nome_do_projecto = None
			vigilante_doc.cliente = None
			vigilante_doc.posto_de_vigilancia = None
			vigilante_doc.categoria = None
			vigilante_doc.regime_do_vigilante = None
			vigilante_doc.tipo_de_vigilante = None
			vigilante_doc.status = "Demitido"
			vigilante_doc.save(ignore_permissions=True)
		except Exception as e:
			frappe.log_error(
				f"Demissao {self.name}: erro ao atualizar Vigilante {self.vigilante}: {e}",
				"SIGOS Demissao"
			)
			raise

		from sigos.timeline import registar
		texto = _("Demissão registada — data <b>{0}</b>").format(
			frappe.utils.formatdate(self.data_de_demissao) if self.data_de_demissao else "-")
		if self.get("motivo"):
			texto += _(" · motivo: {0}").format(self.motivo)
		registar(self.vigilante, texto, self)

		# Update linked Employee — relieving_date is ONLY ever set here (the
		# Vigilante-side auto-correct above only mirrors status), so a silent
		# failure would leave the Employee "Left" with no relieving date. Same
		# reasoning as above: log, then re-raise.
		try:
			funcionario = frappe.db.get_value("Vigilante", self.vigilante, "funcionario")
			if funcionario:
				emp = frappe.get_doc("Employee", funcionario)
				emp.status = "Left"
				emp.relieving_date = self.data_de_demissao
				emp.save(ignore_permissions=True)
		except Exception as e:
			frappe.log_error(
				f"Demissao {self.name}: erro ao atualizar Employee para vigilante {self.vigilante}: {e}",
				"SIGOS Demissao"
			)
			raise
