"""
"Vigilantes" button on Project (contract) and Customer: how many guards and who they are,
per contract and posto (public/js/vigilantes_contrato.js).

Counted: Activo guards, by their contract — the same number billing shows
(contrato.efectivo_dos_contratos). A Cobridor (someone from Reserva temporarily covering a
colleague) is listed, flagged, but not counted: the covered guard already is.
"""

import json

import frappe
from frappe import _
from frappe.utils import cint


def _contratos(doctype, name):
	"""Contracts behind the form; checks the user may read it."""
	if doctype not in ("Project", "Customer"):
		frappe.throw(_("Tipo de documento inválido."))
	frappe.has_permission(doctype, "read", name, throw=True)
	filtros = {"name": name} if doctype == "Project" else {
		"customer": name, "status": ["not in", ("Completed", "Cancelled")]}
	return frappe.get_all("Project", filters=filtros, fields=["name", "project_name"],
		order_by="project_name asc", limit_page_length=0)


def _postos(contratos):
	"""Active customer postos of the contracts (company-owned ones don't count as gaps)."""
	return frappe.get_all("Posto De Vigilancia",
		filters={"project": ["in", contratos], "estado": "Activo", "posto_interno": 0},
		fields=["name", "nome_do_posto", "project"], order_by="nome_do_posto asc", limit_page_length=0)


def _vigilantes(contratos):
	return frappe.db.sql("""
		SELECT v.name, v.nome_completo, v.mecanografico, v.contacto, v.categoria,
		       v.regime_do_vigilante AS regime, v.projecto AS contrato,
		       v.posto_de_vigilancia AS posto, p.nome_do_posto,
		       IF(IFNULL(v.cobertura_de_posto_activa, '') = '', 0, 1) AS a_cobrir
		FROM `tabVigilante` v
		LEFT JOIN `tabPosto De Vigilancia` p ON p.name = v.posto_de_vigilancia
		WHERE v.status = 'Activo' AND v.projecto IN %(c)s
		ORDER BY v.nome_completo
	""", {"c": tuple(contratos)}, as_dict=True)


@frappe.whitelist()
def resumo(doctype, name):
	"""The button's numbers: guards, and active postos with nobody."""
	contratos = [c.name for c in _contratos(doctype, name)]
	if not contratos:
		return {"total": 0, "vazios": 0}
	por_posto = frappe.db.sql("""
		SELECT posto_de_vigilancia, SUM(IFNULL(cobertura_de_posto_activa, '') = ''), COUNT(*)
		FROM `tabVigilante`
		WHERE status = 'Activo' AND projecto IN %(c)s
		GROUP BY posto_de_vigilancia
	""", {"c": tuple(contratos)})
	ocupados = {p for p, _n, _todos in por_posto}
	return {
		"total": sum(cint(n) for _p, n, _todos in por_posto),
		"vazios": sum(1 for p in _postos(contratos) if p.name not in ocupados),
	}


@frappe.whitelist()
def lista(doctype, name):
	"""{contratos: [{name, nome, total, postos: [{name, nome, total, vigilantes}]}]}"""
	contratos = _contratos(doctype, name)
	if not contratos:
		return {"contratos": []}
	nomes = [c.name for c in contratos]
	# Phone numbers only for who can open the Vigilante (e.g. not every Accounts user).
	ver_contacto = frappe.has_permission("Vigilante", "read")

	postos = {c: {} for c in nomes}
	for p in _postos(nomes):
		postos[p.project][p.name] = dict(name=p.name, nome=p.nome_do_posto or p.name, total=0, vigilantes=[])
	for v in _vigilantes(nomes):
		# setdefault: a guard on an internal/inactive posto of the contract still counts
		p = postos[v.contrato].setdefault(v.posto or "", dict(
			name=v.posto or "", nome=v.nome_do_posto or v.posto or _("Sem posto"), total=0, vigilantes=[]))
		p["total"] += 0 if v.a_cobrir else 1
		p["vigilantes"].append(dict(
			name=v.name, nome=v.nome_completo or v.name, numero=v.mecanografico or "",
			regime=v.regime or "", categoria=v.categoria or "",
			contacto=(v.contacto or "") if ver_contacto else "", a_cobrir=cint(v.a_cobrir)))

	return {"contratos": [dict(
		name=c.name, nome=c.project_name or c.name,
		total=sum(p["total"] for p in postos[c.name].values()),
		postos=sorted(postos[c.name].values(), key=lambda p: p["nome"].lower()),
	) for c in contratos]}


@frappe.whitelist()
def exportar(doctype, name, vigilantes=None):
	"""Excel of the list; `vigilantes` = JSON names left on screen by the filters."""
	from frappe.utils.xlsxutils import make_xlsx

	visiveis = set(json.loads(vigilantes)) if vigilantes else None
	linhas = [[_("Contrato"), _("Posto"), _("Nº Mecanográfico"), _("Nome"), _("Regime"),
		_("Categoria"), _("Contacto"), _("Observação")]]
	for c in lista(doctype, name)["contratos"]:
		for p in c["postos"]:
			for v in p["vigilantes"]:
				if visiveis is None or v["name"] in visiveis:
					linhas.append([c["nome"], p["nome"], v["numero"], v["nome"], v["regime"],
						v["categoria"], v["contacto"], _("A cobrir") if v["a_cobrir"] else ""])
	frappe.response["filename"] = f"Vigilantes - {name}.xlsx".replace("/", "-")
	frappe.response["filecontent"] = make_xlsx(linhas, "Vigilantes").getvalue()
	frappe.response["type"] = "binary"
