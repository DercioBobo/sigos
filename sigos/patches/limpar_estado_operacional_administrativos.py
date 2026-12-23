import frappe


def execute():
	"""Employee.custom_estado_operacional mirrors Vigilante.status (sync.py), but an
	administrativo (no custom_vigilante) has no Vigilante to mirror: the Select —
	whose options have no blank entry — defaulted to its first option, so every
	administrativo showed "Pre-Adimissão RH" with no way to move on. Clear it on
	those rows and hide the field when there's no Vigilante (custom_fields.json only
	creates missing Custom Fields, never updates existing ones)."""
	campo = {"dt": "Employee", "fieldname": "custom_estado_operacional"}
	if not frappe.db.exists("Custom Field", campo):
		return

	frappe.db.set_value("Custom Field", campo, "depends_on", "eval:doc.custom_vigilante")
	frappe.db.sql(
		"""
		UPDATE `tabEmployee`
		SET custom_estado_operacional = NULL
		WHERE (custom_vigilante IS NULL OR custom_vigilante = '')
		  AND custom_estado_operacional IS NOT NULL
		"""
	)
	frappe.clear_cache(doctype="Employee")
