import frappe
from frappe import _
from frappe.utils import nowdate, now_datetime

# ─── SMV (app do posto) integration ─────────────────────────────────────────
# One shared server-to-server credential for the SMV backend — NOT one per
# posto. SMV's own backend already knows which posto a given device/request
# belongs to (device<->posto assignment lives entirely on their side); every
# endpoint below takes an explicit `posto` parameter and trusts it, because
# the caller is SMV's backend (a controlled service), not an individual phone.
# See docs/mobile-api-spec.md for the full contract handed to the SMV dev.
#
# Posto isolation between SMV requests is therefore NOT enforced independently
# here beyond "does this posto exist and is it Activo" — it's SMV's backend's
# job to always pass the right posto. What IS still enforced server-side:
# the guard being marked absent must actually be escalado at that posto today
# (get_escalados_hoje / marcar_ausencia both re-check this), and the Ausencias
# permission grid keeps this role at write-not-submit no matter what's sent.

PAPEL_SMV = "SMV Integration"
SMV_USER = "smv@integration.sigos.local"


def _periodo_actual():
	"""Noon cutoff — same rule as Ausencias' own _periodo_automatico() in ausencias.js."""
	return "Manhã" if now_datetime().hour < 12 else "Noite"


def _get_posto_activo(posto):
	if not posto:
		frappe.throw(_("Parâmetro 'posto' em falta."))
	info = frappe.db.get_value(
		"Posto De Vigilancia", posto,
		["name", "nome_do_posto", "delegacao", "estado"], as_dict=True,
	)
	if not info:
		frappe.throw(_("Posto <b>{0}</b> não existe.").format(posto), frappe.DoesNotExistError)
	if info.estado != "Activo":
		frappe.throw(_("Posto <b>{0}</b> não está activo.").format(posto), frappe.PermissionError)
	return info


def _vigilante_escalado_no_posto(vigilante, posto, data):
	return frappe.db.sql(
		"""
		SELECT 1
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		WHERE te.vigilante = %(vigilante)s AND te.posto = %(posto)s AND te.data = %(data)s
		  AND e.estado = 'Activo'
		LIMIT 1
		""",
		{"vigilante": vigilante, "posto": posto, "data": data},
	)


@frappe.whitelist()
def get_postos():
	"""Full posto list, for SMV's backend to sync its own posto table against.
	`posto` (the PT-... code) is the permanent id to store and to send on every
	other call — nome_do_posto is an editable label, not safe as a foreign key."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	return frappe.get_all(
		"Posto De Vigilancia",
		fields=["name as posto", "nome_do_posto", "delegacao", "estado"],
		order_by="name",
	)


@frappe.whitelist()
def get_posto_info(posto):
	"""Sanity-check a posto id (existence + Activo) before relying on it."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	info = _get_posto_activo(posto)
	return {
		"posto": info.name,
		"nome_do_posto": info.nome_do_posto,
		"delegacao": info.delegacao,
		"estado": info.estado,
	}


@frappe.whitelist()
def get_opcoes():
	"""Current option lists — SIGOS Settings can change these without an SMV release."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	return {
		"tipo_de_ausencia": ["Falta", "Atraso", "Saída Antecipada", "Suspensão", "Licença", "Outro"],
		"subtipo_falta": ["Normal", "Vermelha"],
		"subtipo_falta_activo": bool(
			frappe.db.get_single_value("SIGOS Settings", "faltas_normal_vermelha_activo")
		),
		"proxima_accao": [
			"Sem Ação", "Substituto", "Dobra de Turno",
			"Meia Dobra", "Adiantamento de Turno", "Horas Extras",
		],
	}


@frappe.whitelist()
def get_escalados_hoje(posto, data=None):
	"""Roster for ONE posto — the guards actually scheduled there for the current
	período (noon cutoff). This is the only source the SMV app should offer for
	'who can I mark absent' — marcar_ausencia re-checks it server-side too."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	_get_posto_activo(posto)
	data = data or nowdate()
	periodo = _periodo_actual()

	rows = frappe.db.sql(
		"""
		SELECT
			te.vigilante, v.nome_completo, v.categoria,
			te.turno, COALESCE(NULLIF(te.periodo, ''), t.periodo) AS periodo
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		JOIN `tabVigilante` v ON v.name = te.vigilante
		JOIN `tabTurno` t ON t.name = te.turno
		WHERE e.estado = 'Activo' AND te.posto = %(posto)s AND te.data = %(data)s
		  AND (t.e_folga IS NULL OR t.e_folga = 0)
		  AND COALESCE(NULLIF(te.periodo, ''), t.periodo) = %(periodo)s
		ORDER BY v.nome_completo
		""",
		{"posto": posto, "data": data, "periodo": periodo},
		as_dict=True,
	)

	from sigos.api import _marcar_ja_registados
	_marcar_ja_registados(rows, data, periodo)

	return {"periodo_actual": periodo, "escalados": rows}


# ─── Candidate pools for each proxima_accao's companion field ──────────────────
# Mirrors the same pools the Desk pickers use (sigos.api.get_substitutos_disponiveis
# / get_escalados_no_posto_dia / get_vigilantes_de_folga_na_delegacao_dia, and
# ausencias.js's inline Adiantamento filter) but scoped to a single posto instead
# of a grupo_delegados/unsaved-doc context SMV has no concept of, and returned as
# plain dicts (as_dict) rather than the Desk's Link-search tuple format. Only
# SUBMITTED absences are excluded, same as those Desk queries — a same-período
# double-booking across two still-draft SMV calls is a pre-existing gap there too,
# not something introduced here.

@frappe.whitelist()
def get_candidatos(posto, proxima_accao, vigilante=None, data=None, periodo=None):
	"""
	Candidate vigilantes for whichever companion field `proxima_accao` needs on
	marcar_ausencia — call this before showing that picker, with the same
	posto/vigilante/data/periodo you're about to send there. `vigilante` (the
	guard being marked absent) is excluded from every pool so nobody can cover
	their own absence. "Sem Ação" needs no companion field and always returns [].
	"""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	info = _get_posto_activo(posto)
	data = data or nowdate()
	periodo = periodo or _periodo_actual()

	if proxima_accao == "Sem Ação":
		return []
	if proxima_accao == "Substituto":
		return _candidatos_substituto(info.delegacao, vigilante, data, periodo)
	if proxima_accao in ("Dobra de Turno", "Meia Dobra"):
		return _candidatos_dobra(posto, vigilante, data)
	if proxima_accao == "Horas Extras":
		return _candidatos_horas_extras(info.delegacao, vigilante, data)
	if proxima_accao == "Adiantamento de Turno":
		return _candidatos_adiantamento(posto, vigilante)
	frappe.throw(_("Próxima Acção desconhecida: {0}").format(proxima_accao))


def _candidatos_substituto(delegacao, vigilante_ausente, data, periodo):
	"""Reserva pool for 'Substituto' — benched guards in this posto's own
	delegação, minus anyone already absent or already booked as substituto
	elsewhere this data+periodo (submitted docs only — see module note above)."""
	excl = tuple(v for v in [vigilante_ausente] if v) or ("",)
	return frappe.db.sql(
		"""
		SELECT v.name AS vigilante, v.nome_completo, v.categoria
		FROM `tabVigilante` v
		WHERE v.status = 'Reserva' AND v.delegacao = %(delegacao)s
		  AND (v.cobertura_de_posto_activa IS NULL OR v.cobertura_de_posto_activa = '')
		  AND v.name NOT IN %(excl)s
		  AND NOT EXISTS (
			SELECT 1 FROM `tabTabela Ausencia` ta
			JOIN `tabAusencias` a ON a.name = ta.parent
			WHERE a.docstatus = 1 AND a.data = %(data)s
			  AND (ta.vigilante = v.name
			       OR (ta.vigilante_substituto = v.name AND a.periodo = %(periodo)s))
		  )
		ORDER BY v.nome_completo
		""",
		{"delegacao": delegacao, "excl": excl, "data": data, "periodo": periodo},
		as_dict=True,
	)


def _candidatos_dobra(posto, vigilante_ausente, data):
	"""Guards already ESCALADOS at this same posto today — pool for 'Dobra de
	Turno'/'Meia Dobra' (Meia Dobra reuses the same real-world pool, just priced
	for half a shift in payroll)."""
	excl = tuple(v for v in [vigilante_ausente] if v) or ("",)
	return frappe.db.sql(
		"""
		SELECT DISTINCT te.vigilante, v.nome_completo, te.turno
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabVigilante` v ON v.name = te.vigilante
		WHERE te.posto = %(posto)s AND te.data = %(data)s
		  AND te.vigilante NOT IN %(excl)s
		  AND NOT EXISTS (
			SELECT 1 FROM `tabTabela Ausencia` tax
			JOIN `tabAusencias` ax ON ax.name = tax.parent
			WHERE ax.docstatus = 1 AND ax.data = %(data)s AND tax.vigilante = te.vigilante
		  )
		ORDER BY v.nome_completo
		""",
		{"posto": posto, "data": data, "excl": excl},
		as_dict=True,
	)


def _candidatos_horas_extras(delegacao, vigilante_ausente, data):
	"""Guards on FOLGA (day off) today, scoped to this posto's delegação (not the
	posto itself — a folga guard from any posto in the delegação can be called
	in) — pool for 'Horas Extras'."""
	excl = tuple(v for v in [vigilante_ausente] if v) or ("",)
	return frappe.db.sql(
		"""
		SELECT DISTINCT te.vigilante, v.nome_completo, te.turno
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabVigilante` v ON v.name = te.vigilante
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent AND e.estado = 'Activo'
		JOIN `tabTurno` t ON t.name = te.turno
		WHERE v.delegacao = %(delegacao)s AND te.data = %(data)s AND t.e_folga = 1
		  AND te.vigilante NOT IN %(excl)s
		  AND NOT EXISTS (
			SELECT 1 FROM `tabTabela Ausencia` tax
			JOIN `tabAusencias` ax ON ax.name = tax.parent
			WHERE ax.docstatus = 1 AND ax.data = %(data)s AND tax.vigilante = te.vigilante
		  )
		ORDER BY v.nome_completo
		""",
		{"delegacao": delegacao, "data": data, "excl": excl},
		as_dict=True,
	)


def _candidatos_adiantamento(posto, vigilante_ausente):
	"""Activo guards at this SAME posto — pool for 'Adiantamento de Turno' (one
	of them brings their own shift forward to cover the gap)."""
	excl = [v for v in [vigilante_ausente] if v]
	return frappe.get_all(
		"Vigilante",
		filters={
			"posto_de_vigilancia": posto, "status": "Activo",
			"name": ["not in", excl or [""]],
		},
		fields=["name as vigilante", "nome_completo", "categoria"],
		order_by="nome_completo",
	)


@frappe.whitelist()
def marcar_ausencia(
	posto, vigilante, tipo_de_ausencia, data=None, periodo=None,
	subtipo_falta=None, tipo_justificacao=None, jutificativo=None,
	proxima_accao=None,
	vigilante_substituto=None, vigilante_a_dobrar=None, vigilante_a_meia_dobra=None,
	vigilante_a_adiantar=None, vigilante_a_horas_extras=None,
	motivo_atraso=None,
):
	"""Mark one guard absent from `posto`. Always saved as a draft — the SMV
	Integration role has no submit right on Ausencias, enforced by the
	permission grid regardless of what's sent here. CCO submits later.

	Idempotent by vigilante+data+periodo (reuses marcar_ausencia_rapida) — safe
	for SMV to retry on a flaky connection without its own dedup logic."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	_get_posto_activo(posto)
	data = data or nowdate()
	periodo = periodo or _periodo_actual()

	if not _vigilante_escalado_no_posto(vigilante, posto, data):
		frappe.throw(
			_("O vigilante <b>{0}</b> não está escalado no posto <b>{1}</b> em {2} — "
			  "esta ausência não pode ser registada a partir deste posto.")
			.format(vigilante, posto, data),
			frappe.PermissionError,
		)

	from sigos.api import marcar_ausencia_rapida
	return marcar_ausencia_rapida(
		vigilante=vigilante, data=data, periodo=periodo, tipo_de_ausencia=tipo_de_ausencia,
		subtipo_falta=subtipo_falta, tipo_justificacao=tipo_justificacao, jutificativo=jutificativo,
		proxima_accao=proxima_accao,
		vigilante_substituto=vigilante_substituto, vigilante_a_dobrar=vigilante_a_dobrar,
		vigilante_a_meia_dobra=vigilante_a_meia_dobra, vigilante_a_adiantar=vigilante_a_adiantar,
		vigilante_a_horas_extras=vigilante_a_horas_extras,
		motivo_atraso=motivo_atraso,
	)


@frappe.whitelist()
def remover_marca(posto, ausencia_doc, ausencia_row):
	"""Undo a mark made in error, before CCO has submitted the sheet. Checks the
	ROW belongs to `posto` — an Ausencias sheet is shared by a whole grupo de
	delegados, so this stops one posto's SMV credential use from touching a
	row that came from a different posto on the same sheet."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	_get_posto_activo(posto)

	row_posto = frappe.db.get_value("Tabela Ausencia", ausencia_row, "posto")
	if row_posto != posto:
		frappe.throw(
			_("Esta linha não pertence ao posto <b>{0}</b>.").format(posto),
			frappe.PermissionError,
		)

	from sigos.api import remover_marca_ausencia
	return remover_marca_ausencia(ausencia_doc, ausencia_row)


# ─── Participação (disciplinary report filed from the posto) ──────────────────
# Same model as the Ausências endpoints: SMV's backend passes `posto`, SIGOS
# re-checks the infractor actually belongs to that posto, and the record is
# always a DRAFT — the SMV Integration role has create/write but no submit on
# Participacao (if_owner: it only ever sees/edits the ones it created). CCO
# reviews and submits from SIGOS, which is what notifies the Jurista and runs
# the accumulation rule. Participacao.validate() runs in full (prazo de
# conhecimento, participante ≠ infractor, testemunhas, horas normalisation).

_GRAVIDADES = ("Baixa", "Média", "Alta")


def _lista(valor):
	"""Accept a JSON string (form-encoded call) or an already-parsed list."""
	if valor in (None, ""):
		return []
	if isinstance(valor, str):
		valor = frappe.parse_json(valor)
	if not isinstance(valor, list):
		frappe.throw(_("Esperava-se uma lista."))
	return valor


def _vigilante_pertence_ao_posto(vigilante, posto, data):
	"""Escalado there on `data`, or that's his assigned posto."""
	if _vigilante_escalado_no_posto(vigilante, posto, data):
		return True
	return frappe.db.get_value("Vigilante", vigilante, "posto_de_vigilancia") == posto


@frappe.whitelist()
def get_opcoes_participacao():
	"""Active infraction types + gravidade levels. `pede_descricao: true` means
	`outras_descricao` becomes mandatory when that type is sent; the type's
	`gravidade_sugerida` is what's used when `gravidade` is omitted."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	tipos = frappe.get_all(
		"Tipo De Infracao",
		filters={"ativo": 1},
		fields=["name as tipo_de_infracao", "gravidade_sugerida", "pede_descricao", "descricao", "ordem"],
		order_by="ordem asc, name asc",
	)
	# ordem 0 = "at the end" (Tipo De Infracao.ordem description)
	tipos.sort(key=lambda t: (t.ordem in (0, None), t.ordem or 0, t.tipo_de_infracao))
	for t in tipos:
		t.pede_descricao = bool(t.pede_descricao)
		t.pop("ordem", None)
	from sigos.disciplinar.prazos import prazo_participacao
	return {
		"tipos_de_infracao": tipos,
		"gravidade": list(_GRAVIDADES),
		"prazo_participacao_dias": prazo_participacao(),
	}


@frappe.whitelist()
def get_vigilantes_posto(posto, data=None):
	"""Guards that belong to this posto — escalados there on `data` (any período)
	plus those whose assigned posto it is. The pool for the infractor, the
	participante and the testemunhas on criar_participacao."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	_get_posto_activo(posto)
	data = data or nowdate()
	return frappe.db.sql(
		"""
		SELECT v.name AS vigilante, v.nome_completo, v.mecanografico, v.categoria
		FROM `tabVigilante` v
		WHERE v.status != 'Demitido'
		  AND (
			v.posto_de_vigilancia = %(posto)s
			OR EXISTS (
				SELECT 1 FROM `tabTabela De Escala De Vigilante` te
				JOIN `tabEscala Do Vigilante` e ON e.name = te.parent AND e.estado = 'Activo'
				WHERE te.vigilante = v.name AND te.posto = %(posto)s AND te.data = %(data)s
			)
		  )
		ORDER BY v.nome_completo
		""",
		{"posto": posto, "data": data},
		as_dict=True,
	)


@frappe.whitelist()
def criar_participacao(
	posto, vigilante, relato, infracoes,
	data=None, horas=None, data_conhecimento_infracao=None,
	gravidade=None, outras_descricao=None,
	participante=None, participante_nome=None, participante_numero=None, participante_categoria=None,
	testemunhas=None, referencia_externa=None,
):
	"""File one Participação against `vigilante` from `posto`, as a DRAFT.

	Mandatory: posto, vigilante, relato, infracoes (≥1), and the participante
	(`participante` OR `participante_nome`); `outras_descricao` too when any
	infracção has pede_descricao. Everything else is optional.

	Idempotent by `referencia_externa` (SMV's own id for the report): a retry
	with the same value returns the participação already created instead of a
	duplicate. Without it every call creates a new record."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	_get_posto_activo(posto)

	referencia_externa = (referencia_externa or "").strip() or None
	if referencia_externa:
		existente = frappe.db.get_value(
			"Participacao", {"referencia_externa": referencia_externa},
			["name", "docstatus"], as_dict=True,
		)
		if existente:
			return {"participacao": existente.name, "docstatus": existente.docstatus, "ja_existia": True}

	from frappe.utils import getdate
	data = data or nowdate()
	if getdate(data) > getdate(nowdate()):
		frappe.throw(_("A Data da Infracção não pode ser no futuro."))

	if not frappe.db.exists("Vigilante", vigilante):
		frappe.throw(_("Vigilante <b>{0}</b> não existe.").format(vigilante), frappe.DoesNotExistError)
	if not _vigilante_pertence_ao_posto(vigilante, posto, data):
		frappe.throw(
			_("O vigilante <b>{0}</b> não está escalado nem afecto ao posto <b>{1}</b> em {2} — "
			  "esta participação não pode ser registada a partir deste posto.").format(vigilante, posto, data),
			frappe.PermissionError,
		)

	if not (relato or "").strip():
		frappe.throw(_("Parâmetro 'relato' em falta."))

	tipos = list(dict.fromkeys(t for t in _lista(infracoes) if t))
	if not tipos:
		frappe.throw(_("Indique pelo menos uma infracção em 'infracoes'."))
	info_tipos = {
		t.name: t for t in frappe.get_all(
			"Tipo De Infracao", filters={"name": ["in", tipos]},
			fields=["name", "ativo", "gravidade_sugerida", "pede_descricao"],
		)
	}
	invalidos = [t for t in tipos if t not in info_tipos or not info_tipos[t].ativo]
	if invalidos:
		frappe.throw(_("Tipo(s) de infracção inválido(s) ou inactivo(s): {0}").format(", ".join(invalidos)))
	pedem = [t for t in tipos if info_tipos[t].pede_descricao]
	if pedem and not (outras_descricao or "").strip():
		frappe.throw(_("'outras_descricao' é obrigatória para: {0}").format(", ".join(pedem)))

	if gravidade and gravidade not in _GRAVIDADES:
		frappe.throw(_("Gravidade inválida: {0}").format(gravidade))
	if not gravidade:
		sugeridas = [info_tipos[t].gravidade_sugerida for t in tipos if info_tipos[t].gravidade_sugerida in _GRAVIDADES]
		gravidade = max(sugeridas, key=_GRAVIDADES.index) if sugeridas else "Média"

	if participante and not frappe.db.exists("Vigilante", participante):
		frappe.throw(_("Participante <b>{0}</b> não existe.").format(participante), frappe.DoesNotExistError)
	if not participante and not (participante_nome or "").strip():
		frappe.throw(_("Indique o participante: 'participante' (vigilante) ou 'participante_nome'."))

	linhas_testemunhas = []
	for t in _lista(testemunhas):
		if isinstance(t, str):
			t = {"vigilante": t}
		linhas_testemunhas.append({
			"vigilante": t.get("vigilante") or None,
			"nome": t.get("nome"), "numero": t.get("numero"), "categoria": t.get("categoria"),
		})

	doc = frappe.get_doc({
		"doctype": "Participacao",
		"naming_series": "PART-.YY.-.##",
		"data": data,
		"horas": horas,
		"data_conhecimento_infracao": data_conhecimento_infracao or data,
		"gravidade": gravidade,
		"vigilante": vigilante,
		"posto": posto,
		"relato": relato.strip(),
		"infracoes": [{"tipo_de_infracao": t} for t in tipos],
		"outras_descricao": (outras_descricao or "").strip() or None,
		"participante": participante or None,
		"participante_nome": (participante_nome or "").strip() or None,
		"participante_numero": participante_numero,
		"participante_categoria": participante_categoria,
		"tabela_testemunhas": linhas_testemunhas,
		"referencia_externa": referencia_externa,
	})
	doc.insert()
	return {"participacao": doc.name, "docstatus": doc.docstatus, "ja_existia": False}


@frappe.whitelist()
def get_participacoes(posto, desde=None, ate=None):
	"""Participações filed for this posto (by anyone), newest first, with their
	state so the app can show what CCO/the Jurista did with each one.
	`estado`: Rascunho | Submetida | Recusada | Cancelada."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	_get_posto_activo(posto)
	filtros = {"posto": posto}
	if desde and ate:
		filtros["data"] = ["between", [desde, ate]]
	elif desde:
		filtros["data"] = [">=", desde]
	elif ate:
		filtros["data"] = ["<=", ate]
	rows = frappe.get_all(
		"Participacao",
		filters=filtros,
		fields=[
			"name as participacao", "data", "horas", "vigilante", "nome_do_vigilante",
			"tipo_de_infracao", "gravidade", "docstatus", "recusada", "motivo_recusa",
			"referencia_externa", "processo_disciplinar",
		],
		order_by="data desc, creation desc",
		limit_page_length=500,
	)
	for r in rows:
		r.estado = (
			"Cancelada" if r.docstatus == 2
			else "Recusada" if r.recusada
			else "Submetida" if r.docstatus == 1
			else "Rascunho"
		)
		r.recusada = bool(r.recusada)
	return rows


@frappe.whitelist()
def remover_participacao(posto, participacao):
	"""Delete a participação filed in error — only while still a draft, only one
	this posto filed, and only one the SMV integration itself created."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	_get_posto_activo(posto)
	info = frappe.db.get_value("Participacao", participacao, ["posto", "docstatus", "owner"], as_dict=True)
	if not info:
		frappe.throw(_("Participação <b>{0}</b> não existe.").format(participacao), frappe.DoesNotExistError)
	if info.posto != posto:
		frappe.throw(_("Esta participação não pertence ao posto <b>{0}</b>.").format(posto), frappe.PermissionError)
	if info.docstatus != 0:
		frappe.throw(
			_("A participação <b>{0}</b> já foi submetida — só o CCO a pode alterar no SIGOS.").format(participacao),
			title=_("Participação Já Submetida"),
		)
	if info.owner != SMV_USER and frappe.session.user != "Administrator" and "System Manager" not in frappe.get_roles():
		frappe.throw(_("Esta participação não foi criada pela integração SMV."), frappe.PermissionError)
	frappe.delete_doc("Participacao", participacao)
	return {"removido": True}


# ─── Ocorrência (incident report from the posto) ──────────────────────────────
# Ocorrencia is NOT submittable: it's live (estado "Aberta") the moment it's
# inserted and shows on the Painel Operacional right away. The SMV role can only
# CREATE (plus read/delete its own) — no write, so the lifecycle (Investigar,
# Resolver, Fechar, Reabrir) stays with CCO in SIGOS. Delegação is always derived
# from the posto; involved guards may be from other postos of the same delegação
# (same scoping as the Desk form's picker, ocorrencia.js _filtros).

_FOTO_MAX_BYTES = 5 * 1024 * 1024
_FOTO_EXTENSOES = (".jpg", ".jpeg", ".png", ".webp", ".heic")


def _opcoes_select(doctype, fieldname):
	opcoes = frappe.get_meta(doctype).get_field(fieldname).options or ""
	return [o for o in opcoes.split("\n") if o]


def _normalizar_hora(hora):
	"""'14h30' / '14.30' / '9:5' / '14:30:00' → 'HH:MM:00'; None if blank."""
	import re
	if not (hora or "").strip():
		return None
	m = re.match(r"^\s*(\d{1,2})\s*[hH:.]\s*(\d{1,2})", hora)
	if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
		frappe.throw(_("Hora inválida: {0} (use HH:MM).").format(hora))
	return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}:00"


def _anexar_foto(doc, foto_base64, foto_nome):
	"""Decode a base64 image (a data: URL prefix is accepted) and attach it as
	the ocorrência's `foto` (private file)."""
	import base64
	import binascii
	nome = (foto_nome or "").strip() or f"{doc.name}.jpg"
	if not nome.lower().endswith(_FOTO_EXTENSOES):
		frappe.throw(_("Formato de foto não suportado: {0} (use {1}).").format(nome, ", ".join(_FOTO_EXTENSOES)))
	dados = foto_base64.split(",", 1)[1] if foto_base64.startswith("data:") else foto_base64
	try:
		conteudo = base64.b64decode(dados, validate=True)
	except (binascii.Error, ValueError):
		frappe.throw(_("'foto_base64' não é base64 válido."))
	if len(conteudo) > _FOTO_MAX_BYTES:
		frappe.throw(_("A foto excede {0} MB.").format(_FOTO_MAX_BYTES // (1024 * 1024)))
	ficheiro = frappe.get_doc({
		"doctype": "File",
		"file_name": nome,
		"attached_to_doctype": doc.doctype,
		"attached_to_name": doc.name,
		"attached_to_field": "foto",
		"is_private": 1,
		"content": conteudo,
	})
	ficheiro.insert(ignore_permissions=True)  # the ocorrência itself was already permission-checked
	doc.db_set("foto", ficheiro.file_url)
	return ficheiro.file_url


@frappe.whitelist()
def get_opcoes_ocorrencia():
	"""Option lists read live from the Ocorrencia doctype — never hardcode them."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	return {
		"tipo": _opcoes_select("Ocorrencia", "tipo"),
		"gravidade": _opcoes_select("Ocorrencia", "gravidade"),
		"estado": _opcoes_select("Ocorrencia", "estado"),
	}


@frappe.whitelist()
def criar_ocorrencia(
	posto, assunto, tipo, descricao,
	data=None, hora=None, gravidade=None, vigilantes=None, accao_tomada=None,
	foto_base64=None, foto_nome=None, referencia_externa=None,
):
	"""Register one incident at `posto`. Live immediately (estado "Aberta").

	Mandatory: posto, assunto, tipo, descricao. Everything else is optional.

	Idempotent by `referencia_externa` (SMV's own id for the incident): a retry
	with the same value returns the ocorrência already created."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	info_posto = _get_posto_activo(posto)

	referencia_externa = (referencia_externa or "").strip() or None
	if referencia_externa:
		existente = frappe.db.get_value(
			"Ocorrencia", {"referencia_externa": referencia_externa}, ["name", "estado", "foto"], as_dict=True,
		)
		if existente:
			foto = existente.foto
			if not foto and foto_base64:
				# first attempt saved the incident but the photo upload didn't make it
				foto = _anexar_foto(frappe.get_doc("Ocorrencia", existente.name), foto_base64, foto_nome)
			return {"ocorrencia": existente.name, "estado": existente.estado,
				"foto": foto, "ja_existia": True}

	from frappe.utils import getdate
	data = data or nowdate()
	if getdate(data) > getdate(nowdate()):
		frappe.throw(_("A Data da ocorrência não pode ser no futuro."))

	assunto = (assunto or "").strip()
	descricao = (descricao or "").strip()
	if not assunto:
		frappe.throw(_("Parâmetro 'assunto' em falta."))
	if not descricao:
		frappe.throw(_("Parâmetro 'descricao' em falta."))

	tipos = _opcoes_select("Ocorrencia", "tipo")
	if tipo not in tipos:
		frappe.throw(_("Tipo de ocorrência inválido: {0}. Opções: {1}").format(tipo, ", ".join(tipos)))
	gravidades = _opcoes_select("Ocorrencia", "gravidade")
	gravidade = gravidade or "Média"
	if gravidade not in gravidades:
		frappe.throw(_("Gravidade inválida: {0}. Opções: {1}").format(gravidade, ", ".join(gravidades)))

	linhas = []
	for v in dict.fromkeys(
		(v.get("vigilante") if isinstance(v, dict) else v) for v in _lista(vigilantes)
	):
		if not v:
			continue
		vi = frappe.db.get_value("Vigilante", v, ["status", "delegacao"], as_dict=True)
		if not vi:
			frappe.throw(_("Vigilante <b>{0}</b> não existe.").format(v), frappe.DoesNotExistError)
		if vi.status == "Demitido":
			frappe.throw(_("O vigilante <b>{0}</b> está demitido.").format(v))
		if vi.delegacao != info_posto.delegacao:
			frappe.throw(_("O vigilante <b>{0}</b> não pertence à delegação do posto <b>{1}</b>.").format(v, posto))
		linhas.append({"vigilante": v})

	if foto_base64 and not isinstance(foto_base64, str):
		frappe.throw(_("'foto_base64' tem de ser texto base64."))

	doc = frappe.get_doc({
		"doctype": "Ocorrencia",
		"naming_series": "OC-.YY.-.##",
		"assunto": assunto,
		"estado": "Aberta",
		"data": data,
		"hora": _normalizar_hora(hora),
		"delegacao": info_posto.delegacao,
		"posto": posto,
		"tipo": tipo,
		"gravidade": gravidade,
		"vigilantes_envolvidos": linhas,
		"descricao": descricao,
		"accao_tomada": (accao_tomada or "").strip() or None,
		"referencia_externa": referencia_externa,
	})
	doc.insert()

	foto = _anexar_foto(doc, foto_base64, foto_nome) if foto_base64 else None
	return {"ocorrencia": doc.name, "estado": doc.estado, "foto": foto, "ja_existia": False}


@frappe.whitelist()
def get_ocorrencias(posto, desde=None, ate=None):
	"""Ocorrências of this posto (by anyone), newest first, with how CCO is
	handling them (estado / acção tomada / resolução)."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	_get_posto_activo(posto)
	filtros = {"posto": posto}
	if desde and ate:
		filtros["data"] = ["between", [desde, ate]]
	elif desde:
		filtros["data"] = [">=", desde]
	elif ate:
		filtros["data"] = ["<=", ate]
	rows = frappe.get_all(
		"Ocorrencia",
		filters=filtros,
		fields=[
			"name as ocorrencia", "assunto", "data", "hora", "tipo", "gravidade", "estado",
			"accao_tomada", "resolvido_por", "data_resolucao", "referencia_externa",
		],
		order_by="data desc, creation desc",
		limit_page_length=500,
	)
	for r in rows:
		if r.hora is not None:
			r.hora = str(r.hora)[:5]
	return rows


@frappe.whitelist()
def remover_ocorrencia(posto, ocorrencia):
	"""Delete an ocorrência registered in error — only from its own posto, only
	while still "Aberta" (CCO hasn't started on it) and only one the SMV
	integration itself created."""
	frappe.only_for((PAPEL_SMV, "System Manager"))
	_get_posto_activo(posto)
	info = frappe.db.get_value("Ocorrencia", ocorrencia, ["posto", "estado", "owner"], as_dict=True)
	if not info:
		frappe.throw(_("Ocorrência <b>{0}</b> não existe.").format(ocorrencia), frappe.DoesNotExistError)
	if info.posto != posto:
		frappe.throw(_("Esta ocorrência não pertence ao posto <b>{0}</b>.").format(posto), frappe.PermissionError)
	if info.estado != "Aberta":
		frappe.throw(
			_("A ocorrência <b>{0}</b> já está em <b>{1}</b> — só o CCO a pode alterar no SIGOS.")
			.format(ocorrencia, info.estado),
			title=_("Ocorrência Em Tratamento"),
		)
	if info.owner != SMV_USER and frappe.session.user != "Administrator" and "System Manager" not in frappe.get_roles():
		frappe.throw(_("Esta ocorrência não foi criada pela integração SMV."), frappe.PermissionError)
	frappe.delete_doc("Ocorrencia", ocorrencia)
	return {"removido": True}


# ─── One-time setup (run by a System Manager, not part of the SMV contract) ───

@frappe.whitelist()
def configurar_integracao_smv():
	"""Idempotent one-time setup: creates the smv@integration.sigos.local service
	user (Role + Ausencias permission already live in ausencias.json/hooks.py —
	`bench migrate` creates the Role automatically the first time it syncs).
	Run once, e.g. `bench --site <site> execute sigos.mobile_api.configurar_integracao_smv`.
	Does NOT generate API keys — call gerar_credenciais_smv() next."""
	frappe.only_for("System Manager")

	if not frappe.db.exists("User", SMV_USER):
		frappe.get_doc({
			"doctype": "User",
			"email": SMV_USER,
			"first_name": "SMV Integration",
			"send_welcome_email": 0,
			"user_type": "System User",
			"roles": [{"role": PAPEL_SMV}],
		}).insert(ignore_permissions=True)
	elif not frappe.db.exists("Has Role", {"parent": SMV_USER, "role": PAPEL_SMV}):
		user = frappe.get_doc("User", SMV_USER)
		user.append("roles", {"role": PAPEL_SMV})
		user.save(ignore_permissions=True)

	frappe.db.commit()
	return {"user": SMV_USER, "role": PAPEL_SMV, "proximo_passo": "gerar_credenciais_smv"}


@frappe.whitelist()
def gerar_credenciais_smv():
	"""Generate/rotate the API key+secret for the SMV service user. api_secret is
	only ever returned HERE (Frappe stores it hashed after this) — copy it
	immediately into SMV's backend config. Re-running this rotates the secret
	and invalidates the previous one instantly — the whole 'lost/leaked
	credential' story is just running this again."""
	frappe.only_for("System Manager")
	if not frappe.db.exists("User", SMV_USER):
		frappe.throw(_("Utilizador SMV ainda não existe — corra configurar_integracao_smv() primeiro."))

	from frappe.core.doctype.user.user import generate_keys
	resultado = generate_keys(SMV_USER)
	api_key = frappe.db.get_value("User", SMV_USER, "api_key")
	return {"api_key": api_key, "api_secret": resultado["api_secret"]}
