import frappe


def execute():
	"""Categorias whose faltas are registered by RH (Ausencias, Tipo de Registo
	"Falta Administrativa"): create ADC and Secretária, or flag them if they exist."""
	frappe.reload_doc("sigos_setup", "doctype", "categoria_vigilante")
	for nome in ("ADC", "Secretária"):
		if frappe.db.exists("Categoria Vigilante", nome):
			frappe.db.set_value("Categoria Vigilante", nome, "faltas_pelo_rh", 1)
		else:
			frappe.get_doc({
				"doctype": "Categoria Vigilante", "nome": nome, "faltas_pelo_rh": 1,
			}).insert(ignore_permissions=True)
