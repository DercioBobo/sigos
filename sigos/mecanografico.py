"""
Número mecanográfico — one number per person, across vigilantes (Vigilante.mecanografico,
synced to the Employee) and administrativos (Employee.custom_mecanografico only).

SIGOS Settings.mecanografico_automatico:
  - on:  a new hire without a number gets the highest existing one + 1. Vigilantes get it
         on admission (when the Employee is created), administrativos when the Employee is
         created. A number that comes filled in (e.g. Data Import) is kept.
  - off: typed by hand, any text.
Either way a number already in use is refused.
"""

import frappe
from frappe import _
from frappe.utils import cint

SERIE = "SIGOS-MECANOGRAFICO"  # tabSeries row: last number handed out + the lock


@frappe.whitelist()
def automatico():
	"""For the forms: any Desk user, SIGOS Settings itself isn't readable by all of RH."""
	return cint(frappe.db.get_single_value("SIGOS Settings", "mecanografico_automatico"))


def _ultimo():
	"""(highest number in use, its text). Text numbers are ignored, and so is anything
	over 9 digits — a phone or document number typed there by mistake."""
	linha = frappe.db.sql(
		"""
		SELECT n FROM (
			SELECT custom_mecanografico AS n FROM `tabEmployee`
			UNION ALL
			SELECT mecanografico AS n FROM `tabVigilante`
		) t
		WHERE n REGEXP '^[0-9]{1,9}$'
		ORDER BY CAST(n AS UNSIGNED) DESC, CHAR_LENGTH(n) DESC
		LIMIT 1
		"""
	)
	texto = linha[0][0] if linha else "0"
	return int(texto), texto


def _formatar(numero, modelo):
	"""Keep the zeros when the site writes them (0045 -> 0046)."""
	return str(numero).zfill(len(modelo)) if modelo.startswith("0") and modelo != "0" else str(numero)


def prever_proximo():
	numero, modelo = _ultimo()
	return _formatar(numero + 1, modelo)


def gerar_proximo():
	"""Hand out the next number. The series row stays locked until this transaction ends,
	so two people being admitted at the same time can't get the same one."""
	frappe.db.sql("INSERT IGNORE INTO `tabSeries` (`name`, `current`) VALUES (%s, 0)", (SERIE,))
	dado = cint(frappe.db.sql(
		"SELECT `current` FROM `tabSeries` WHERE `name` = %s FOR UPDATE", (SERIE,))[0][0])
	numero, modelo = _ultimo()
	proximo = max(numero, dado) + 1
	frappe.db.sql("UPDATE `tabSeries` SET `current` = %s WHERE `name` = %s", (proximo, SERIE))
	return _formatar(proximo, modelo)


def recomecar():
	"""Forget the last number handed out: continue from the highest one in use."""
	frappe.db.sql("DELETE FROM `tabSeries` WHERE `name` = %s", (SERIE,))


def validar_unico_em_employee(numero, employee=None, vigilante=None):
	"""Refuse a number another Employee has. `employee` / `vigilante` = the same person."""
	for e in frappe.get_all(
		"Employee", filters={"custom_mecanografico": numero},
		fields=["name", "employee_name", "custom_vigilante"],
	):
		if e.name == employee or (vigilante and e.custom_vigilante == vigilante):
			continue
		_recusar(numero, e.employee_name, e.name)


def _recusar(numero, nome, documento):
	frappe.throw(
		_("O número mecanográfico <b>{0}</b> já pertence a <b>{1}</b> ({2}).").format(
			numero, nome or documento, documento),
		title=_("Número Mecanográfico Duplicado"),
	)


def employee_validate(doc, method=None):
	"""Employee validate (hooks.py)."""
	if not doc.meta.has_field("custom_mecanografico"):
		return
	doc.custom_mecanografico = (doc.custom_mecanografico or "").strip() or None

	if doc.is_new() and not doc.custom_mecanografico and automatico():
		do_vigilante = doc.get("custom_vigilante") and frappe.db.get_value(
			"Vigilante", doc.custom_vigilante, "mecanografico")
		doc.custom_mecanografico = do_vigilante or gerar_proximo()

	# Only when it changes: duplicates from before this check must not block other edits
	# (nor the Vigilante -> Employee sync).
	if not doc.custom_mecanografico or not doc.has_value_changed("custom_mecanografico"):
		return
	validar_unico_em_employee(doc.custom_mecanografico, doc.name, doc.get("custom_vigilante"))
	for v in frappe.get_all(
		"Vigilante", filters={"mecanografico": doc.custom_mecanografico},
		fields=["name", "nome_completo", "funcionario"],
	):
		if v.name != doc.get("custom_vigilante") and v.funcionario != doc.name:
			_recusar(doc.custom_mecanografico, v.nome_completo, v.name)
