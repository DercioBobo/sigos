import frappe


def execute():
	"""Demissão also covers administrativos: the existing ones are all vigilantes, and the
	title is now the person's name."""
	frappe.db.sql("""UPDATE `tabDemissao` SET tipo = 'Vigilante' WHERE COALESCE(tipo, '') = ''""")
	frappe.db.sql("""UPDATE `tabDemissao` d JOIN `tabVigilante` v ON v.name = d.vigilante
		SET d.nome = v.nome_completo WHERE COALESCE(d.nome, '') = ''""")
