import frappe
from frappe import _
from frappe.model.document import Document


class SIGOSSettings(Document):

	def validate(self):
		self._validar_dia_corte_folha()
		self._iniciar_mecanografico()

	def _validar_dia_corte_folha(self):
		# Capped below 29 so every month (incl. February) always has that day —
		# no realistic cutoff-day policy needs day 29-31 anyway.
		dia = self.get("dia_corte_folha")
		if dia and not (1 <= dia <= 28):
			frappe.throw(
				_("Dia de Corte deve estar entre 1 e 28."),
				title=_("Dia de Corte Inválido"),
			)


	def _iniciar_mecanografico(self):
		"""Turned on: start from the highest number in use, and show which one is next —
		a mistyped huge number would otherwise only be noticed on the next admission."""
		if not self.get("mecanografico_automatico") or not self.has_value_changed("mecanografico_automatico"):
			return
		from sigos.mecanografico import prever_proximo, recomecar

		recomecar()
		frappe.msgprint(
			_("O próximo número mecanográfico será <b>{0}</b>. Se não é o esperado, há um número "
			  "errado num Funcionário ou Vigilante: corrija-o, desligue e volte a ligar esta opção.").format(
				prever_proximo()),
			title=_("Número Mecanográfico Automático"), indicator="blue",
		)


def get_settings() -> "SIGOSSettings":
	return frappe.get_single("SIGOS Settings")
