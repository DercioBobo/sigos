import frappe
from frappe import _
from frappe.model.document import Document


class CategoriaVigilante(Document):

	def on_update(self):
		"""Faltas Marcadas pelo RH also means no escala: apply it to who is already there."""
		before = self.get_doc_before_save()
		if not before or int(before.faltas_pelo_rh or 0) == int(self.faltas_pelo_rh or 0):
			return
		if self.faltas_pelo_rh:
			from sigos.security_ops.doctype.escala_do_vigilante.escala_do_vigilante import (
				retirar_faltas_pelo_rh_das_escalas,
			)
			falhas = retirar_faltas_pelo_rh_das_escalas(self.name)
			if falhas:
				frappe.msgprint(_("Não foi possível actualizar estas escalas — abra e grave cada uma: {0}").format(
					", ".join(falhas)), indicator="orange")
		elif frappe.db.exists("Vigilante", {"categoria": self.name, "status": "Activo"}):
			frappe.msgprint(_("Os vigilantes desta categoria voltam a precisar de escala. Use <b>Sincronizar</b> "
				"na escala de cada posto para os adicionar."), indicator="orange")

	def on_trash(self):
		if self.bloqueada:
			frappe.throw(
				_("A categoria <b>{0}</b> é de sistema e não pode ser eliminada.").format(
					self.nome
				),
				title=_("Categoria Protegida"),
			)

		# Also block deletion if any Vigilante uses this category
		em_uso = frappe.db.count("Vigilante", {"categoria": self.name})
		if em_uso:
			frappe.throw(
				_(
					"Não é possível eliminar a categoria <b>{0}</b> — "
					"está atribuída a {1} vigilante(s)."
				).format(self.nome, em_uso),
				title=_("Categoria em Uso"),
			)
