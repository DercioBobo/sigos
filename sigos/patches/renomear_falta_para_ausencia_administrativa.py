"""Rename "Falta Administrativa" -> "Ausencia Administrativa" (and its child table
"Falta Administrativa Linha" -> "Ausencia Administrativa Linha"), for naming
consistency with Ausencias. Runs pre_model_sync so the tables, their data, the
child rows' parenttype and every Link/Dynamic Link are carried over BEFORE the new
JSON is synced — otherwise the sync would create empty new doctypes and orphan the
old ones (with their faltas)."""

import frappe

RENOMEAR = (
	("Falta Administrativa Linha", "Ausencia Administrativa Linha"),
	("Falta Administrativa", "Ausencia Administrativa"),
)


def execute():
	for antigo, novo in RENOMEAR:
		if frappe.db.exists("DocType", antigo) and not frappe.db.exists("DocType", novo):
			frappe.rename_doc("DocType", antigo, novo, force=True)
	frappe.db.commit()
