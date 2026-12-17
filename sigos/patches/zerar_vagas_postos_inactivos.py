import frappe


def execute():
	"""Postos already encerrados/Inactivo before this fix still had Nº de vigilantes > 0
	(status Desfalcado) and open Vagas De Posto showing as Desfalque in Vigilantes de
	Hoje. Zero them, cancel the vagas and recompute the ocupação."""
	from sigos.security_ops.doctype.posto_de_vigilancia.posto_de_vigilancia import cancelar_vagas_abertas
	from sigos.utils import atualizar_ocupacao_posto

	for posto in frappe.get_all("Posto De Vigilancia", filters={"estado": "Inactivo"}, pluck="name"):
		frappe.db.set_value("Posto De Vigilancia", posto, "numero_de_vagas", 0, update_modified=False)
		cancelar_vagas_abertas(posto)
		atualizar_ocupacao_posto(posto)
