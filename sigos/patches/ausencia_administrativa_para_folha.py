"""Ausencia Administrativa went from one-employee-per-doc to a sheet (Data + child table
Ausencia Administrativa Linha), like Ausencias. Move any doc created with the old layout
(its columns are still in the table — Frappe never drops columns) into a single row,
keeping docstatus, justificada, motivo and the processado_em_folha stamp."""

import frappe
from frappe.utils import cint, date_diff, flt


def execute():
	if not frappe.db.table_exists("Ausencia Administrativa") \
			or not frappe.db.has_column("Ausencia Administrativa", "funcionario"):
		return

	antigos = frappe.db.sql("""
		SELECT p.name, p.docstatus, p.funcionario, p.nome_do_funcionario, p.departamento,
		       p.data_inicio, p.data_fim, p.n_de_faltas, p.justificada, p.motivo,
		       p.processado_em_folha
		FROM `tabAusencia Administrativa` p
		WHERE IFNULL(p.funcionario, '') != ''
		  AND NOT EXISTS (SELECT 1 FROM `tabAusencia Administrativa Linha` l WHERE l.parent = p.name)
	""", as_dict=True)

	for a in antigos:
		dias = cint(flt(a.n_de_faltas)) or (
			date_diff(a.data_fim, a.data_inicio) + 1 if a.data_inicio and a.data_fim else 1)
		dias = max(dias, 1)
		linha = frappe.new_doc("Ausencia Administrativa Linha")
		linha.update({
			"parent": a.name,
			"parenttype": "Ausencia Administrativa",
			"parentfield": "faltas",
			"idx": 1,
			"docstatus": a.docstatus,
			"funcionario": a.funcionario,
			"nome_do_funcionario": a.nome_do_funcionario,
			"departamento": a.departamento,
			"dias": dias,
			"data_inicio": a.data_inicio,
			"data_fim": a.data_fim or a.data_inicio,
			"n_de_faltas": dias,
			"justificada": cint(a.justificada),
			"motivo": a.motivo,
			"processado_em_folha": a.processado_em_folha,
		})
		linha.db_insert()
		frappe.db.set_value("Ausencia Administrativa", a.name, {
			"data": a.data_inicio, "n_funcionarios": 1, "total_faltas": dias,
		}, update_modified=False)
