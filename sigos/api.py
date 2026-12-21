import frappe
from frappe import _

# ─── Role gates for whitelisted endpoints ──────────────────────────────────────
# Every @frappe.whitelist() function here used to be callable by ANY authenticated
# Desk user regardless of role — several write via ignore_permissions=True or raw
# frappe.db.set_value/sql, which bypass the doctype's own permission grid entirely.
# These three tuples mirror what the underlying doctypes already declare, so the
# API stops being a side-channel around permissions the doctype JSON already
# enforces in the UI. See sigos/security_ops/doctype/vigilante/vigilante.json,
# escala_do_vigilante.json, posto_de_vigilancia.json for the source of truth.
PAPEIS_INTERNOS = (
	"System Manager", "SIGOS Manager", "Aprovador RH",
	"Aprovador Operações", "Operações SIGOS", "Supervisor SIGOS",
)  # baseline — every real SIGOS user holds at least one of these; no portal/guest access exists.
PAPEIS_OPERACOES = ("System Manager", "SIGOS Manager", "Aprovador Operações", "Operações SIGOS")
# ^ matches Vigilante/Escala Do Vigilante/Posto De Vigilancia's own write roster.
PAPEIS_SALARIO = ("System Manager", "SIGOS Manager", "Aprovador RH", "RH Normal")
# ^ matches Vigilante's permlevel-2 (salário/dados bancários) write roster.


def _vigilantes_com_escala_futura(excluir_escala=None):
	"""
	Vigilantes that have FUTURE rows (data >= today) in any active Escala.
	With one-escala-per-posto, this is how we detect 'already scheduled elsewhere'.
	"""
	from frappe.utils import nowdate
	cond = "AND e.name != %(excl)s" if excluir_escala else ""
	return frappe.db.sql(
		f"""
		SELECT DISTINCT te.vigilante
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		WHERE e.estado = 'Activo'
		  AND te.data >= %(hoje)s
		  {cond}
		""",
		{"hoje": nowdate(), "excl": excluir_escala or ""},
		pluck="vigilante",
	)


@frappe.whitelist()
def get_reservas_disponiveis(delegacao=None, excluir_escala=None):
	"""
	Return benched reserve guards (status = Reserva) that are NOT already committed to an
	active escala. Used by the Escala 'Alocar Reservas' dialog. Reserva is an ESTADO — a
	benched, available guard; categoria is irrelevant to the pool.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	ocupados = set(_vigilantes_com_escala_futura(excluir_escala=excluir_escala))

	filters = {"status": "Reserva"}
	if delegacao:
		filters["delegacao"] = delegacao

	vigs = frappe.get_all(
		"Vigilante",
		filters=filters,
		fields=["name", "nome_completo", "categoria", "posto_de_vigilancia"],
		order_by="nome_completo",
		limit_page_length=500,
	)
	return [v for v in vigs if v.name not in ocupados]


@frappe.whitelist()
def alocar_reservas(posto, vigilantes, regime=None):
	"""
	Deploy a team of reserve guards to a (temporary) posto.
	Assigns each to the posto + regime (vig.save → occupation, Employee sync, capacity).
	Categoria is kept, so they return to the pool when the post closes.
	The post's Escala (built separately) then picks them up via Sincronizar.
	"""
	frappe.only_for(PAPEIS_OPERACOES)
	import json
	if isinstance(vigilantes, str):
		vigilantes = json.loads(vigilantes)
	if not vigilantes:
		return {"alocados": 0}

	max_vagas = frappe.db.get_value("Posto De Vigilancia", posto, "numero_de_vagas") or 0
	if max_vagas:
		atual = frappe.db.count("Vigilante", {"posto_de_vigilancia": posto, "status": "Activo"})
		a_adicionar = sum(
			1 for v in vigilantes
			if frappe.db.get_value("Vigilante", v, "posto_de_vigilancia") != posto
		)
		if atual + a_adicionar > max_vagas:
			frappe.throw(
				_("Capacidade excedida: o posto tem <b>{0}</b> vaga(s) livre(s), "
				  "mas seleccionou <b>{1}</b> nova(s).").format(max_vagas - atual, a_adicionar),
				title=_("Capacidade do Posto"),
			)

	alocados = 0
	for v in vigilantes:
		vig = frappe.get_doc("Vigilante", v)
		vig.posto_de_vigilancia = posto
		if regime:
			vig.regime_do_vigilante = regime
		vig.save(ignore_permissions=True)
		alocados += 1

	return {"alocados": alocados}


@frappe.whitelist()
def get_substitutos_disponiveis(doctype, txt, searchfield, start, page_len, filters):
	"""
	Frappe link search for vigilante_substituto. Eligible = benched reserve guards
	(status = Reserva). Reserva is an ESTADO, not a categoria — an available, benched
	guard ready to cover an absence.
	When grupo_delegados is passed, the pool is scoped to that grupo's delegações —
	each grupo covers its absences with its own people.
	When data (+periodo) is passed, guards are EXCLUDED if a submitted Ausencias of
	that day already marks them absent, or already books them as substituto for the
	same periodo — no double-booking a reserve across documents.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	import json
	if isinstance(filters, str):
		filters = json.loads(filters)

	excluir     = filters.get("excluir") or ""
	data        = filters.get("data") or ""
	periodo     = filters.get("periodo") or ""
	excluir_doc = filters.get("excluir_doc") or ""
	grupo       = filters.get("grupo_delegados") or ""
	# excluir_lista: the CURRENT (unsaved) doc's absentees + already-chosen replacements
	excluir_lista = filters.get("excluir_lista") or []
	if isinstance(excluir_lista, str):
		excluir_lista = json.loads(excluir_lista)

	lista = [v for v in excluir_lista if v]
	if excluir:
		lista.append(excluir)
	excluir_sql = "AND v.name NOT IN %(lista)s" if lista else ""

	grupo_sql = ""
	delegs = ()
	if grupo:
		delegs = tuple(frappe.get_all(
			"Grupo Delegados Item", filters={"parent": grupo}, pluck="delegacao",
		))
		if delegs:
			grupo_sql = "AND v.delegacao IN %(delegs)s"

	ocupado_sql = ""
	if data:
		excl_doc_sql = "AND a.name != %(excluir_doc)s" if excluir_doc else ""
		ocupado_sql = f"""
		  AND NOT EXISTS (
			SELECT 1 FROM `tabTabela Ausencia` ta
			JOIN `tabAusencias` a ON a.name = ta.parent
			WHERE a.docstatus = 1 AND a.data = %(data)s {excl_doc_sql}
			  AND (ta.vigilante = v.name
			       OR (ta.vigilante_substituto = v.name AND a.periodo = %(periodo)s))
		  )"""

	return frappe.db.sql(
		f"""
		SELECT v.name, v.nome_completo, v.categoria, v.status
		FROM `tabVigilante` v
		WHERE v.status = 'Reserva'
		  AND (v.cobertura_de_posto_activa IS NULL OR v.cobertura_de_posto_activa = '')
		  AND (v.name LIKE %(txt)s OR v.nome_completo LIKE %(txt)s)
		  {excluir_sql}
		  {grupo_sql}
		  {ocupado_sql}
		ORDER BY v.nome_completo
		LIMIT %(start)s, %(page_len)s
		""",
		{
			"txt":         f"%{txt}%",
			"lista":       tuple(lista) or ("",),
			"delegs":      delegs,
			"data":        data,
			"periodo":     periodo,
			"excluir_doc": excluir_doc,
			"start":       start,
			"page_len":    page_len,
		},
	)


@frappe.whitelist()
def get_escalados_no_posto_dia(doctype, txt, searchfield, start, page_len, filters):
	"""
	Link search for 'Dobra de Turno': only Vigilantes that were ESCALADOS (scheduled)
	at the given posto on the given day — they're already on site and can double up.
	Excludes guards with a SUBMITTED absence on that day, plus everyone in
	excluir_lista (the current doc's absentees and already-chosen replacements).
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	import json
	if isinstance(filters, str):
		filters = json.loads(filters)

	posto       = filters.get("posto")   or ""
	data        = filters.get("data")    or ""
	excluir     = filters.get("excluir") or ""
	excluir_doc = filters.get("excluir_doc") or ""
	excluir_lista = filters.get("excluir_lista") or []
	if isinstance(excluir_lista, str):
		excluir_lista = json.loads(excluir_lista)
	if not (posto and data):
		return []

	lista = [v for v in excluir_lista if v]
	if excluir:
		lista.append(excluir)
	excluir_sql = "AND te.vigilante NOT IN %(lista)s" if lista else ""
	excl_doc_sql = "AND ax.name != %(excluir_doc)s" if excluir_doc else ""

	return frappe.db.sql(
		f"""
		SELECT DISTINCT te.vigilante, v.nome_completo, te.turno
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabVigilante` v ON v.name = te.vigilante
		WHERE te.posto = %(posto)s AND te.data = %(data)s
		  AND (te.vigilante LIKE %(txt)s OR v.nome_completo LIKE %(txt)s)
		  {excluir_sql}
		  AND NOT EXISTS (
			SELECT 1 FROM `tabTabela Ausencia` tax
			JOIN `tabAusencias` ax ON ax.name = tax.parent
			WHERE ax.docstatus = 1 AND ax.data = %(data)s {excl_doc_sql}
			  AND tax.vigilante = te.vigilante
		  )
		ORDER BY v.nome_completo
		LIMIT %(start)s, %(page_len)s
		""",
		{
			"posto":       posto,
			"data":        data,
			"lista":       tuple(lista) or ("",),
			"excluir_doc": excluir_doc,
			"txt":         f"%{txt}%",
			"start":       start,
			"page_len":    page_len,
		},
	)


@frappe.whitelist()
def get_vigilantes_de_folga_na_delegacao_dia(doctype, txt, searchfield, start, page_len, filters):
	"""
	Link search for 'Horas Extras': every Vigilante on FOLGA (day off) that day,
	scoped to the ABSENT guard's delegação — NOT the posto. A folga guard from any
	posto in the same delegação can be called in for an unplanned extra shift, so
	unlike get_escalados_no_posto_dia (Dobra/Meia Dobra — must be already AT that
	posto), this deliberately doesn't filter by posto. Requires an Activo escala,
	since folga rows are more likely to be stale future rows an archived Escala
	never pruned.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	import json
	if isinstance(filters, str):
		filters = json.loads(filters)

	delegacao   = filters.get("delegacao") or ""
	data        = filters.get("data")    or ""
	excluir     = filters.get("excluir") or ""
	excluir_doc = filters.get("excluir_doc") or ""
	excluir_lista = filters.get("excluir_lista") or []
	if isinstance(excluir_lista, str):
		excluir_lista = json.loads(excluir_lista)
	if not (delegacao and data):
		return []

	lista = [v for v in excluir_lista if v]
	if excluir:
		lista.append(excluir)
	excluir_sql = "AND te.vigilante NOT IN %(lista)s" if lista else ""
	excl_doc_sql = "AND ax.name != %(excluir_doc)s" if excluir_doc else ""

	return frappe.db.sql(
		f"""
		SELECT DISTINCT te.vigilante, v.nome_completo, te.turno
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabVigilante` v ON v.name = te.vigilante
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent AND e.estado = 'Activo'
		JOIN `tabTurno` t ON t.name = te.turno
		WHERE v.delegacao = %(delegacao)s AND te.data = %(data)s AND t.e_folga = 1
		  AND (te.vigilante LIKE %(txt)s OR v.nome_completo LIKE %(txt)s)
		  {excluir_sql}
		  AND NOT EXISTS (
			SELECT 1 FROM `tabTabela Ausencia` tax
			JOIN `tabAusencias` ax ON ax.name = tax.parent
			WHERE ax.docstatus = 1 AND ax.data = %(data)s {excl_doc_sql}
			  AND tax.vigilante = te.vigilante
		  )
		ORDER BY v.nome_completo
		LIMIT %(start)s, %(page_len)s
		""",
		{
			"delegacao":   delegacao,
			"data":        data,
			"lista":       tuple(lista) or ("",),
			"excluir_doc": excluir_doc,
			"txt":         f"%{txt}%",
			"start":       start,
			"page_len":    page_len,
		},
	)


@frappe.whitelist()
def get_substitutos_para_wizard(doctype, txt, searchfield, start, page_len, filters):
	"""
	Wizard substituto search: benched reserve guards (status = Reserva) AND not in another
	active Escala overlapping the given escala's period. Reserva is an ESTADO, not a categoria.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	import json
	if isinstance(filters, str):
		filters = json.loads(filters)

	escala_name = filters.get("escala_name") or ""
	excluir     = filters.get("excluir")     or ""

	# Vigilantes already committed to a future schedule in another active Escala
	ocupados = _vigilantes_com_escala_futura(excluir_escala=escala_name) if escala_name else []

	excluidos = list(set(ocupados + ([excluir] if excluir else [])))
	not_in    = "AND v.name NOT IN %(excluidos)s" if excluidos else ""

	return frappe.db.sql(
		f"""
		SELECT v.name, v.nome_completo, v.categoria
		FROM `tabVigilante` v
		WHERE v.status    = 'Reserva'
		  AND (v.name LIKE %(txt)s OR v.nome_completo LIKE %(txt)s)
		  {not_in}
		ORDER BY v.nome_completo
		LIMIT %(start)s, %(page_len)s
		""",
		{
			"txt":       f"%{txt}%",
			"excluidos": tuple(excluidos) if excluidos else ("__none__",),
			"start":     start,
			"page_len":  page_len,
		},
	)


@frappe.whitelist()
def get_vigilante_data(vigilante, data):
	"""Return schedule data (posto, regime, turno, periodo) for a vigilante on a given date."""
	frappe.only_for(PAPEIS_INTERNOS)
	return frappe.db.sql(
		"""
		SELECT
			te.vigilante,
			te.posto,
			te.regime,
			te.turno,
			te.periodo
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		WHERE te.vigilante = %s
		  AND te.data = %s
		  AND e.estado = 'Activo'
		""",
		(vigilante, data),
		as_dict=True
	)


@frappe.whitelist()
def get_filtered_vigilantes(periodo, data):
	"""Return distinct vigilantes active in the schedule for a given periodo and date."""
	frappe.only_for(PAPEIS_INTERNOS)
	results = frappe.db.sql(
		"""
		SELECT DISTINCT te.vigilante
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		JOIN `tabTurno` t ON t.name = te.turno
		WHERE t.periodo = %s
		  AND te.data = %s
		  AND e.estado = 'Activo'
		""",
		(periodo, data),
		as_dict=True
	)
	return [r["vigilante"] for r in results]


@frappe.whitelist()
def get_vigilantes_on_folga(data):
	"""Return vigilantes whose turno is a folga turn on the given date (from active Escalas)."""
	frappe.only_for(PAPEIS_INTERNOS)
	if not data:
		frappe.throw(_("Data é obrigatória"))

	return frappe.db.sql(
		"""
		SELECT te.vigilante, te.posto, te.turno
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		JOIN `tabTurno` t ON t.name = te.turno
		WHERE te.data = %(data)s
		  AND t.e_folga = 1
		  AND e.estado = 'Activo'
		""",
		{"data": data},
		as_dict=True
	)


@frappe.whitelist()
def get_vigilantes_sem_escala_activa_query(doctype, txt, searchfield, start, page_len, filters):
	"""
	Frappe link search query — returns Vigilantes not in any active Escala
	overlapping the given escala's period. Used by the wizard substituto picker.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	escala_name = filters.get("escala_name") or ""
	excluir     = filters.get("excluir") or ""

	if not escala_name:
		return []

	ocupados = _vigilantes_com_escala_futura(excluir_escala=escala_name)

	excluidos = list(set(ocupados + ([excluir] if excluir else [])))

	not_in = "AND v.name NOT IN %(excluidos)s" if excluidos else ""

	return frappe.db.sql(
		f"""
		SELECT v.name, v.nome_completo
		FROM `tabVigilante` v
		WHERE v.status = 'Activo'
		  AND (v.name LIKE %(txt)s OR v.nome_completo LIKE %(txt)s)
		  {not_in}
		ORDER BY v.nome_completo
		LIMIT %(start)s, %(page_len)s
		""",
		{
			"txt":       f"%{txt}%",
			"excluidos": tuple(excluidos) if excluidos else ("__none__",),
			"start":     start,
			"page_len":  page_len,
		},
	)


@frappe.whitelist()
def get_vigilantes_sem_escala_activa(escala_name, delegacao=None):
	"""
	Return Vigilante names that are NOT currently in any active Escala
	with a period overlapping the given escala's period.
	Used to filter the substituto picker in the wizard.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	ocupados = _vigilantes_com_escala_futura(excluir_escala=escala_name)

	filters = [
		["status", "=", "Activo"],
	]
	if ocupados:
		filters.append(["name", "not in", ocupados])
	if delegacao:
		filters.append(["delegacao", "=", delegacao])

	return frappe.get_all("Vigilante", filters=filters, fields=["name", "nome_completo"], limit=200)


@frappe.whitelist()
def get_vigilantes_em_outra_escala(escala_name, vigilantes):
	"""
	Given a list of vigilante names, return those that already have FUTURE rows
	in another active Escala.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	import json
	from frappe.utils import nowdate
	if isinstance(vigilantes, str):
		vigilantes = json.loads(vigilantes)
	if not vigilantes:
		return []

	return frappe.db.sql(
		"""
		SELECT DISTINCT te.vigilante, e.name AS escala
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		WHERE e.estado     = 'Activo'
		  AND e.name       != %(escala)s
		  AND te.data      >= %(hoje)s
		  AND te.vigilante IN %(vigilantes)s
		""",
		{
			"escala":     escala_name,
			"hoje":       nowdate(),
			"vigilantes": tuple(vigilantes),
		},
		as_dict=True,
	)


@frappe.whitelist()
def get_escalas_activas_para_vigilante(vigilante):
	"""Return active Escalas containing this vigilante, with row counts."""
	frappe.only_for(PAPEIS_INTERNOS)
	from sigos.utils import get_escalas_activas_com_vigilante
	escalas = get_escalas_activas_com_vigilante(vigilante)

	for e in escalas:
		nome_vig = frappe.db.get_value("Vigilante", vigilante, "nome_completo")
		e["nome_vigilante"] = nome_vig or vigilante

		# Count future rows for this vigilante
		from frappe.utils import today
		e["linhas_futuras"] = frappe.db.count(
			"Tabela De Escala De Vigilante",
			{"parent": e.name, "vigilante": vigilante, "data": [">=", today()]},
		)

	return escalas


@frappe.whitelist()
def actualizar_escala_apos_mudanca(
	escala_name, vigilante, accao, data_inicio=None,
	novo_vigilante=None, turno_inicial=None, detectar_turno=0, novo_regime=None,
):
	"""
	After a guard change, update the posto's Escala via its guard list.
	Day rows regenerate automatically through reconciliar_escala() on save.

	accao:
	  "remover"    — remove vigilante from the escala's guard list
	  "substituir" — remove vigilante, add novo_vigilante to the guard list
	  "manter" / "pular" — nothing
	"""
	frappe.only_for(PAPEIS_OPERACOES)
	if accao in ("manter", "pular"):
		return {"removido": 0, "adicionado": 0}

	escala = frappe.get_doc("Escala Do Vigilante", escala_name)

	# Capture the slot (turno_inicial) the removed guard occupied
	vacated = next(
		(g.turno_inicial for g in escala.tab_vigilante_do_posto if g.vigilante == vigilante),
		None,
	)

	# Remove the affected vigilante from the guard list
	escala.set("tab_vigilante_do_posto", [
		g for g in escala.tab_vigilante_do_posto if g.vigilante != vigilante
	])

	adicionado = 0
	if accao == "substituir" and novo_vigilante:
		if novo_vigilante in _vigilantes_com_escala_futura(excluir_escala=escala_name):
			frappe.throw(
				_("O vigilante <b>{0}</b> já está noutra escala activa. "
				  "Um vigilante só pode estar numa escala.").format(novo_vigilante),
				title=_("Vigilante em Escala Duplicada"),
			)

		# By default the replacement inherits the vacated slot (preserves coverage).
		# If a turno was explicitly chosen, use it.
		turno = turno_inicial if (turno_inicial and not detectar_turno) else vacated
		if not turno:
			from sigos.utils import get_regime_turno_sequence
			seq = get_regime_turno_sequence(escala.regime_do_vigilante)
			working = [t for t in seq if not t.get("e_folga")]
			turno = working[0]["turno"] if working else None

		# Collision: another guard already on this slot → swap them to the vacated slot
		# (not on a Calendário de Equipas escala — team members share a slot)
		if turno and turno != vacated and vacated and not escala.get("usa_calendario"):
			colidente = next(
				(g for g in escala.tab_vigilante_do_posto if g.turno_inicial == turno),
				None,
			)
			if colidente:
				colidente.turno_inicial = vacated

		escala.append("tab_vigilante_do_posto", {
			"vigilante": novo_vigilante,
			"turno_inicial": turno,
		})
		adicionado = 1

	escala.save(ignore_permissions=True)  # validate → reconciliar regenerates day rows
	return {"removido": 1, "adicionado": adicionado}


@frappe.whitelist()
def gerar_escala_posto(escala_name):
	"""Manually generate/extend the escala (button). Reconcile runs in validate on save."""
	frappe.only_for(PAPEIS_OPERACOES)
	escala = frappe.get_doc("Escala Do Vigilante", escala_name)
	escala.reconciliar_escala()
	escala.save(ignore_permissions=True)
	return {"gerado_ate": str(escala.gerado_ate), "linhas": len(escala.tabela_de_escala)}


@frappe.whitelist()
def limpar_futuro_escala(escala_name):
	"""Remove all future, non-override rows."""
	frappe.only_for(PAPEIS_OPERACOES)
	escala = frappe.get_doc("Escala Do Vigilante", escala_name)
	escala.limpar_futuro()
	escala.save(ignore_permissions=True)
	return {"linhas": len(escala.tabela_de_escala)}


@frappe.whitelist()
def limpar_tudo_escala(escala_name):
	"""Full reset of the generated calendar (roster untouched) — the alternative
	to deleting the whole Escala just to rebuild it from scratch."""
	frappe.only_for(PAPEIS_OPERACOES)
	escala = frappe.get_doc("Escala Do Vigilante", escala_name)
	escala.limpar_tudo()
	escala.save(ignore_permissions=True)
	return {"linhas": len(escala.tabela_de_escala)}


@frappe.whitelist()
def get_regime_turnos(regime):
	"""
	Return the ordered turno sequence for a regime.
	Used by Escala Do Vigilante JS to generate the schedule dynamically.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	from sigos.utils import get_regime_turno_sequence
	return get_regime_turno_sequence(regime)


@frappe.whitelist()
def get_turnos_do_regime_query(doctype, txt, searchfield, start, page_len, filters):
	"""Link search: working (non-folga) turnos that belong to a regime."""
	frappe.only_for(PAPEIS_INTERNOS)
	import json
	if isinstance(filters, str):
		filters = json.loads(filters)
	regime = filters.get("regime") or ""
	if not regime:
		return []

	return frappe.db.sql(
		"""
		SELECT t.name, t.periodo
		FROM `tabRegime Turno Item` rti
		JOIN `tabTurno` t ON t.name = rti.turno
		WHERE rti.parent = %(regime)s
		  AND (t.e_folga IS NULL OR t.e_folga = 0)
		  AND (t.name LIKE %(txt)s)
		ORDER BY rti.idx
		LIMIT %(start)s, %(page_len)s
		""",
		{"regime": regime, "txt": f"%{txt}%", "start": start, "page_len": page_len},
	)


@frappe.whitelist()
def get_vigilantes_da_escala(data, periodo=None, grupo_delegados=None, excluir_doc=None, incluir_folga=0):
	"""
	Return every vigilante expected on shift for data+periodo,
	enriched with posto, turno, regime, delegacao and nome_completo.
	Optionally scoped to the delegacoes in grupo_delegados.
	Each row is annotated with ja_registado_em / ja_registado_estado when the guard
	already has an absence in ANOTHER doc (draft or submitted) for this data+periodo —
	the deck greys them out at add-time instead of erroring at save.
	Used by the Ausencias quick-add dialog and set_query filter, and by the
	Vigilantes de Hoje CCO board (incluir_folga=1).

	incluir_folga: when true, ALSO returns the guard's folga (day-off) row for this
	data, regardless of periodo — a folga turno has no periodo of its own (it covers
	the whole day, see Turno fixtures), so it's included via an OR on the periodo
	match rather than the periodo filter itself. Default 0 reproduces the exact
	previous query (folga rows never match a real periodo, so they're excluded
	exactly as before) — existing callers (Ausencias quick-add) are unaffected.

	periodo: pass None/empty for "Todos" — every guard scheduled that date, working
	or folga, regardless of período (useful for a grupo mixing regime types, e.g.
	classic Manhã/Noite postos alongside team-rostered Único ones).
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	if periodo:
		folga_clause = "OR t.e_folga = 1" if int(incluir_folga or 0) else ""
		periodo_where = f"AND (t.periodo = %(periodo)s {folga_clause})"
	else:
		periodo_where = ""
	base_sql = """
		SELECT
			te.name AS escala_row,
			te.vigilante,
			v.nome_completo,
			v.mecanografico,
			v.delegacao,
			v.categoria,
			COALESCE(cv.faltas_pelo_rh, 0) AS faltas_pelo_rh,
			v.contacto,
			v.contacto_alternativo,
			v.residencia,
			v.supervisor,
			v.cobertura_de_posto_activa,
			te.posto,
			p.nome_do_posto,
			p.indicativo,
			te.turno,
			te.turno_equipa,
			te.regime,
			COALESCE(NULLIF(te.periodo, ''), t.periodo) AS periodo,
			t.e_folga,
			COALESCE(rti.n_de_faltas, 1) AS n_de_faltas
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		JOIN `tabVigilante` v ON v.name = te.vigilante
		JOIN `tabTurno` t ON t.name = te.turno
		LEFT JOIN `tabRegime Turno Item` rti
			ON rti.parent = te.regime AND rti.turno = te.turno
		LEFT JOIN `tabPosto De Vigilancia` p ON p.name = te.posto
		LEFT JOIN `tabCategoria Vigilante` cv ON cv.name = v.categoria
		WHERE e.estado = 'Activo'
		  AND te.data = %(data)s
		  {periodo_where}
		{extra}
		ORDER BY v.delegacao, v.nome_completo
	"""
	params = {"data": data}
	if periodo:
		params["periodo"] = periodo

	extra = ""
	if grupo_delegados:
		delegacoes = frappe.get_all(
			"Grupo Delegados Item",
			filters={"parent": grupo_delegados},
			fields=["delegacao"],
			pluck="delegacao",
		)
		if delegacoes:
			# frappe.db.sql supports tuple for IN
			params["delegacoes"] = tuple(delegacoes)
			extra = "AND v.delegacao IN %(delegacoes)s"

	rows = frappe.db.sql(base_sql.format(extra=extra, periodo_where=periodo_where), params, as_dict=True)
	_marcar_ja_registados(rows, data, periodo, excluir_doc)
	_marcar_licencas(rows, data)
	_marcar_coberturas(rows)
	return rows


@frappe.whitelist()
def get_vagas_desfalcadas(periodo=None, grupo_delegados=None):
	"""
	Open Vaga De Posto slots (posto+regime+turno a Rotatividade vacated with no
	substituto) whose turno matches this periodo. Vigilantes de Hoje shows these
	as a nameless "Desfalque" line so ops knows the spot still needs filling —
	enriched with who left and why (vigilante_anterior + the origin Rotatividade's
	motivo/operação) when the vaga was opened by one, which is most of them.
	A vaga has no date of its own — it stays open across every day/periodo view
	until someone actually lands on that exact slot (auto-closed by
	escala_do_vigilante._adicionar_vigilante_a_escala).

	periodo: pass None/empty for "Todos" — every open vaga regardless of período.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	periodo_where = "AND t.periodo = %(periodo)s" if periodo else ""
	base_sql = """
		SELECT
			vp.name,
			vp.posto_de_vigilancia AS posto,
			p.nome_do_posto,
			p.indicativo,
			vp.turno,
			vp.turno_equipa,
			vp.regime,
			vp.delegacao,
			vp.vigilante_anterior,
			va.nome_completo AS vigilante_anterior_nome,
			vp.origem_rotatividade,
			r.motivo AS rotatividade_motivo,
			oper.operacao AS rotatividade_operacao,
			vp.data_abertura
		FROM `tabVaga De Posto` vp
		JOIN `tabTurno` t ON t.name = vp.turno
		LEFT JOIN `tabPosto De Vigilancia` p ON p.name = vp.posto_de_vigilancia
		LEFT JOIN `tabVigilante` va ON va.name = vp.vigilante_anterior
		LEFT JOIN `tabRotatividade` r ON r.name = vp.origem_rotatividade
		LEFT JOIN `tabOperacao De Rotatividade` oper ON oper.name = r.abreviatura_op
		WHERE vp.estado = 'Aberta'
		  AND IFNULL(p.estado, 'Activo') != 'Inactivo'
		  {periodo_where}
		{extra}
		ORDER BY p.nome_do_posto
	"""
	params = {}
	if periodo:
		params["periodo"] = periodo

	extra = ""
	if grupo_delegados:
		delegacoes = frappe.get_all(
			"Grupo Delegados Item",
			filters={"parent": grupo_delegados},
			fields=["delegacao"],
			pluck="delegacao",
		)
		if delegacoes:
			params["delegacoes"] = tuple(delegacoes)
			extra = "AND vp.delegacao IN %(delegacoes)s"

	return frappe.db.sql(base_sql.format(extra=extra, periodo_where=periodo_where), params, as_dict=True)


@frappe.whitelist()
def get_vigilantes_reserva(grupo_delegados=None, excluir_doc=None, data=None, periodo=None):
	"""
	Return every vigilante in Reserva (bench, not assigned to any posto) — the
	roster source for 'Falta de Reserva'. When the guard's delegação has a
	Reserva-tipo Escala Do Vigilante (tipo_de_escala == "Reserva" — a special
	escala with no posto, scoped by delegação instead, see
	escala_do_vigilante.py) with a real row for data+periodo, this returns their
	actual theoretical turno/regime, the same way get_vigilantes_da_escala does
	for real postos — Ausencias._calcular_n_faltas_todas_linhas then weighs a
	Falta de Reserva exactly like a Normal absence (SIGOS Settings.
	metodo_faltas_reserva == "Peso do Turno"). Guards with no matching escala row
	(no Reserva escala for their delegação, or a periodo mismatch) simply come
	back with turno/regime = NULL, same as before this feature existed —
	Ausencias falls back to the flat n_faltas_reserva constant for those.
	Optionally scoped to the delegacoes in grupo_delegados; annotated the same way
	as the escala roster so already-registered guards grey out at add-time.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	if data and periodo:
		join_escala = """
			LEFT JOIN `tabEscala Do Vigilante` e
				ON e.tipo_de_escala = 'Reserva' AND e.delegacao = v.delegacao AND e.estado = 'Activo'
			LEFT JOIN `tabTabela De Escala De Vigilante` te
				ON te.parent = e.name AND te.vigilante = v.name AND te.data = %(data)s
			LEFT JOIN `tabTurno` t ON t.name = te.turno AND t.periodo = %(periodo)s
		"""
		# Only trust te.* when `t` actually matched the requested periodo — a
		# guard whose escala row that day is the WRONG periodo (e.g. their
		# theoretical turno is Noite but this sheet is registering Manhã) must
		# come back with no context, not a mismatched one.
		regime_col, posto_col, turno_col = (
			"CASE WHEN t.name IS NOT NULL THEN te.regime END",
			"CASE WHEN t.name IS NOT NULL THEN te.posto END",
			"CASE WHEN t.name IS NOT NULL THEN te.turno END",
		)
	else:
		join_escala = ""
		regime_col = posto_col = turno_col = "NULL"

	params = {"data": data, "periodo": periodo}

	extra = ""
	if grupo_delegados:
		delegacoes = frappe.get_all(
			"Grupo Delegados Item",
			filters={"parent": grupo_delegados},
			fields=["delegacao"],
			pluck="delegacao",
		)
		if delegacoes:
			params["delegacoes"] = tuple(delegacoes)
			extra = "AND v.delegacao IN %(delegacoes)s"

	rows = frappe.db.sql(
		f"""
		SELECT
			v.name AS vigilante,
			v.nome_completo,
			v.mecanografico,
			v.delegacao,
			COALESCE(cv.faltas_pelo_rh, 0) AS faltas_pelo_rh,
			{regime_col} AS regime,
			{posto_col} AS posto,
			{turno_col} AS turno
		FROM `tabVigilante` v
		LEFT JOIN `tabCategoria Vigilante` cv ON cv.name = v.categoria
		{join_escala}
		WHERE v.status = 'Reserva'
		  AND (v.cobertura_de_posto_activa IS NULL OR v.cobertura_de_posto_activa = '')
		{extra}
		ORDER BY v.delegacao, v.nome_completo
		""",
		params,
		as_dict=True,
	)
	if data and periodo:
		_marcar_ja_registados(rows, data, periodo, excluir_doc)
		_marcar_licencas(rows, data)
	return rows


@frappe.whitelist()
def get_vigilantes_faltas_rh(data, periodo=None, grupo_delegados=None, excluir_doc=None):
	"""
	Roster for the RH record type "Falta Administrativa": guards whose Categoria has
	faltas_pelo_rh, Activo or in Reserva. They have no escala, so every one is listed on
	any `data` and RH decides who was absent. Annotated like the other rosters.
	"""
	frappe.only_for(PAPEIS_SALARIO)
	params = {}
	extra = ""
	if grupo_delegados:
		delegacoes = frappe.get_all(
			"Grupo Delegados Item", filters={"parent": grupo_delegados}, pluck="delegacao",
		)
		if delegacoes:
			params["delegacoes"] = tuple(delegacoes)
			extra = "AND v.delegacao IN %(delegacoes)s"

	rows = frappe.db.sql(
		f"""
		SELECT v.name AS vigilante, v.nome_completo, v.mecanografico, v.delegacao, v.categoria,
		       v.posto_de_vigilancia AS posto, v.regime_do_vigilante AS regime
		FROM `tabVigilante` v
		JOIN `tabCategoria Vigilante` cv ON cv.name = v.categoria AND cv.faltas_pelo_rh = 1
		WHERE v.status IN ('Activo', 'Reserva')
		{extra}
		ORDER BY v.delegacao, v.nome_completo
		""",
		params,
		as_dict=True,
	)
	from sigos.utils import get_regime_turno_sequence
	for r in rows:
		# A regime with a single working turno (TDU) says which one was missed, and so its
		# weight; with several there is no way to know, and the day counts 1 falta.
		turnos = [t for t in get_regime_turno_sequence(r.regime) if not t.get("e_folga")] if r.regime else []
		unico = turnos[0] if len(turnos) == 1 else {}
		r.turno, r.periodo = unico.get("turno"), unico.get("periodo")
		r.n_de_faltas = unico.get("n_de_faltas") or 1
	_marcar_ja_registados(rows, data, periodo, excluir_doc)
	_marcar_licencas(rows, data)
	return rows


@frappe.whitelist()
def get_categorias_sem_escala():
	"""Categorias whose guards have no escala (not every role can read Categoria Vigilante)."""
	frappe.only_for(PAPEIS_INTERNOS + ("RH Normal",))
	from sigos.utils import categorias_sem_escala
	return sorted(categorias_sem_escala())


@frappe.whitelist()
def falta_rh_pede_subtipo():
	"""Whether a Falta must say Normal/Vermelha (RH Normal can't read SIGOS Settings)."""
	frappe.only_for(PAPEIS_SALARIO)
	return int(frappe.db.get_single_value("SIGOS Settings", "faltas_normal_vermelha_activo") or 0)


def _marcar_ja_registados(rows, data, periodo, excluir_doc=None):
	"""
	Annotate roster rows whose guard already has an absence registered in another
	Ausencias doc (any grupo) for the same data+periodo. Submitted wins over draft.

	Also stamps the full ja_* row detail (tipo, justificacao, proxima_accao, etc.)
	so a caller (Vigilantes de Hoje) can pre-fill an edit form in one round trip —
	purely additive, the Ausencias quick-add dialog only reads ja_registado_em/
	ja_registado_estado and ignores the rest.

	periodo: when None (the "Todos" view spans every período at once), conflicts
	are matched per-row by (vigilante, período) instead of a single shared value —
	one row may be Único while another is Manhã if the grupo mixes regime types.
	"""
	vigs = [r.vigilante for r in rows if r.get("vigilante")]
	if not vigs:
		return
	params = {"d": data, "vigs": tuple(vigs)}
	excl = ""
	if excluir_doc:
		excl = "AND a.name != %(excl)s"
		params["excl"] = excluir_doc
	# All períodos of the day: an exact (vigilante, período) hit is the guard's own
	# record; a hit on another período still blocks — one absence per guard per day.
	conflitos = frappe.db.sql(
		f"""
		SELECT ta.vigilante, a.periodo, a.name AS doc, a.docstatus,
		       ta.name AS ja_ausencia_row, ta.tipo_de_ausencia, ta.subtipo_falta,
		       ta.tipo_justificacao, ta.jutificativo, ta.proxima_accao,
		       ta.vigilante_substituto, ta.vigilante_a_dobrar, ta.vigilante_a_meia_dobra,
		       ta.vigilante_a_adiantar, ta.vigilante_a_horas_extras, ta.n_de_faltas,
		       COALESCE(v_sub.nome_completo, v_dob.nome_completo, v_mdb.nome_completo,
		                v_adi.nome_completo, v_he.nome_completo) AS ja_actor_nome
		FROM `tabTabela Ausencia` ta
		JOIN `tabAusencias` a ON a.name = ta.parent
		LEFT JOIN `tabVigilante` v_sub ON v_sub.name = ta.vigilante_substituto
		LEFT JOIN `tabVigilante` v_dob ON v_dob.name = ta.vigilante_a_dobrar
		LEFT JOIN `tabVigilante` v_mdb ON v_mdb.name = ta.vigilante_a_meia_dobra
		LEFT JOIN `tabVigilante` v_adi ON v_adi.name = ta.vigilante_a_adiantar
		LEFT JOIN `tabVigilante` v_he  ON v_he.name = ta.vigilante_a_horas_extras
		WHERE a.docstatus < 2 AND a.data = %(d)s
		  AND ta.vigilante IN %(vigs)s {excl}
		""",
		params,
		as_dict=True,
	)
	por_chave = {}
	por_vig = {}
	for c in conflitos:
		chave = (c.vigilante, c.periodo)
		if chave not in por_chave or c.docstatus > por_chave[chave].docstatus:
			por_chave[chave] = c
		if c.vigilante not in por_vig or c.docstatus > por_vig[c.vigilante].docstatus:
			por_vig[c.vigilante] = c
	for r in rows:
		c = por_chave.get((r.vigilante, r.periodo))
		if not c and por_vig.get(r.vigilante):
			# Absent on another período of the same day: blocked, but not this row's
			# own record (no ja_ausencia_row, so boards don't open it for editing).
			o = por_vig[r.vigilante]
			r["ja_registado_em"] = o.doc
			r["ja_registado_estado"] = _("ausência noutro período ({0})").format(o.periodo or "-")
			r["ja_outro_periodo"] = o.periodo or "-"
			continue
		if c:
			r["ja_registado_em"] = c.doc
			r["ja_registado_estado"] = "Submetido" if c.docstatus == 1 else "Rascunho"
			r["ja_ausencia_doc"] = c.doc
			r["ja_ausencia_row"] = c.ja_ausencia_row
			r["ja_tipo_de_ausencia"] = c.tipo_de_ausencia
			r["ja_subtipo_falta"] = c.subtipo_falta
			r["ja_tipo_justificacao"] = c.tipo_justificacao
			r["ja_jutificativo"] = c.jutificativo
			r["ja_proxima_accao"] = c.proxima_accao
			r["ja_vigilante_substituto"] = c.vigilante_substituto
			r["ja_vigilante_a_dobrar"] = c.vigilante_a_dobrar
			r["ja_vigilante_a_meia_dobra"] = c.vigilante_a_meia_dobra
			r["ja_vigilante_a_adiantar"] = c.vigilante_a_adiantar
			r["ja_vigilante_a_horas_extras"] = c.vigilante_a_horas_extras
			r["ja_n_de_faltas"] = c.n_de_faltas
			r["ja_actor_nome"] = c.ja_actor_nome

	# Guards COVERING an absence (substituto/dobra/adiantamento) in a submitted doc
	# of the same date can't be marked absent — grey them too.
	cobrindo = frappe.db.sql(
		f"""
		SELECT a.name AS doc,
		       ta.vigilante_substituto, ta.vigilante_a_dobrar, ta.vigilante_a_adiantar
		FROM `tabTabela Ausencia` ta
		JOIN `tabAusencias` a ON a.name = ta.parent
		WHERE a.docstatus = 1 AND a.data = %(d)s {excl}
		  AND (ta.vigilante_substituto IN %(vigs)s
		       OR ta.vigilante_a_dobrar IN %(vigs)s
		       OR ta.vigilante_a_adiantar IN %(vigs)s)
		""",
		params,
		as_dict=True,
	)
	cobre_doc = {}
	for c in cobrindo:
		for campo in ("vigilante_substituto", "vigilante_a_dobrar", "vigilante_a_adiantar"):
			if c.get(campo):
				cobre_doc.setdefault(c.get(campo), c.doc)
	for r in rows:
		if not r.get("ja_registado_em") and r.vigilante in cobre_doc:
			r["ja_registado_em"] = cobre_doc[r.vigilante]
			r["ja_registado_estado"] = "a cobrir uma ausência"


def _marcar_licencas(rows, data):
	"""
	Annotate roster rows whose guard has an APPROVED leave (any Leave Type)
	covering `data` — soft warning only, does NOT grey the guard out like
	_marcar_ja_registados does. Lets the Ausencias deck flag "this guard is on
	leave" before a supervisor taps Falta on them by mistake.
	"""
	vigs = [r.vigilante for r in rows if r.get("vigilante")]
	if not vigs:
		return

	pares = frappe.get_all(
		"Vigilante", filters={"name": ["in", vigs]}, fields=["name", "funcionario"],
	)
	emp_de_vig = {p.name: p.funcionario for p in pares if p.funcionario}
	if not emp_de_vig:
		return
	vig_de_emp = {emp: vig for vig, emp in emp_de_vig.items()}

	apps = frappe.get_all(
		"Leave Application",
		filters={
			"employee": ["in", list(emp_de_vig.values())],
			"status": "Approved",
			"docstatus": 1,
			"from_date": ["<=", data],
			"to_date": [">=", data],
		},
		fields=["employee", "leave_type"],
	)
	licenca_de_vig = {vig_de_emp[a.employee]: a.leave_type for a in apps if a.employee in vig_de_emp}
	for r in rows:
		if r.vigilante in licenca_de_vig:
			r["em_licenca"] = licenca_de_vig[r.vigilante]


def _marcar_coberturas(rows):
	"""
	Annotate roster rows that belong to either side of an Activa Cobertura De
	Posto: the original guard (cobertura_papel='titular_coberto') and the
	guard covering them (cobertura_papel='cobridor_provisorio') — Vigilantes de
	Hoje shows both with a small badge so the board makes clear who's the real
	titular vs. who's provisionally standing in.
	"""
	vigs = [r.vigilante for r in rows if r.get("vigilante")]
	if not vigs:
		return

	coberturas = frappe.get_all(
		"Cobertura De Posto",
		filters={
			"estado": "Activa",
			"vigilante_coberto": ["in", vigs],
		},
		fields=["name", "vigilante_coberto", "vigilante_cobridor"],
	)
	# A cobridor could theoretically be covering someone outside today's roster
	# filters (different grupo_delegados) — but they're always deployed onto the
	# SAME posto/turno as the titular, so if the titular is in `rows`, the
	# cobridor's own row (same posto/turno) will be too. No second query needed.
	papel_de_vig = {}
	par_de_vig = {}
	for c in coberturas:
		papel_de_vig[c.vigilante_coberto] = "titular_coberto"
		par_de_vig[c.vigilante_coberto] = c.vigilante_cobridor
		if c.vigilante_cobridor:
			papel_de_vig[c.vigilante_cobridor] = "cobridor_provisorio"
			par_de_vig[c.vigilante_cobridor] = c.vigilante_coberto

	for r in rows:
		if r.vigilante in papel_de_vig:
			r["cobertura_papel"] = papel_de_vig[r.vigilante]
			r["cobertura_par"] = par_de_vig[r.vigilante]


@frappe.whitelist()
def get_sigos_settings_flags():
	"""
	Small, extensible bag of SIGOS Settings flags a client-side form needs to know
	about BEFORE rendering (e.g. whether to show a conditional field) — the actual
	enforcement always stays server-side in the doctype's own validate(). Started
	for Vigilantes de Hoje's mark form (Subtipo de Falta visibility).
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	return {
		"faltas_normal_vermelha_activo": frappe.db.get_single_value(
			"SIGOS Settings", "faltas_normal_vermelha_activo"
		),
		"supervisor_activo": frappe.db.get_single_value(
			"SIGOS Settings", "supervisor_activo"
		),
	}


_ACCAO_CAMPO = {
	"Substituto": "vigilante_substituto",
	"Dobra de Turno": "vigilante_a_dobrar",
	"Meia Dobra": "vigilante_a_meia_dobra",
	"Adiantamento de Turno": "vigilante_a_adiantar",
	"Horas Extras": "vigilante_a_horas_extras",
}


def _resolver_grupo_delegados(vigilante):
	"""
	No User/Employee is tied to a "home" grupo anywhere in SIGOS — grupo_delegados
	is always an explicit choice (see Ausencias.grupo_delegados). When the caller
	(Vigilantes de Hoje browsing "Todos os Grupos") doesn't pass one, resolve it
	from the guard's delegação — but only when that's unambiguous.
	"""
	delegacao = frappe.db.get_value("Vigilante", vigilante, "delegacao")
	if not delegacao:
		frappe.throw(
			_("O vigilante <b>{0}</b> não tem Delegação definida — não é possível "
			  "determinar o Grupo De Delegados.").format(vigilante),
			title=_("Sem Delegação"),
		)
	grupos = frappe.get_all(
		"Grupo Delegados Item", filters={"delegacao": delegacao}, pluck="parent"
	)
	grupos = list(dict.fromkeys(grupos))  # de-dup, preserve order
	if not grupos:
		frappe.throw(
			_("A delegação <b>{0}</b> não pertence a nenhum Grupo De Delegados — "
			  "configure um Grupo antes de marcar esta ausência.").format(delegacao),
			title=_("Sem Grupo De Delegados"),
		)
	if len(grupos) > 1:
		frappe.throw(
			_("A delegação <b>{0}</b> pertence a mais do que um Grupo De Delegados "
			  "({1}) — seleccione um Grupo no filtro da página antes de marcar "
			  "esta ausência.").format(delegacao, ", ".join(grupos)),
			title=_("Grupo Ambíguo"),
		)
	return grupos[0]


@frappe.whitelist()
def marcar_ausencia_rapida(
	vigilante, data, periodo, tipo_de_ausencia, regime=None, turno=None,
	grupo_delegados=None, ausencia_row=None,
	subtipo_falta=None, tipo_justificacao=None, jutificativo=None,
	proxima_accao=None,
	vigilante_substituto=None, vigilante_a_dobrar=None, vigilante_a_meia_dobra=None,
	vigilante_a_adiantar=None, vigilante_a_horas_extras=None,
	motivo_atraso=None,
):
	"""
	Find-or-create the day's Ausencias sheet (one per periodo+data+grupo, same
	naming as Ausencias.autoname) and upsert one guard's absence row on it, saved
	as a DRAFT (never submitted here — Operações SIGOS/CCO has write but not
	submit on Ausencias; approval stays on the full form's workflow). Runs under
	the caller's own permissions (no ignore_permissions) so the doctype's normal
	role gate applies. Used by the Vigilantes de Hoje board's inline mark form.

	Reuses Ausencias.validate() in full (grupo fencing, duplicate/conflict checks,
	faltas calc, late-submission cutoff) by going through a plain doc.save() —
	this function does no business-rule enforcement of its own beyond resolving
	which sheet a row belongs to.
	"""
	if not grupo_delegados:
		grupo_delegados = _resolver_grupo_delegados(vigilante)

	nome = f"{periodo}-{data}-{grupo_delegados}"
	if frappe.db.exists("Ausencias", nome):
		existente_docstatus = frappe.db.get_value("Ausencias", nome, "docstatus")
		if existente_docstatus == 1:
			frappe.throw(
				_("A folha <b>{0}</b> já foi submetida — use o formulário Ausencias "
				  "para alterações a uma folha submetida.").format(nome),
				title=_("Folha Já Submetida"),
			)
		if existente_docstatus == 2:
			# Cancelled — amend it (same as the standard Frappe "Amend" flow) instead
			# of editing the cancelled doc directly, which check_docstatus_transition
			# rejects. copy_doc + amended_from makes Frappe name the new doc
			# "<nome>-1" and bypass our fixed-name autoname (see Ausencias.autoname).
			doc = frappe.copy_doc(frappe.get_doc("Ausencias", nome))
			doc.amended_from = nome
		else:
			doc = frappe.get_doc("Ausencias", nome)
	else:
		doc = frappe.new_doc("Ausencias")
		doc.data = data
		doc.periodo = periodo
		doc.grupo_delegados = grupo_delegados

	if motivo_atraso:
		doc.motivo_atraso = motivo_atraso

	linha = None
	if ausencia_row:
		linha = next((r for r in doc.tabela_ausencia if r.name == ausencia_row), None)
	if not linha:
		linha = next((r for r in doc.tabela_ausencia if r.vigilante == vigilante), None)
	if not linha:
		linha = doc.append("tabela_ausencia", {})

	linha.vigilante = vigilante
	if regime:
		linha.regime = regime
	if turno:
		linha.turno = turno
	linha.tipo_de_ausencia = tipo_de_ausencia
	linha.subtipo_falta = subtipo_falta
	linha.tipo_justificacao = tipo_justificacao
	linha.jutificativo = jutificativo
	linha.proxima_accao = proxima_accao

	for campo in _ACCAO_CAMPO.values():
		linha.set(campo, None)
	campo_accao = _ACCAO_CAMPO.get(proxima_accao)
	if campo_accao:
		valores = {
			"vigilante_substituto": vigilante_substituto,
			"vigilante_a_dobrar": vigilante_a_dobrar,
			"vigilante_a_meia_dobra": vigilante_a_meia_dobra,
			"vigilante_a_adiantar": vigilante_a_adiantar,
			"vigilante_a_horas_extras": vigilante_a_horas_extras,
		}
		linha.set(campo_accao, valores.get(campo_accao))

	doc.save()

	return {"doc": doc.name, "row": linha.name, "n_de_faltas": linha.n_de_faltas}


@frappe.whitelist()
def submeter_folhas_ausencias(docs):
	"""
	Bulk "submit" action for the Vigilantes de Hoje board: takes every distinct
	draft Ausencias sheet touched by what's currently on screen and closes each
	one out — a customer with no Workflow attached to Ausencias gets a straight
	docstatus submit(); a customer with one (Rascunho/Pendente/Aprovado, or any
	other shape — Workflow config is per-customer, not a code constant) gets the
	single available transition applied instead, mirroring Ausencias.js's own
	_tem_workflow/_cta_click detection. Never uses ignore_permissions — each doc
	goes through the normal submit/workflow permission check for the calling
	user, so a sheet they can't act on fails for that sheet alone, everything
	else in the batch still goes through.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	import json
	from frappe.model.workflow import apply_workflow, get_transitions

	if isinstance(docs, str):
		docs = json.loads(docs)

	tem_workflow = frappe.get_meta("Ausencias").has_field("workflow_state")

	submetidas, falhas = [], []
	for nome in dict.fromkeys(docs or []):  # de-dup, preserve order
		if not nome or not frappe.db.exists("Ausencias", nome):
			continue
		try:
			doc = frappe.get_doc("Ausencias", nome)
			if doc.docstatus != 0:
				continue  # already submitted/cancelled — nothing to do

			if tem_workflow:
				transicoes = get_transitions(doc)
				if not transicoes:
					falhas.append({"doc": nome, "razao": _("Sem ação de workflow disponível para si nesta folha.")})
					continue
				if len(transicoes) > 1:
					falhas.append({"doc": nome, "razao": _("Mais do que uma ação possível — use o formulário Ausencias.")})
					continue
				apply_workflow(doc, transicoes[0]["action"])
			else:
				doc.submit()
			submetidas.append(nome)
		except frappe.PermissionError:
			falhas.append({"doc": nome, "razao": _("Sem permissão para submeter esta folha.")})
		except Exception as e:
			falhas.append({"doc": nome, "razao": str(e)})

	return {"submetidas": submetidas, "falhas": falhas}


@frappe.whitelist()
def remover_marca_ausencia(ausencia_doc, ausencia_row):
	"""
	Undo one guard's mark from a draft Ausencias sheet (Vigilantes de Hoje's
	"Remover marca"). Deletes the whole sheet if that was its last row, rather
	than leaving an empty shell around. Submitted sheets are out of scope here —
	same boundary as marcar_ausencia_rapida (cancelling a submitted doc has wider
	consequences via on_cancel, left to the full Ausencias form).
	"""
	doc = frappe.get_doc("Ausencias", ausencia_doc)
	if doc.docstatus == 1:
		frappe.throw(
			_("A folha <b>{0}</b> já foi submetida — use o formulário Ausencias "
			  "para alterações a uma folha submetida.").format(ausencia_doc),
			title=_("Folha Já Submetida"),
		)

	antes = len(doc.tabela_ausencia)
	doc.tabela_ausencia = [r for r in doc.tabela_ausencia if r.name != ausencia_row]
	if len(doc.tabela_ausencia) == antes:
		frappe.throw(_("Linha de ausência não encontrada nesta folha."))

	if not doc.tabela_ausencia:
		doc.delete()
		return {"removido": True, "doc_apagado": True}

	doc.save()
	return {"removido": True, "doc_apagado": False}


@frappe.whitelist()
def get_vigilante_dash(vigilante):
	"""
	Mini-dash for the Vigilante form: faltas accumulated this month (same single
	source as payroll/report) + today's escala shift. Both indexed and cheap.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	from frappe.utils import getdate, nowdate
	from sigos.utils import calcular_faltas_vigilante

	hoje = getdate(nowdate())
	out = {"faltas_mes": calcular_faltas_vigilante(vigilante, hoje.replace(day=1), hoje)}

	turno = frappe.db.sql(
		"""
		SELECT te.turno, te.posto,
		       COALESCE(NULLIF(te.periodo, ''), t.periodo) AS periodo,
		       COALESCE(t.e_folga, 0) AS e_folga
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		LEFT JOIN `tabTurno` t ON t.name = te.turno
		WHERE e.estado = 'Activo' AND te.vigilante = %(v)s AND te.data = %(d)s
		LIMIT 1
		""",
		{"v": vigilante, "d": hoje},
		as_dict=True,
	)
	out["hoje"] = turno[0] if turno else None
	from sigos.utils import categorias_sem_escala
	out["sem_escala"] = frappe.db.get_value("Vigilante", vigilante, "categoria") in categorias_sem_escala()

	out["cobertura_coberto"] = frappe.db.get_value(
		"Cobertura De Posto",
		{"vigilante_coberto": vigilante, "estado": "Activa"},
		["name", "vigilante_cobridor"],
		as_dict=True,
	)
	return out


@frappe.whitelist()
def buscar_vigilantes_similares(nome, numero_documento=None, mecanografico=None, excluir=None):
	"""
	Duplicate hint for the Vigilante form: as RH/Ops type a name, surface any
	existing guard that looks like the same person — a mistyped re-entry
	("Dercio Anselmo" while "Dercio Anselmo Bobo" already exists) is the
	common failure mode this catches, not exact matches (the naming series
	means no unique-name constraint exists to lean on).

	Three independent signals, returned separately so the caller can weight them:
	- por_documento: EXACT numero_documento match — a strong signal (same
	  BI/Passport can't belong to two people), advisory only.
	- por_mecanografico: EXACT mecanografico match — the strongest signal,
	  it's the guard's permanent personnel number (1:1 with Employee via
	  sync.py). This one is ALSO enforced as a hard block on save, see
	  Vigilante._bloquear_mecanografico_duplicado in vigilante.py — this
	  lookup just lets the form warn before the user even hits save.
	- por_nome: fuzzy name match (token overlap + string similarity) — a
	  hint, not proof; common names can collide legitimately.

	Never blocks anything on its own — purely advisory, capped and cheap
	(SQL LIKE pre-filter on name tokens before any Python-side scoring).
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	import re
	import unicodedata
	from difflib import SequenceMatcher

	def normalizar(s):
		s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
		s = re.sub(r"[^a-zA-Z\s]", " ", s).lower()
		return re.sub(r"\s+", " ", s).strip()

	campos = ["name", "nome_completo", "status", "delegacao", "mecanografico"]
	excluir = excluir or "__novo__"

	por_documento = []
	if numero_documento:
		rows = frappe.get_all(
			"Vigilante",
			filters={"numero_documento": numero_documento, "name": ["!=", excluir]},
			fields=campos,
			limit=5,
		)
		por_documento = rows

	por_mecanografico = []
	if mecanografico:
		rows = frappe.get_all(
			"Vigilante",
			filters={"mecanografico": mecanografico, "name": ["!=", excluir]},
			fields=campos,
			limit=5,
		)
		por_mecanografico = rows

	nome_norm = normalizar(nome)
	tokens = [t for t in nome_norm.split() if len(t) >= 3]

	por_nome = []
	if tokens:
		conditions, values = [], {"excluir": excluir}
		for i, t in enumerate(tokens[:4]):
			conditions.append(f"nome_completo like %(t{i})s")
			values[f"t{i}"] = f"%{t}%"

		candidatos = frappe.db.sql(
			f"""
			select name, nome_completo, status, delegacao, mecanografico
			from `tabVigilante`
			where ({" or ".join(conditions)}) and name != %(excluir)s
			limit 200
			""",
			values,
			as_dict=True,
		)

		tokens_novo = set(tokens)
		for c in candidatos:
			nome_c = normalizar(c.nome_completo)
			if not nome_c:
				continue
			tokens_c = set(t for t in nome_c.split() if len(t) >= 3)
			overlap = tokens_novo & tokens_c
			score = SequenceMatcher(None, nome_norm, nome_c).ratio()
			if len(overlap) >= 2:
				score = max(score, 0.75)
			if score >= 0.6:
				c["score"] = round(score, 2)
				por_nome.append(c)

		por_nome.sort(key=lambda r: -r["score"])
		por_nome = por_nome[:5]

	return {"por_nome": por_nome, "por_documento": por_documento, "por_mecanografico": por_mecanografico}


def _contar_ligacoes(doctype, name):
	"""
	Read-only preview of what currently links to `name` — every OTHER doctype
	(including child tables) with a Link field pointing at `doctype`, counted.
	Reuses Frappe's own `get_link_fields`, the exact same field discovery
	`rename_doc(..., merge=True)` uses internally to know what to repoint, so
	this report matches reality. Only fieldtype "Link" is covered (not
	"Dynamic Link" — SIGOS itself never uses those against Vigilante/Employee;
	a stray core one, e.g. Contact/Address, would still be handled correctly
	by the merge itself, just wouldn't show up in this preview).
	"""
	from frappe.model.rename_doc import get_link_fields

	ligacoes = {}
	for lf in get_link_fields(doctype):
		if lf.get("issingle"):
			continue
		n = frappe.db.count(lf["parent"], {lf["fieldname"]: name})
		if n:
			ligacoes[f"{lf['parent']}.{lf['fieldname']}"] = n
	return ligacoes


@frappe.whitelist()
def fundir_vigilante_duplicado(duplicado, correto, confirmar=0):
	"""
	One-off cleanup for an accidental duplicate Vigilante confirmed AFTER the
	fact (buscar_vigilantes_similares above is the before-the-fact warning).
	A plain delete_doc() can't get through: Vigilante and its own Employee
	reference each other (funcionario / Employee.custom_vigilante), and ~15
	other SIGOS doctypes link to Vigilante while several more link to Employee
	(Salary Slip / Salary Structure Assignment included, on the core side).

	Instead of hand-rolling reassignment across every one of those, this uses
	Frappe's own document-merge machinery (frappe.rename_doc(..., merge=True)):
	it bulk-repoints EVERY Link field across the whole system — including
	child tables like Tabela De Escala De Vigilante — from `duplicado` to
	`correto`, then deletes `duplicado`. So a duplicate that already
	accumulated real escala/faltas/salary history doesn't lose it — that
	history lands on the correct record instead. Runs it twice: once for the
	two Vigilante docs, once for their two Employee docs (only if both/either
	have one — plenty of duplicates are still Pré-Admissão with no Employee
	yet, nothing to merge on that side).

	allow_rename=0 on Vigilante would normally block this — force=True is the
	documented bypass for exactly that flag, nothing else.

	System Manager / SIGOS Manager only. DRY RUN by default (confirmar=0):
	returns a report of the two records plus everything currently linked to
	the duplicate, without touching anything — read that first. Pass
	confirmar=1 to actually execute. Irreversible.
	"""
	frappe.only_for(("System Manager", "SIGOS Manager"))

	if duplicado == correto:
		frappe.throw(_("Duplicado e correto não podem ser o mesmo registo."))

	dup = frappe.get_doc("Vigilante", duplicado)
	cor = frappe.get_doc("Vigilante", correto)

	relatorio = {
		"duplicado": {
			"name": dup.name, "nome_completo": dup.nome_completo,
			"status": dup.status, "funcionario": dup.funcionario,
		},
		"correto": {
			"name": cor.name, "nome_completo": cor.nome_completo,
			"status": cor.status, "funcionario": cor.funcionario,
		},
		"vigilante_ligacoes": _contar_ligacoes("Vigilante", dup.name),
	}
	if dup.funcionario:
		relatorio["employee_ligacoes"] = _contar_ligacoes("Employee", dup.funcionario)

	if not int(confirmar):
		relatorio["dry_run"] = True
		return relatorio

	dup_funcionario, cor_funcionario = dup.funcionario, cor.funcionario

	# No ignore_permissions kwarg here — this Frappe build's rename_doc() doesn't
	# take one (older signature than the current version-15 tip). Not needed
	# anyway: the frappe.only_for check above already restricts this to
	# System Manager/SIGOS Manager, who hold write permission on both doctypes,
	# so rename_doc's own internal permission check passes on its own.
	# Vigilante first: repoints everything (Rotatividade, Participação, escala
	# rows, ..., AND Employee.custom_vigilante) from dup -> cor, then deletes dup.
	frappe.rename_doc("Vigilante", dup.name, cor.name, merge=True, force=True)

	if dup_funcionario and cor_funcionario and dup_funcionario != cor_funcionario:
		# Both had an Employee — consolidate onto the correct one (payroll/leave
		# history included), then delete the duplicate's.
		frappe.rename_doc("Employee", dup_funcionario, cor_funcionario, merge=True, force=True)
	elif dup_funcionario and not cor_funcionario:
		# Only the duplicate got as far as having an Employee — adopt it onto the
		# correct Vigilante rather than orphaning/losing it.
		frappe.db.set_value("Employee", dup_funcionario, "custom_vigilante", cor.name, update_modified=False)
		frappe.db.set_value("Vigilante", cor.name, "funcionario", dup_funcionario, update_modified=False)

	frappe.db.commit()

	from sigos.timeline import registar
	registar(cor.name, _("Vigilante duplicado <b>{0}</b> fundido neste registo (dados associados transferidos) e removido.").format(dup.name))

	relatorio["executado"] = True
	return relatorio


@frappe.whitelist()
def listar_vigilantes_duplicados_exatos():
	"""
	Cheap, indexed group-by scan for EXACT duplicate signals across the whole
	Vigilante table — mecanografico or numero_documento shared by 2+ records.
	Feeds the "Duplicados De Vigilante" page's auto-detected list, so RH/ops
	don't have to already know the record names before using
	fundir_vigilante_duplicado. Deliberately does NOT do a fuzzy near-duplicate
	name scan here (that's O(n^2) over the whole table) — the form's live hint
	(buscar_vigilantes_similares) already catches those going forward; this is
	only about cheaply surfacing EXISTING exact-match duplicates.
	"""
	frappe.only_for(("System Manager", "SIGOS Manager"))
	campos = ["name", "nome_completo", "status", "delegacao", "mecanografico", "numero_documento"]

	grupos = []
	for campo in ("mecanografico", "numero_documento"):
		valores = frappe.db.sql(
			f"""
			select `{campo}` as valor, count(*) as n
			from `tabVigilante`
			where `{campo}` is not null and `{campo}` != ''
			group by `{campo}`
			having count(*) > 1
			""",
			as_dict=True,
		)
		for v in valores:
			membros = frappe.get_all(
				"Vigilante", filters={campo: v.valor}, fields=campos, order_by="creation asc"
			)
			grupos.append({"tipo": campo, "valor": v.valor, "membros": membros})

	return grupos


@frappe.whitelist()
def get_contexto_faltas(data, linhas):
	"""
	Falta context for the Ausencias deck cards, in one batch call.
	linhas = JSON list of {vigilante, regime, turno}. Returns a map
	vigilante -> {base, efetivo, dedup, faltas_mes}:
	- base    = Regime Turno Item weight for the (regime, turno)
	- efetivo = weight after the escala-aware consecutive de-dup
	- faltas_mes = SUBMITTED faltas accumulated this month up to `data`
	  (same source as the Cumulativo de Faltas report and payroll).
	"""
	frappe.only_for(PAPEIS_INTERNOS + ("RH Normal",))
	import json
	from frappe.utils import getdate
	from sigos.utils import calcular_n_faltas, calcular_n_faltas_efetivo, calcular_faltas_vigilante

	if isinstance(linhas, str):
		linhas = json.loads(linhas)
	d = getdate(data)
	inicio_mes = d.replace(day=1)

	out = {}
	for l in linhas or []:
		vig = l.get("vigilante")
		if not vig or vig in out:
			continue
		base = calcular_n_faltas(l.get("regime"), l.get("turno"))
		efetivo = calcular_n_faltas_efetivo(vig, l.get("regime"), l.get("turno"), d)
		out[vig] = {
			"base": base,
			"efetivo": efetivo,
			"dedup": efetivo < base,
			"faltas_mes": calcular_faltas_vigilante(vig, inicio_mes, d),
		}
	return out


@frappe.whitelist()
def get_vigilantes(from_date=None, to_date=None, status=None, delegacao=None, projecto=None):
	"""
	Fetch Vigilante records with optional filters.
	- from_date / to_date: filter by data_admissao
	- status: exact match
	- delegacao: exact match
	- projecto: exact match
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	filters = {}

	if from_date and to_date:
		filters["data_admissao"] = ["between", [from_date, to_date]]
	elif from_date:
		filters["data_admissao"] = [">=", from_date]
	elif to_date:
		filters["data_admissao"] = ["<=", to_date]

	if status:
		filters["status"] = status
	if delegacao:
		filters["delegacao"] = delegacao
	if projecto:
		filters["projecto"] = projecto

	return frappe.get_all(
		"Vigilante",
		filters=filters,
		fields=[
			"name as docname",
			"nome_completo",
			"mecanografico",
			"status",
			"categoria",
			"regime_do_vigilante",
			"tipo_de_vigilante",
			"delegacao",
			"posto_de_vigilancia",
			"tipo_de_posto",
			"cliente",
			"projecto",
			"nome_do_projecto",
			"data_admissao",
			"motivo_de_admissao",
			"empresa",
			"sexo",
			"data_de_nascimento",
			"idade",
			"contacto",
			"residencia",
			"dependentes",
			"codename",
			"documento",
			"anexar_documento",
			"funcionario",
			"owner",
			"creation",
			"modified"
		],
		order_by="data_admissao desc, creation desc"
	)


@frappe.whitelist()
def get_ausencias(from_date=None, to_date=None, delegacao=None, periodo=None, limit=500):
	"""
	Return absence rows with full summaries (total, justificadas, por_tipo, top_vigilantes).
	rows: limited by the `limit` parameter.
	summaries: computed over the full unfiltered dataset.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	conditions = ["a.docstatus < 2"]
	params = {"limit": int(limit)}

	if from_date and to_date:
		conditions.append("a.data between %(from_date)s and %(to_date)s")
		params.update({"from_date": from_date, "to_date": to_date})
	elif from_date:
		conditions.append("a.data >= %(from_date)s")
		params["from_date"] = from_date
	elif to_date:
		conditions.append("a.data <= %(to_date)s")
		params["to_date"] = to_date

	if delegacao:
		conditions.append("ta.delegacao = %(delegacao)s")
		params["delegacao"] = delegacao

	if periodo:
		conditions.append("a.periodo = %(periodo)s")
		params["periodo"] = periodo

	where_sql = " and ".join(conditions)

	# Raw rows (limited)
	rows = frappe.db.sql(
		f"""
		select
			a.name              as docname_parent,
			a.data              as data,
			a.periodo           as periodo,
			ta.name             as rowname,
			ta.vigilante        as vigilante,
			ta.nome_do_vigilante as nome_do_vigilante,
			ta.mecanografico    as mecanografico,
			ta.tipo_de_ausencia as tipo_de_ausencia,
			ta.turno            as turno,
			ta.posto            as posto,
			ta.delegacao        as delegacao,
			ta.jutificativo     as jutificativo,
			ta.data_justificativo as data_justificativo
		from `tabTabela Ausencia` ta
		join `tabAusencias` a on ta.parent = a.name
		where {where_sql}
		order by a.data desc, ta.modified desc
		limit %(limit)s
		""",
		params,
		as_dict=True
	)

	base_params = dict(params)

	# Total count
	total_registos = frappe.db.sql(
		f"""
		select count(1) as c
		from `tabTabela Ausencia` ta
		join `tabAusencias` a on ta.parent = a.name
		where {where_sql}
		""",
		base_params,
		as_dict=True
	)[0]["c"] or 0

	# Justificadas vs sem justificativo
	just_row = frappe.db.sql(
		f"""
		select
			sum(case when ta.jutificativo is not null or ta.data_justificativo is not null then 1 else 0 end) as justificadas,
			sum(case when ta.jutificativo is null and ta.data_justificativo is null then 1 else 0 end) as sem_justificativo
		from `tabTabela Ausencia` ta
		join `tabAusencias` a on ta.parent = a.name
		where {where_sql}
		""",
		base_params,
		as_dict=True
	)[0] or {"justificadas": 0, "sem_justificativo": 0}

	# Por tipo
	por_tipo_rows = frappe.db.sql(
		f"""
		select coalesce(ta.tipo_de_ausencia, '—') as tipo, count(1) as c
		from `tabTabela Ausencia` ta
		join `tabAusencias` a on ta.parent = a.name
		where {where_sql}
		group by coalesce(ta.tipo_de_ausencia, '—')
		""",
		base_params,
		as_dict=True
	)
	por_tipo = {r["tipo"]: r["c"] for r in por_tipo_rows}

	# Top vigilantes
	top_vigilantes = frappe.db.sql(
		f"""
		select
			coalesce(ta.vigilante, ta.nome_do_vigilante, '—') as vigilante_key,
			max(ta.nome_do_vigilante) as nome,
			count(1) as ocorrencias
		from `tabTabela Ausencia` ta
		join `tabAusencias` a on ta.parent = a.name
		where {where_sql}
		group by coalesce(ta.vigilante, ta.nome_do_vigilante, '—')
		order by ocorrencias desc
		limit 10
		""",
		base_params,
		as_dict=True
	)

	return {
		"rows": rows,
		"summary": {
			"total_registos": total_registos,
			"ocorrencias_total": total_registos,
			"justificadas": just_row.get("justificadas", 0) or 0,
			"sem_justificativo": just_row.get("sem_justificativo", 0) or 0,
			"por_tipo": por_tipo,
		},
		"top_vigilantes": top_vigilantes,
	}


@frappe.whitelist()
def get_vigilantes_sem_posto(delegacao=None):
	"""
	Return assignable vigilantes (admitted, active without posto, or in Reserva) that:
	  - have no posto assigned
	  - have a linked Employee (funcionario is set)
	Reserva guards are the prime candidates here — the reserve pool is what you deploy.
	Used by the Atribuir Vigilantes dialog on Posto De Vigilancia.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	filters = {
		"status":              ["in", ["Pre-Adimissão", "Activo", "Reserva"]],
		"posto_de_vigilancia": ["is", "not set"],
		"funcionario":         ["is", "set"],
	}
	if delegacao:
		filters["delegacao"] = delegacao

	return frappe.get_all(
		"Vigilante",
		filters=filters,
		fields=["name", "nome_completo", "status", "categoria", "regime_do_vigilante", "delegacao"],
		order_by="nome_completo",
		limit_page_length=500,
	)


@frappe.whitelist()
def get_vigilantes_do_projecto(project):
	"""
	Every Activo vigilante currently posted on this project (any posto whose
	Project matches) — the eligible pool for the Project's "Gerir Subsídios"
	matrix (who can be granted which subsídio). Reserva/Inactivo/Demitido guards
	have no posto on the project any more, so they're naturally excluded —
	nothing to prune separately.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	if not project:
		return []

	postos = frappe.get_all("Posto De Vigilancia", filters={"project": project}, pluck="name")
	if not postos:
		return []

	return frappe.get_all(
		"Vigilante",
		filters={"posto_de_vigilancia": ["in", postos], "status": "Activo"},
		fields=["name", "nome_completo", "posto_de_vigilancia", "categoria", "regime_do_vigilante"],
		order_by="nome_completo asc",
		limit_page_length=0,
	)


@frappe.whitelist()
def get_project_subsidio_matrix(project):
	"""
	Everything the "Gerir Subsídios" matrix modal needs in one call: the
	project's subsídio components (component + amount, as configured in
	Project.custom_subsidios), every Activo vigilante on the project, the
	current applicability matrix (as "vigilante::salary_component" keys) so the
	modal can pre-check the right cells, and any per-vigilante valor overrides
	(same keys, only for cells that don't use the component's default rate) so
	the modal can pre-fill those too.
	"""
	if not project:
		frappe.throw(_("Projecto obrigatório."))
	if not frappe.has_permission("Project", "read", project):
		frappe.throw(_("Sem permissão para consultar este Projecto."), frappe.PermissionError)

	componentes = frappe.get_all(
		"Project Subsidio Item",
		filters={"parent": project, "parenttype": "Project", "parentfield": "custom_subsidios"},
		fields=["salary_component", "amount"],
		order_by="idx asc",
	)
	vigilantes = get_vigilantes_do_projecto(project)
	aplicacoes = frappe.get_all(
		"Project Subsidio Aplicacao",
		filters={"project": project},
		fields=["vigilante", "salary_component", "valor_override"],
	)

	return {
		"componentes": componentes,
		"vigilantes": vigilantes,
		"aplicacoes": [f"{a.vigilante}::{a.salary_component}" for a in aplicacoes],
		"overrides": {
			f"{a.vigilante}::{a.salary_component}": a.valor_override
			for a in aplicacoes if a.valor_override
		},
	}


@frappe.whitelist()
def salvar_project_subsidio_matrix(project, pares, overrides=None):
	"""
	Full-replace save for the "Gerir Subsídios" matrix: `pares` is the
	JSON-encoded list of "vigilante::salary_component" keys that should be ON —
	everything else for this project is OFF. One atomic delete + bulk-insert per
	save, so there's never a diffing step to get wrong; the matrix simply always
	matches whatever was checked in the modal. `overrides` is an optional
	JSON-encoded {"vigilante::salary_component": valor} dict for the (usually
	few) cells where this vigilante's amount deviates from the component's
	project-wide default rate — see salary_slip_hooks._componentes_aplicaveis,
	which is what actually reads valor_override back out at payroll time.
	"""
	import json as _json

	if not project:
		frappe.throw(_("Projecto obrigatório."))
	if not frappe.has_permission("Project", "write", project):
		frappe.throw(_("Sem permissão para gerir os subsídios deste Projecto."), frappe.PermissionError)

	if isinstance(pares, str):
		pares = _json.loads(pares) if pares else []
	if isinstance(overrides, str):
		overrides = _json.loads(overrides) if overrides else {}
	overrides = overrides or {}

	vistos = set()
	rows = []
	agora = frappe.utils.now()
	for par in pares or []:
		if "::" not in par:
			continue
		vigilante, salary_component = par.split("::", 1)
		if not vigilante or not salary_component:
			continue
		chave = (vigilante, salary_component)
		if chave in vistos:
			continue
		vistos.add(chave)
		rows.append([
			# 0 means "no override" (bulk_insert writes a real column value, never
			# NULL, for a Currency field) — an explicit zero-out is redundant with
			# simply leaving the cell unchecked (that already means "receives
			# nothing"), so collapsing blank/0 together here loses nothing real.
			frappe.generate_hash(length=10), project, salary_component, vigilante,
			frappe.utils.flt(overrides.get(par)),
			frappe.session.user, frappe.session.user, agora, agora,
		])

	frappe.db.delete("Project Subsidio Aplicacao", {"project": project})
	if rows:
		frappe.db.bulk_insert(
			"Project Subsidio Aplicacao",
			fields=[
				"name", "project", "salary_component", "vigilante", "valor_override",
				"owner", "modified_by", "creation", "modified",
			],
			values=rows,
		)

	frappe.msgprint(
		_("Matriz de subsídios actualizada — {0} atribuição(ões).").format(len(rows)),
		alert=True, indicator="green",
	)
	return len(rows)


@frappe.whitelist()
def atribuir_vigilantes_ao_posto(posto, vigilantes, regime=None):
	"""
	Assign unassigned admitted vigilantes to a posto.
	Validates posto state, capacity, and employee link.
	Saves via vig.save() so all Vigilante validations fire.
	"""
	frappe.only_for(PAPEIS_OPERACOES)
	import json
	if isinstance(vigilantes, str):
		vigilantes = json.loads(vigilantes)
	if not vigilantes:
		return {"atribuidos": 0, "erros": []}

	posto_doc = frappe.get_doc("Posto De Vigilancia", posto)

	if posto_doc.estado != "Activo":
		frappe.throw(
			_("O posto <b>{0}</b> deve estar <b>Activo</b> para receber vigilantes.").format(posto),
			title=_("Posto Inactivo"),
		)

	max_vagas = posto_doc.numero_de_vagas or 0
	if max_vagas:
		atual = frappe.db.count(
			"Vigilante",
			{"posto_de_vigilancia": posto, "status": ["in", ["Pre-Adimissão", "Activo"]]},
		)
		livres = max_vagas - atual
		if len(vigilantes) > livres:
			frappe.throw(
				_("Capacidade excedida: <b>{0}</b> vaga(s) livre(s), tentou adicionar <b>{1}</b>.").format(
					livres, len(vigilantes)
				),
				title=_("Capacidade do Posto"),
			)

	nome_proj = (
		frappe.db.get_value("Project", posto_doc.project, "project_name")
		if posto_doc.project else None
	)

	atribuidos = 0
	erros = []

	for v in vigilantes:
		try:
			vig = frappe.get_doc("Vigilante", v)

			if vig.posto_de_vigilancia:
				erros.append(
					_("{0} já está no posto {1} — ignorado.").format(vig.nome_completo, vig.posto_de_vigilancia)
				)
				continue

			if not vig.funcionario:
				erros.append(
					_("{0} sem Funcionário associado — use Admitir (RH) primeiro.").format(vig.nome_completo)
				)
				continue

			vig.posto_de_vigilancia = posto
			vig.tipo_de_posto       = posto_doc.tipo_de_posto
			vig.cliente             = posto_doc.cliente
			vig.projecto            = posto_doc.project
			vig.nome_do_projecto    = nome_proj
			if regime:
				vig.regime_do_vigilante = regime

			vig.save(ignore_permissions=True)
			atribuidos += 1

		except frappe.ValidationError as e:
			erros.append(f"{vig.nome_completo}: {e}")
		except Exception as e:
			frappe.log_error(f"atribuir_vigilantes: {posto}/{v}: {e}", "SIGOS")
			erros.append(f"{v}: erro interno.")

	return {"atribuidos": atribuidos, "erros": erros}


@frappe.whitelist()
def preencher_vaga(vaga_name, vigilante):
	"""
	Deploy a Reserva guard directly onto an open Vaga De Posto's exact slot (Vigilantes
	de Hoje "Preencher" action). Setting posto/regime + the vacated turno_inicial and
	saving is enough — Vigilante._migrar_escala_se_mudou cascades into
	migrar_escala_vigilante -> _adicionar_vigilante_a_escala -> fechar_vaga on its own
	(same "escala follows the guard" keystone every other posto/regime change uses), so
	the vaga closes and vigilante_preenchido/data_preenchimento stamp themselves. Posto
	capacity/state are already enforced by Vigilante.validate() — not duplicated here.
	"""
	frappe.only_for(PAPEIS_OPERACOES)
	vaga = frappe.get_doc("Vaga De Posto", vaga_name)
	if vaga.estado != "Aberta":
		frappe.throw(
			_("Esta vaga já não está <b>Aberta</b> (estado actual: <b>{0}</b>).").format(vaga.estado),
			title=_("Vaga Indisponível"),
		)

	vig = frappe.get_doc("Vigilante", vigilante)
	if vig.status != "Reserva":
		frappe.throw(
			_("{0} não está em <b>Reserva</b> (estado actual: <b>{1}</b>).").format(
				vig.nome_completo, vig.status
			),
			title=_("Vigilante Indisponível"),
		)
	if not vig.funcionario:
		frappe.throw(
			_("{0} não tem Funcionário associado — use Admitir (RH) primeiro.").format(vig.nome_completo),
			title=_("Funcionário em Falta"),
		)

	posto_doc = frappe.get_doc("Posto De Vigilancia", vaga.posto_de_vigilancia)
	nome_proj = (
		frappe.db.get_value("Project", posto_doc.project, "project_name")
		if posto_doc.project else None
	)

	vig.posto_de_vigilancia = vaga.posto_de_vigilancia
	vig.regime_do_vigilante = vaga.regime
	vig.tipo_de_posto       = posto_doc.tipo_de_posto
	vig.cliente             = posto_doc.cliente
	vig.projecto            = posto_doc.project
	vig.nome_do_projecto    = nome_proj
	vig.flags.turno_inicial_preferido = vaga.turno
	vig.save(ignore_permissions=True)

	return {"vigilante": vig.name, "posto": vaga.posto_de_vigilancia, "turno": vaga.turno}


@frappe.whitelist()
def destacar_cobridor(vigilante_coberto, tipo_cobertura, vigilante_cobridor):
	"""
	Create AND deploy a Cobertura De Posto in one call (Vigilantes de Hoje "Destacar
	Cobridor" action) — today Cobertura only ever gets created automatically from a
	Pedido De Licença/Processo Disciplinar approval (see those doctypes'
	_criar_cobertura_se_necessario); a guard marked Licença/Suspensão directly on the
	board has no Cobertura yet, so this covers that gap the same way, then reuses the
	doctype's own whitelisted atribuir_cobridor (validates estado, calls
	escala_do_vigilante.deployar_cobridor) instead of duplicating its logic.
	"""
	frappe.only_for(PAPEIS_OPERACOES)
	existente = frappe.db.exists(
		"Cobertura De Posto",
		{"vigilante_coberto": vigilante_coberto, "estado": ["in", ["Por Atribuir", "Activa"]]},
	)
	if existente:
		frappe.throw(
			_("Já existe uma Cobertura De Posto <b>{0}</b> em curso para este vigilante.").format(existente),
			title=_("Cobertura Já Existe"),
		)

	cob = frappe.get_doc({
		"doctype": "Cobertura De Posto",
		"vigilante_coberto": vigilante_coberto,
		"tipo_cobertura": tipo_cobertura,
		"estado": "Por Atribuir",
	})
	cob.insert(ignore_permissions=True)
	cob.atribuir_cobridor(vigilante_cobridor)

	return {"cobertura": cob.name}


@frappe.whitelist()
def get_escala_preview_posto(posto, dias=7):
	"""
	Return a 7-day schedule preview for every Escala at a posto.
	Used by the Ver Escala dialog on Posto De Vigilancia.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	from frappe.utils import today, add_days, getdate

	hoje = getdate(today())
	fim  = add_days(hoje, int(dias) - 1)

	escalas = frappe.get_all(
		"Escala Do Vigilante",
		filters={"posto_de_vigilancia": posto},
		fields=["name", "estado", "regime_do_vigilante", "gerado_ate", "data_de_inicio"],
		order_by="FIELD(estado,'Activo','Rascunho','Arquivado'), name",
	)

	result = []
	for esc in escalas:
		# Day-by-day rows for the window
		rows = frappe.get_all(
			"Tabela De Escala De Vigilante",
			filters={
				"parent": esc.name,
				"data":   ["between", [str(hoje), str(fim)]],
			},
			fields=["vigilante", "data", "turno", "periodo", "override"],
			order_by="data, vigilante",
		)

		# Guard list (ordered)
		guards_raw = frappe.get_all(
			"Tab Vigilante Do Posto",
			filters={"parent": esc.name},
			fields=["vigilante"],
			order_by="idx",
		)

		# Vigilante names
		all_vigs = list({r.vigilante for r in rows} | {g.vigilante for g in guards_raw})
		vig_map = {}
		if all_vigs:
			for v in frappe.get_all(
				"Vigilante",
				filters={"name": ["in", all_vigs]},
				fields=["name", "nome_completo"],
			):
				vig_map[v.name] = v.nome_completo

		# Index rows by (vigilante, date)
		by_vd = {}
		for r in rows:
			by_vd[(r.vigilante, str(r.data))] = {
				"turno":    r.turno,
				"periodo":  r.periodo or "",
				"override": r.override,
			}

		days = [str(add_days(hoje, i)) for i in range(int(dias))]

		result.append({
			"name":       esc.name,
			"estado":     esc.estado,
			"regime":     esc.regime_do_vigilante,
			"gerado_ate": str(esc.gerado_ate) if esc.gerado_ate else None,
			"days":       days,
			"guards": [
				{
					"name": g.vigilante,
					"nome": vig_map.get(g.vigilante, g.vigilante),
					"dias": [by_vd.get((g.vigilante, d)) for d in days],
				}
				for g in guards_raw
			],
		})

	return result


@frappe.whitelist()
def has_active_workflow(doctype):
	"""Whether an ACTIVE Workflow currently governs doctype — unlike checking for
	the workflow_state field client-side, this doesn't false-positive once a
	Workflow has been disabled (Frappe never removes the field just for that)."""
	frappe.only_for(PAPEIS_INTERNOS)
	from frappe.model.workflow import get_workflow_name
	return bool(get_workflow_name(doctype))


@frappe.whitelist()
def sugerir_periodo_folha(ano, mes):
	"""Thin wrapper over sigos.utils.resolver_periodo_folha for the Payroll Entry
	client-side date suggestion (see public/js/payroll_entry.js) — a proposal
	the user can still freely edit, never a forced server-side rewrite."""
	frappe.only_for(PAPEIS_INTERNOS)
	from frappe.utils import cint
	from sigos.utils import resolver_periodo_folha
	inicio, fim = resolver_periodo_folha(cint(mes), cint(ano))
	return {"data_de_inicio": inicio, "data_de_fim": fim}


@frappe.whitelist()
def resumo_aplicado_rotatividade(name):
	"""
	Reconstruct the 'what changed' breakdown for an ALREADY-APPLIED Rotatividade,
	from ITS OWN stored values — never from the vigilante's current live state,
	which by now already reflects the change (a fresh dry-run would diff the new
	state against itself and show nothing). Mirrors on_submit's exact rules for
	which operações produce which changes (Posto/Contrato/Cliente/Regime/Estado),
	instead of special-casing only Demissão — every operação gets a real resumo,
	same output shape as preview_rotatividade so the client can render both with
	the same renderer. Escala/ocupação are deliberately omitted: those reflect
	CURRENT state, which may have moved on since via later rotations, so replaying
	them here would risk showing something that never actually happened.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	out = {
		"vigilante": None, "nome": None, "operacao": None,
		"mudancas": [], "escala": None, "ocupacao": [], "substituto": None,
		"demite": False, "avisos": [],
	}
	doc = frappe.get_doc("Rotatividade", name)
	out["vigilante"] = doc.vigilante
	out["nome"] = frappe.db.get_value("Vigilante", doc.vigilante, "nome_completo") or doc.vigilante

	op = None
	if doc.abreviatura_op and frappe.db.exists("Operacao De Rotatividade", doc.abreviatura_op):
		op = frappe.get_doc("Operacao De Rotatividade", doc.abreviatura_op)
		out["operacao"] = op.operacao

	cur_posto, cur_regime = doc.antigo_posto, doc.regime
	# The wizard only ever writes novo_posto/novo_regime when the chosen operação
	# actually has muda_posto/muda_regime — so trust the stored value directly
	# rather than re-checking op.muda_posto here too. That re-check would silently
	# under-report a real, already-applied change if the operação record was since
	# deleted (renamed/disabled ones are unaffected — they still exist to check).
	new_posto = doc.novo_posto or cur_posto
	new_regime = doc.novo_regime or cur_regime

	demite = bool(op and op.demite) or doc.motivo == "Demissão"
	reserva = bool(op and op.get("enviar_reserva")) and not demite
	out["demite"] = demite

	def _nome_posto(p):
		return frappe.db.get_value("Posto De Vigilancia", p, "nome_do_posto") or p if p else None

	if new_posto != cur_posto:
		out["mudancas"].append({"campo": "Posto", "de": _nome_posto(cur_posto), "para": _nome_posto(new_posto)})
		old_proj = frappe.db.get_value("Posto De Vigilancia", cur_posto, "project") if cur_posto else None
		new_proj = frappe.db.get_value("Posto De Vigilancia", new_posto, "project") if new_posto else None
		if old_proj != new_proj:
			old_cust = frappe.db.get_value("Project", old_proj, "customer") if old_proj else None
			new_cust = frappe.db.get_value("Project", new_proj, "customer") if new_proj else None
			out["mudancas"].append({"campo": "Contrato", "de": old_proj or "—", "para": new_proj or "—"})
			if old_cust != new_cust:
				out["mudancas"].append({"campo": "Cliente", "de": old_cust or "—", "para": new_cust or "—"})
	if new_regime != cur_regime:
		out["mudancas"].append({"campo": "Regime", "de": cur_regime, "para": new_regime})
	if demite:
		out["mudancas"].append({"campo": "Estado", "de": "Activo", "para": "Demitido"})
	elif reserva:
		out["mudancas"].append({"campo": "Estado", "de": "Activo", "para": "Reserva"})
		if cur_posto:
			out["mudancas"].append({"campo": "Posto", "de": _nome_posto(cur_posto), "para": "— (saiu do posto)"})

	if op and op.requer_substituto and doc.novo_vigilante:
		out["substituto"] = {
			"vigilante": doc.novo_vigilante,
			"nome": frappe.db.get_value("Vigilante", doc.novo_vigilante, "nome_completo") or doc.novo_vigilante,
			"assume_posto": _nome_posto(cur_posto),
		}

	return out


@frappe.whitelist()
def preview_rotatividade(vigilante, abreviatura_op=None, novo_posto=None, novo_regime=None,
                         nova_categoria=None, novo_vigilante=None, motivo=None, data=None,
                         motivo_3meses=None):
	"""
	Dry-run a Rotatividade: compute every cascade WITHOUT saving anything, so the
	wizard can show what will happen before commit. Shares the operation-flag and
	escala-pair logic with the on_submit executor, so preview and execution agree.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	from sigos.security_ops.doctype.escala_do_vigilante.escala_do_vigilante import _escala_do_par

	out = {
		"vigilante": vigilante, "nome": None, "operacao": None,
		"mudancas": [], "escala": None, "ocupacao": [], "substituto": None,
		"demite": False, "avisos": [],
	}
	if not vigilante:
		return out

	vig = frappe.get_doc("Vigilante", vigilante)
	out["nome"] = vig.nome_completo or vigilante

	op = None
	if abreviatura_op and frappe.db.exists("Operacao De Rotatividade", abreviatura_op):
		op = frappe.get_doc("Operacao De Rotatividade", abreviatura_op)
		out["operacao"] = op.operacao

	cur_posto, cur_regime, cur_categoria = vig.posto_de_vigilancia, vig.regime_do_vigilante, vig.categoria
	new_posto, new_regime = cur_posto, cur_regime
	if op and op.muda_posto and novo_posto:
		new_posto = novo_posto
	if op and op.muda_regime and novo_regime:
		new_regime = novo_regime

	demite = bool(op and op.demite) or motivo == "Demissão"
	reserva = bool(op and op.get("enviar_reserva")) and not demite
	out["demite"] = demite

	def _nome_posto(p):
		return frappe.db.get_value("Posto De Vigilancia", p, "nome_do_posto") or p if p else None

	# ── Changes ──
	if new_posto != cur_posto:
		out["mudancas"].append({"campo": "Posto", "de": _nome_posto(cur_posto), "para": _nome_posto(new_posto)})
		# Contract (project) + customer follow the posto — flag cross-contract moves
		old_proj = frappe.db.get_value("Posto De Vigilancia", cur_posto, "project") if cur_posto else None
		new_proj = frappe.db.get_value("Posto De Vigilancia", new_posto, "project") if new_posto else None
		if old_proj != new_proj:
			old_cust = frappe.db.get_value("Project", old_proj, "customer") if old_proj else None
			new_cust = frappe.db.get_value("Project", new_proj, "customer") if new_proj else None
			out["mudancas"].append({"campo": "Contrato", "de": old_proj or "—", "para": new_proj or "—"})
			if old_cust != new_cust:
				out["mudancas"].append({"campo": "Cliente", "de": old_cust or "—", "para": new_cust or "—"})
			out["avisos"].append(
				"Transferência entre contratos ({0} → {1}) — exige justificação.".format(old_proj or "—", new_proj or "—")
			)
	if new_regime != cur_regime:
		out["mudancas"].append({"campo": "Regime", "de": cur_regime, "para": new_regime})
	if demite:
		out["mudancas"].append({"campo": "Estado", "de": vig.status, "para": "Demitido"})
	elif reserva:
		out["mudancas"].append({"campo": "Estado", "de": vig.status, "para": "Reserva"})
		if cur_posto:
			out["mudancas"].append({"campo": "Posto", "de": _nome_posto(cur_posto), "para": "— (sai do posto)"})

	# ── Escala migration ──
	old_pair = (cur_posto, cur_regime)
	# demissão and reserva both pull the guard out of any escala (no destination)
	dest_posto, dest_regime = (None, None) if (demite or reserva) else (new_posto, new_regime)
	if old_pair != (dest_posto, dest_regime):
		sai = _escala_do_par(cur_posto, cur_regime)
		if sai and not frappe.db.exists("Tab Vigilante Do Posto", {"parent": sai, "vigilante": vigilante}):
			sai = None
		entra, entra_criada = None, False
		if dest_posto and dest_regime:
			entra = _escala_do_par(dest_posto, dest_regime)
			entra_criada = entra is None
		out["escala"] = {"sai": sai, "entra": entra, "entra_criada": entra_criada}

	# ── Occupation deltas ──
	deltas = {}
	def _d(p, n):
		if p:
			deltas[p] = deltas.get(p, 0) + n
	if demite or new_posto != cur_posto:
		_d(cur_posto, -1)
	if not demite and new_posto != cur_posto:
		_d(new_posto, +1)
	if op and op.requer_substituto and novo_vigilante and cur_posto:
		sub_cur = frappe.db.get_value("Vigilante", novo_vigilante, "posto_de_vigilancia")
		_d(sub_cur, -1)
		_d(cur_posto, +1)
	for p, dlt in deltas.items():
		if dlt == 0:
			continue
		atual = frappe.db.count("Vigilante", {"posto_de_vigilancia": p, "status": "Activo"})
		out["ocupacao"].append({"posto": _nome_posto(p), "de": atual, "para": atual + dlt})

	# ── Substituto (must already match the guard's categoria) ──
	if op and op.requer_substituto and novo_vigilante and cur_posto:
		sub_cat = frappe.db.get_value("Vigilante", novo_vigilante, "categoria")
		out["substituto"] = {
			"vigilante": novo_vigilante,
			"nome": frappe.db.get_value("Vigilante", novo_vigilante, "nome_completo") or novo_vigilante,
			"assume_posto": _nome_posto(cur_posto),
		}
		if cur_categoria and sub_cat and sub_cat != cur_categoria:
			out["avisos"].append(
				"O substituto tem categoria {0}, mas a vaga exige {1} — faça primeiro uma Troca De Categoria.".format(sub_cat, cur_categoria)
			)

	# ── Warnings ──
	if new_posto and new_posto != cur_posto:
		max_vagas = frappe.db.get_value("Posto De Vigilancia", new_posto, "numero_de_vagas") or 0
		if max_vagas:
			atual = frappe.db.count("Vigilante", {"posto_de_vigilancia": new_posto, "status": "Activo"})
			if atual >= max_vagas:
				out["avisos"].append("O posto de destino já está no limite ({0}/{1}).".format(atual, max_vagas))
	if op and op.requer_substituto and novo_vigilante:
		cat_vig = vig.categoria
		cat_sub = frappe.db.get_value("Vigilante", novo_vigilante, "categoria")
		if cat_vig and cat_sub and cat_vig != cat_sub:
			out["avisos"].append("Categorias diferentes ({0} vs {1}) — faça primeiro uma Troca De Categoria.".format(cat_vig, cat_sub))
	from sigos.security_ops.doctype.rotatividade.rotatividade import regra_3meses_info
	info = regra_3meses_info(vigilante, op)
	if info["aplica"] and not motivo_3meses:
		out["avisos"].append(
			"Vigilante ainda não completou {0} dias desde a última rotatividade/admissão — "
			"exige justificação ({1} dia(s) em falta).".format(info["dias_minimos"], info["dias_restantes"])
		)

	return out


@frappe.whitelist()
def rotatividade_regra_3meses(vigilante, abreviatura_op=None):
	"""Whether the wizard's 'Justificação (Antes do Prazo Mínimo)' field is actually
	needed for this vigilante + operação — lets the Mudanças step show it only when
	it applies, instead of unconditionally next to the always-required Justificação
	da Rotatividade (the confusion that prompted this endpoint)."""
	frappe.only_for(PAPEIS_INTERNOS)
	from sigos.security_ops.doctype.rotatividade.rotatividade import regra_3meses_info

	op = None
	if abreviatura_op and frappe.db.exists("Operacao De Rotatividade", abreviatura_op):
		op = frappe.get_doc("Operacao De Rotatividade", abreviatura_op)
	info = regra_3meses_info(vigilante, op)
	return {"aplica": info["aplica"], "dias_restantes": info.get("dias_restantes", 0)}


@frappe.whitelist()
def search_vigilantes_rich(txt="", status="Activo", delegacao=None, excluir=None, so_substitutos=0):
	"""Rich vigilante search for the Rotatividade wizard pickers — returns name + current posto/regime/categoria."""
	frappe.only_for(PAPEIS_INTERNOS)
	import json as _json

	# frappe.call serializes a JS array to a JSON string over the wire — the
	# Demissão flow passes status=["Activo", "Reserva"], which otherwise arrives
	# here as the literal string '["Activo", "Reserva"]', missing the list branch
	# below and matching zero vigilantes (v.status = that whole string).
	if isinstance(status, str) and status.startswith("["):
		status = _json.loads(status)

	cond = []
	params = {"txt": "%" + (txt or "") + "%"}
	substituto = int(so_substitutos or 0)
	if substituto:
		# A substituto is an AVAILABLE benched guard: Reserva is an ESTADO, not a categoria.
		# We surface guards in Reserva and never pull one from an active posto. Categoria-
		# match to the vacancy is enforced at submit (see _validar_substituto_categoria).
		cond.append("v.status = 'Reserva'")
	elif isinstance(status, (list, tuple)):
		# e.g. Demissão applies to both Activo and Reserva guards — the wizard passes
		# a list rather than a single exact status in that case.
		cond.append("v.status IN %(status)s"); params["status"] = tuple(status)
	else:
		cond.append("v.status = %(status)s"); params["status"] = status
	if delegacao:
		cond.append("v.delegacao = %(delegacao)s"); params["delegacao"] = delegacao
	if excluir:
		cond.append("v.name != %(excluir)s"); params["excluir"] = excluir
	where = " AND ".join(cond)
	# For substitutos, surface benched guards (Reserva) first — they free no posto.
	order = "v.nome_completo"
	return frappe.db.sql(f"""
		SELECT v.name, v.nome_completo, v.mecanografico, v.posto_de_vigilancia AS posto,
		       v.regime_do_vigilante AS regime, v.categoria, v.delegacao, v.status
		FROM `tabVigilante` v
		WHERE {where}
		  AND (v.name LIKE %(txt)s OR v.nome_completo LIKE %(txt)s OR v.mecanografico LIKE %(txt)s)
		ORDER BY {order}
		LIMIT 25
	""", params, as_dict=True)


@frappe.whitelist()
def get_regime_rate(project, regime, categoria=None):
	"""
	Monthly billed rate per vigilante for a regime under a contract (Project).
	The contract's Finance table (Faturação por Regime), else the customer's Tarifas
	por Regime (sigos.contrato.resolver_tarifa); neither -> 0, flagged by Faturacao Mensal.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	return _get_regime_rate(project, regime, categoria)


def _get_regime_rate(project, regime, categoria=None):
	"""
	Unguarded core of get_regime_rate for server-side callers that enforce their
	own role gate (e.g. Faturacao Mensal, which Accounts Manager may run without
	holding any SIGOS role — calling the whitelisted wrapper would reject them).
	"""
	from sigos.contrato import (linhas_contratadas, procurar_tarifa, resolver_tarifa,
		tarifas_dos_clientes)

	if not project:
		return 0
	cliente = frappe.db.get_value("Project", project, "customer")
	linha = procurar_tarifa(linhas_contratadas([project]), (project, regime), categoria)
	tarifa = procurar_tarifa(tarifas_dos_clientes([cliente]), (cliente, regime), categoria)
	return resolver_tarifa(linha, tarifa)[0]


def resolver_metodo_faturacao(project):
	"""
	Billing count method for a contract: the Project's own choice, or its customer's
	billing profile when it is 'Predefinido'/unset.
	"""
	from sigos.perfil_faturacao import perfil_do_cliente
	metodo, cliente = (frappe.db.get_value("Project", project, ["custom_metodo_faturacao", "customer"])
		if project else (None, None))
	if metodo in (None, "", "Predefinido"):
		metodo = perfil_do_cliente(cliente).metodo_faturacao if cliente else None
	return metodo or "Vigilantes Activos"


# ─── Salário base por contrato/regime ────────────────────────────────────────────

@frappe.whitelist()
def get_regime_salary(project, regime, categoria=None):
	"""
	Default base salary per vigilante for a regime under a contract (Project): the
	row of the guard's own categoria (e.g. TDU + ADC), else the regime's row without
	categoria — same rule as the billing rates (sigos.contrato.procurar_tarifa).
	Reads the project's per-regime table (salario_base column). Unlike the billing
	rate there is no project-level fallback — a regime with no base returns 0, which
	the apply action surfaces as 'ignorado'.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	if not project or not regime:
		return 0
	por_categoria = {
		r.categoria or "": r.salario_base
		for r in frappe.get_all(
			"Project Regime Rate",
			filters={"parent": project, "parenttype": "Project", "regime": regime},
			fields=["categoria", "salario_base"],
		)
	}
	return por_categoria.get(categoria or "") or por_categoria.get("") or 0


def _resolver_salario_contrato(v, usar_categoria=True):
	"""
	Base salary from the contract/regime alone (no manual override): the
	contract's salary for the regime (+ categoria), else — when `usar_categoria` — the guard's
	Categoria's own global default (Categoria Vigilante.salario_base —
	contract-independent, for customers who don't price salary per Project) —
	then floored at the Salário Mínimo Padrão (SIGOS Settings). Shared by
	resolver_salario_base (which adds manual-override precedence on top,
	`usar_categoria` always True there — a guard actually working a posto) and
	Vigilante._reter_salario_mais_alto (which needs the contract-only rate to
	compare against the guard's retained top salary; passes `usar_categoria`
	False for a Reserva move — there's no real posto to price by categoria
	there, so only the Salário Mínimo Padrão floor should be able to raise pay,
	not a categoria default the guard isn't actually earning). No permission
	check: internal helper, called from a document hook that may run under any
	user.
	"""
	from frappe.utils import flt
	base = flt(get_regime_salary(v.get("projecto"), v.get("regime_do_vigilante"), v.get("categoria")))
	if base <= 0 and usar_categoria and v.get("categoria"):
		base = flt(frappe.db.get_value("Categoria Vigilante", v.get("categoria"), "salario_base")) or 0

	minimo = flt(frappe.db.get_single_value("SIGOS Settings", "salario_minimo_padrao"))
	if minimo > 0:
		base = max(base, minimo)
	return base


@frappe.whitelist()
def resolver_salario_base(vigilante):
	"""
	A vigilante's base = manual override if set, else the contract-only rate
	(see _resolver_salario_contrato). `vigilante` may be a name (str) or a dict
	carrying the needed fields.
	"""
	frappe.only_for(PAPEIS_SALARIO)
	from frappe.utils import flt
	if isinstance(vigilante, str):
		v = frappe.db.get_value(
			"Vigilante", vigilante,
			["salario_base_manual", "projecto", "regime_do_vigilante", "categoria"],
			as_dict=True,
		) or {}
	else:
		v = vigilante or {}

	manual = flt(v.get("salario_base_manual"))
	if manual > 0:
		return manual
	return _resolver_salario_contrato(v)


@frappe.whitelist()
def resolver_salario_base_por_funcionario(employee):
	"""
	Same resolution as resolver_salario_base, but keyed off the Employee — for the
	Salary Structure Assignment form, which only has the Employee link (not the
	Vigilante) to work with when suggesting a Base as soon as one is picked.
	"""
	frappe.only_for(PAPEIS_SALARIO)
	vigilante = frappe.db.get_value("Employee", employee, "custom_vigilante")
	if not vigilante:
		return 0
	return resolver_salario_base(vigilante)


def _aplicar_salario_base_vigilante(v, estrutura, from_date):
	"""
	Write one vigilante's resolved base to a Salary Structure Assignment.
	Idempotent: no-op when the latest SSA already carries the resolved base; a draft
	on the same date is updated, otherwise a new dated, submitted SSA supersedes it.
	Returns (status, detalhe) where status ∈ atribuido|actualizado|inalterado|ignorado.
	"""
	from frappe.utils import flt, getdate

	funcionario = v.get("funcionario")
	if not funcionario:
		return ("ignorado", _("{0}: sem Funcionário").format(v.get("name")))

	base = flt(resolver_salario_base(v))
	if base <= 0 and v.get("status") == "Reserva":
		# First-ever salary for a guard who never held a real posto (no manual
		# override, no contract/regime, no Categoria default): fall back to the
		# Reserva default — the same rule Vigilante._aplicar_salario_padrao_reserva
		# already applies, but that hook only fires from a save on the Vigilante
		# FORM. This bulk/API path (Ajuste de Salários, the Project button, silent
		# onboarding) calls straight into the resolver and never goes through it,
		# so a configured salario_base_padrao_reserva was silently ignored here.
		# Written back onto the Vigilante (like the form hook does) so the result
		# is idempotent on a later call, not just for this one SSA write.
		sem_historico = not frappe.db.exists(
			"Salary Structure Assignment", {"employee": funcionario, "docstatus": 1}
		)
		if sem_historico:
			padrao = flt(frappe.db.get_single_value("SIGOS Settings", "salario_base_padrao_reserva"))
			if padrao > 0:
				frappe.db.set_value("Vigilante", v.get("name"), {
					"salario_base_manual": padrao,
					"salario_retido_automaticamente": 1,
				})
				base = padrao

	if base <= 0:
		return ("ignorado", _("{0}: sem salário base (regime do contrato sem valor)").format(v.get("name")))

	existing = frappe.get_all(
		"Salary Structure Assignment",
		filters={"employee": funcionario, "docstatus": ["<", 2]},
		fields=["name", "base", "docstatus", "from_date"],
		order_by="from_date desc",
		limit=1,
	)
	if existing and flt(existing[0].base) == flt(base):
		return ("inalterado", v.get("name"))

	# Effective date of the assignment. The FIRST SSA must start at the employee's
	# date_of_joining so the joining-month salary slip can be generated; later changes
	# (raises) take effect at the caller-supplied from_date (defaults to the 1st of the
	# current month — see aplicar_salario_base). It can never be before the joining
	# date — ERPNext rejects an SSA from_date earlier than date_of_joining.
	doj, company = frappe.db.get_value("Employee", funcionario, ["date_of_joining", "company"])
	efetiva = from_date if existing else (doj or from_date)
	if doj and getdate(efetiva) < getdate(doj):
		efetiva = doj

	dup = frappe.db.exists("Salary Structure Assignment", {
		"employee": funcionario,
		"salary_structure": estrutura,
		"from_date": efetiva,
		"docstatus": ["<", 2],
	})
	# Payroll Payable account comes from SIGOS Settings (falls back to the company
	# default when left blank). Drives the credit side of the salary slip's accounting.
	conta_pagar = frappe.db.get_single_value("SIGOS Settings", "payroll_payable_account")

	if dup:
		ssa = frappe.get_doc("Salary Structure Assignment", dup)
		if ssa.docstatus == 0:
			ssa.base = base
			if conta_pagar:
				ssa.payroll_payable_account = conta_pagar
			ssa.save(ignore_permissions=True)
			ssa.submit()
			return ("actualizado", v.get("name"))
		return ("ignorado", _("{0}: já existe SSA submetida em {1}").format(v.get("name"), efetiva))

	ssa = frappe.get_doc({
		"doctype": "Salary Structure Assignment",
		"employee": funcionario,
		"salary_structure": estrutura,
		"from_date": efetiva,
		"base": base,
		"company": company,
		"custom_project": v.get("projecto"),
		"custom_cliente": v.get("cliente"),
	})
	if conta_pagar:
		ssa.payroll_payable_account = conta_pagar
	ssa.insert(ignore_permissions=True)
	ssa.submit()
	return ("atribuido", v.get("name"))


@frappe.whitelist()
def aplicar_salario_base(project=None, vigilante=None, vigilantes=None, silent=False, from_date=None):
	"""
	Assign the resolved base salary to the Salary Structure Assignment of every
	active vigilante on a contract (Project), a single vigilante, or an explicit
	list of vigilantes. Used by the Project button (bulk), onboarding (single,
	silent), and the Ajuste de Salários page (filtered bulk). Idempotent.

	from_date is the SSA's effective date for anyone who ALREADY has one (a raise);
	it's ignored for a guard's first-ever SSA, which always starts at date_of_joining
	(see _aplicar_salario_base_vigilante). Defaults to the 1st of the current month
	rather than today — a change dated mid-month only prorates from that day onward
	(partial-month proration), so applying it today would silently short the rest of
	the current payroll period. Callers who want a genuine mid-month effective date
	(e.g. a raise negotiated to start on the 15th) pass an explicit from_date.
	"""
	frappe.only_for(PAPEIS_SALARIO)
	from frappe.utils import get_first_day, getdate, today
	import json as _json

	from_date = getdate(from_date) if from_date else getdate(get_first_day(today()))

	estrutura = frappe.db.get_single_value("SIGOS Settings", "estrutura_salarial_padrao")
	if not estrutura:
		if silent:
			return {}
		frappe.throw(_(
			"Defina a <b>Estrutura Salarial Padrão</b> em SIGOS Settings antes de "
			"atribuir o salário base."
		), title=_("Estrutura Salarial em Falta"))

	if isinstance(vigilantes, str):
		vigilantes = _json.loads(vigilantes) if vigilantes else None

	if vigilantes:
		filters = {"name": ["in", vigilantes]}
	elif vigilante:
		filters = {"name": vigilante}
	elif project:
		filters = {"projecto": project, "status": "Activo"}
	else:
		frappe.throw(_("Indique um contrato (Projecto), um vigilante, ou uma lista de vigilantes."))

	vigs = frappe.get_all(
		"Vigilante",
		filters=filters,
		fields=["name", "funcionario", "projecto", "cliente", "regime_do_vigilante", "salario_base_manual", "categoria", "status"],
	)

	resumo = {"atribuido": 0, "actualizado": 0, "inalterado": 0, "ignorado": 0}
	ignorados = []
	for v in vigs:
		try:
			status, detalhe = _aplicar_salario_base_vigilante(v, estrutura, from_date)
		except Exception as e:
			status, detalhe = "ignorado", _("{0}: erro — {1}").format(v.get("name"), e)
			frappe.log_error(f"aplicar_salario_base {v.get('name')}: {e}", "SIGOS Salario Base")
		resumo[status] = resumo.get(status, 0) + 1
		if status == "ignorado":
			ignorados.append(detalhe)

	if not silent:
		msg = _(
			"Salário base — atribuídos: <b>{0}</b> · actualizados: <b>{1}</b> · "
			"inalterados: <b>{2}</b> · ignorados: <b>{3}</b>"
		).format(resumo["atribuido"], resumo["actualizado"], resumo["inalterado"], resumo["ignorado"])
		if ignorados:
			msg += "<br><br>" + "<br>".join(ignorados[:20])
			if len(ignorados) > 20:
				msg += "<br>…"
		frappe.msgprint(msg, title=_("Atribuição de Salário Base"), indicator="blue")

	return resumo


@frappe.whitelist()
def get_ajuste_salarios(filters=None):
	"""
	Filterable/searchable salary-adjustment worklist for HR (Ajuste de Salários
	page): every matching vigilante's CURRENT (latest submitted SSA) base side by
	side with the RESOLVED base (contract/regime + override + floor), so HR can
	see the picture before bulk-applying via `aplicar_salario_base(vigilantes=...)`.

	tem_override vs tem_retido_rotatividade: both read from the same
	salario_base_manual field, but mean very different things to HR. tem_override
	is a deliberate RH exception (set via "Definir Salário") — worth reviewing.
	tem_retido_rotatividade is a value Vigilante._reter_salario_mais_alto froze
	automatically after a Rotatividade/Reserva move — routine, not an exception.
	Kept in separate stats/filters so the automatic ones don't bury the real
	overrides HR actually needs to look at.

	`stats` are computed over the full status/delegação/regime/etc.-filtered scope
	BEFORE the so_* view toggles narrow `rows` — so a stat tile's count doesn't
	move when the user clicks it to filter the table by that same tile.
	"""
	frappe.only_for(PAPEIS_SALARIO)
	import json as _json
	from frappe.utils import flt

	if isinstance(filters, str):
		filters = _json.loads(filters) if filters else {}
	filters = filters or {}

	status = filters.get("status") or "Activo"
	conds = {} if status == "Todos" else {"status": status}
	for campo in ("delegacao", "categoria", "cliente", "posto_de_vigilancia", "projecto"):
		valor = filters.get(campo)
		if valor:
			conds[campo] = valor

	or_filters = None
	texto = (filters.get("search") or "").strip()
	if texto:
		or_filters = [
			["nome_completo", "like", f"%{texto}%"],
			["mecanografico", "like", f"%{texto}%"],
		]

	vigs = frappe.get_all(
		"Vigilante",
		filters=conds,
		or_filters=or_filters,
		fields=["name", "nome_completo", "status", "delegacao", "categoria",
				"regime_do_vigilante", "posto_de_vigilancia", "projecto", "cliente",
				"funcionario", "salario_base_manual", "salario_retido_automaticamente"],
		order_by="nome_completo asc",
		limit_page_length=2000,
	)

	funcionarios = [v.funcionario for v in vigs if v.funcionario]
	atual_by_emp = {}
	if funcionarios:
		ssa_rows = frappe.db.sql(
			"""
			SELECT s.employee, s.base
			FROM `tabSalary Structure Assignment` s
			INNER JOIN (
				SELECT employee, MAX(from_date) AS max_date
				FROM `tabSalary Structure Assignment`
				WHERE docstatus = 1 AND employee IN %(funcionarios)s
				GROUP BY employee
			) latest ON latest.employee = s.employee AND latest.max_date = s.from_date
			WHERE s.docstatus = 1
			""",
			{"funcionarios": funcionarios},
			as_dict=True,
		)
		atual_by_emp = {r.employee: flt(r.base) for r in ssa_rows}

	rows = []
	stats = {"total": 0, "sem_salario": 0, "sem_ssa": 0, "com_override": 0,
			 "retido_rotatividade": 0, "divergentes": 0}
	for v in vigs:
		atual = atual_by_emp.get(v.funcionario, 0) if v.funcionario else 0
		resolvido = flt(resolver_salario_base(v))
		diferenca = resolvido - atual
		tem_ssa = bool(v.funcionario) and v.funcionario in atual_by_emp
		tem_manual = flt(v.salario_base_manual) > 0
		# "Override" = an RH-set exception, worth reviewing. A value the automatic
		# Rotatividade/Reserva freeze set (salario_retido_automaticamente) is routine,
		# not an exception — kept in its own bucket so it doesn't bury real overrides.
		tem_retido_rotatividade = tem_manual and bool(v.salario_retido_automaticamente)
		tem_override = tem_manual and not tem_retido_rotatividade

		stats["total"] += 1
		if resolvido <= 0:
			stats["sem_salario"] += 1
		if not tem_ssa:
			stats["sem_ssa"] += 1
		if tem_override:
			stats["com_override"] += 1
		if tem_retido_rotatividade:
			stats["retido_rotatividade"] += 1
		if diferenca:
			stats["divergentes"] += 1

		row = dict(v)
		row.update({
			"salario_atual": atual,
			"salario_resolvido": resolvido,
			"diferenca": diferenca,
			"tem_ssa": tem_ssa,
			"tem_override": tem_override,
			"tem_retido_rotatividade": tem_retido_rotatividade,
		})
		rows.append(row)

	if filters.get("so_sem_ssa"):
		rows = [r for r in rows if not r["tem_ssa"]]
	if filters.get("so_com_override"):
		rows = [r for r in rows if r["tem_override"]]
	if filters.get("so_retido_rotatividade"):
		rows = [r for r in rows if r["tem_retido_rotatividade"]]
	if filters.get("so_divergentes"):
		rows = [r for r in rows if r["diferenca"]]

	return {"rows": rows, "stats": stats}


@frappe.whitelist()
def definir_salario_base(vigilante, valor=None, usar_contrato=0, confirmar_reducao=0):
	"""
	Set (or clear) a single guard's manual base salary and immediately write the
	resolved base to a new Salary Structure Assignment. Unlike the on-save seed,
	this works for ANY employed guard (Activo/Reserva/Inactivo) — it has no status
	gate. `usar_contrato` clears the manual override so the guard reverts to the
	contract's per-regime base.

	Safety: if the new resolved base is LOWER than the guard's current one, nothing
	is written — the method returns {"requires_confirm": 1, "atual", "novo"} so the
	caller can confirm a pay cut with HR before re-calling with confirmar_reducao=1.
	Otherwise returns {"base", "resumo"}.
	"""
	frappe.only_for(PAPEIS_SALARIO)
	from frappe.utils import flt

	if not frappe.db.exists("Vigilante", vigilante):
		frappe.throw(_("Vigilante {0} não encontrado.").format(vigilante))

	func = frappe.db.get_value("Vigilante", vigilante, "funcionario")
	if not func:
		frappe.throw(
			_("O vigilante <b>{0}</b> ainda não tem Funcionário associado — admita-o "
			  "pelo RH antes de definir o salário.").format(vigilante),
			title=_("Sem Funcionário"),
		)

	usar_contrato = int(usar_contrato or 0)
	if usar_contrato:
		novo_manual = None
	else:
		novo_manual = flt(valor)
		if novo_manual <= 0:
			frappe.throw(
				_("Indique um salário maior que zero — ou opte por herdar o salário do contrato."),
				title=_("Valor Inválido"),
			)

	# Resolve current vs prospective base WITHOUT mutating anything yet, so a pay
	# cut can be confirmed first. resolver_salario_base accepts a dict, so we mirror
	# the guard's contract/regime with the proposed manual override.
	atual = flt(resolver_salario_base(vigilante))
	proj, regime, categoria = frappe.db.get_value(
		"Vigilante", vigilante, ["projecto", "regime_do_vigilante", "categoria"]
	)
	novo = flt(resolver_salario_base({
		"salario_base_manual": novo_manual,
		"projecto": proj,
		"regime_do_vigilante": regime,
		"categoria": categoria,
	}))

	if novo < atual and not int(confirmar_reducao or 0):
		return {"requires_confirm": 1, "atual": atual, "novo": novo}

	# permlevel-2 field — set server-side (whitelisted method already trusts the role gate)
	# This is an explicit RH decision, so it always clears the auto-retention marker
	# (see Vigilante._reter_salario_mais_alto) — a future rotation is then free to
	# retain/release around THIS value like any other manually-set override.
	frappe.db.set_value("Vigilante", vigilante, {
		"salario_base_manual": novo_manual,
		"salario_retido_automaticamente": 0,
	})

	resumo = aplicar_salario_base(vigilante=vigilante, silent=True)
	base = resolver_salario_base(vigilante)

	from sigos.timeline import registar
	base_fmt = frappe.format_value(base, {"fieldtype": "Currency"})
	if usar_contrato:
		registar(vigilante, _("Salário base passou a <b>herdar do contrato</b> — base resolvida: <b>{0}</b>").format(base_fmt))
	else:
		registar(vigilante, _("Salário base (manual) definido para <b>{0}</b>").format(base_fmt))

	return {"base": base, "resumo": resumo}


@frappe.whitelist()
def repor_salario_padrao_reserva(vigilante):
	"""
	Manually reset a Reserva-held vigilante's base salary to SIGOS Settings.
	salario_base_padrao_reserva — an HR escape hatch to force-align a benched
	guard's pay to the standard Reserva rate at any time, not just first-timers
	(the automatic seed in Vigilante._aplicar_salario_padrao_reserva only fires
	for a guard with no prior salary history at all). No pay-cut confirmation
	here — this is an explicit, named action, not a side effect.

	Same as the automatic seed, the applied value is tagged
	salario_retido_automaticamente=1, so a later real posto assignment still
	releases it on its own and resolves from that posto/regime instead.
	"""
	frappe.only_for(PAPEIS_SALARIO)
	from frappe.utils import flt

	vig = frappe.db.get_value("Vigilante", vigilante, ["status", "funcionario"], as_dict=True)
	if not vig:
		frappe.throw(_("Vigilante {0} não encontrado.").format(vigilante))
	if vig.status != "Reserva":
		frappe.throw(
			_("Só é possível repor o salário padrão de Reserva para um vigilante em Reserva."),
			title=_("Vigilante Não Está em Reserva"),
		)
	if not vig.funcionario:
		frappe.throw(
			_("O vigilante <b>{0}</b> ainda não tem Funcionário associado.").format(vigilante),
			title=_("Sem Funcionário"),
		)

	padrao = flt(frappe.db.get_single_value("SIGOS Settings", "salario_base_padrao_reserva"))
	if padrao <= 0:
		frappe.throw(
			_("Defina primeiro o <b>Salário Base Padrão para Reserva</b> em SIGOS Settings."),
			title=_("Salário Padrão em Falta"),
		)

	frappe.db.set_value("Vigilante", vigilante, {
		"salario_base_manual": padrao,
		"salario_retido_automaticamente": 1,
	})

	resumo = aplicar_salario_base(vigilante=vigilante, silent=True)
	base = resolver_salario_base(vigilante)

	from sigos.timeline import registar
	registar(vigilante, _("Salário base reposto para o padrão de Reserva: <b>{0}</b>.").format(
		frappe.format_value(base, {"fieldtype": "Currency"})
	))

	return {"base": base, "resumo": resumo}


@frappe.whitelist()
def definir_salario_base_bulk(vigilantes, valor, confirmar_reducao=0):
	"""
	Set the SAME manual base salary for a list of vigilantes at once — the
	Ajuste de Salários page's multiselect bulk action, for an across-the-board
	adjustment in one step instead of one row at a time via definir_salario_base.

	Same pay-cut safety as the single-record path: if ANY selected guard's new
	base is LOWER than their current resolved base, nothing is written — returns
	{"requires_confirm": 1, "reducoes": [...]} so the caller can confirm before
	re-calling with confirmar_reducao=1.
	"""
	frappe.only_for(PAPEIS_SALARIO)
	import json as _json
	from frappe.utils import flt

	if isinstance(vigilantes, str):
		vigilantes = _json.loads(vigilantes) if vigilantes else None
	if not vigilantes:
		frappe.throw(_("Seleccione pelo menos um vigilante."))

	valor = flt(valor)
	if valor <= 0:
		frappe.throw(_("Indique um salário maior que zero."))

	vigs = frappe.get_all(
		"Vigilante", filters={"name": ["in", vigilantes]},
		fields=["name", "funcionario", "projecto", "regime_do_vigilante", "categoria"],
	)

	sem_funcionario = [v.name for v in vigs if not v.funcionario]
	if sem_funcionario:
		frappe.throw(
			_("Os seguintes vigilantes ainda não têm Funcionário associado: {0}").format(
				", ".join(sem_funcionario)
			),
			title=_("Sem Funcionário"),
		)

	if not int(confirmar_reducao or 0):
		# Pass the name (not the dict) so resolver_salario_base does its own DB
		# lookup and picks up any EXISTING manual override — otherwise a guard
		# already overridden above their contract base could have this bulk
		# value silently look like a raise when it's actually a cut.
		reducoes = [v.name for v in vigs if valor < flt(resolver_salario_base(v.name))]
		if reducoes:
			return {"requires_confirm": 1, "reducoes": reducoes, "novo": valor}

	for v in vigs:
		frappe.db.set_value("Vigilante", v.name, {
			"salario_base_manual": valor,
			"salario_retido_automaticamente": 0,
		})

	nomes = [v.name for v in vigs]
	resumo = aplicar_salario_base(vigilantes=nomes, silent=True)

	from sigos.timeline import registar
	valor_fmt = frappe.format_value(valor, {"fieldtype": "Currency"})
	for nome in nomes:
		registar(nome, _("Salário base (manual) definido para <b>{0}</b> (ajuste em massa).").format(valor_fmt))

	return {"base": valor, "resumo": resumo, "n": len(nomes)}


@frappe.whitelist()
def definir_salario_administrativo(employee, valor=None, confirmar_reducao=0, estrutura=None, data_efectiva=None):
	"""
	Admin-side equivalent of definir_salario_base for an Employee with NO Vigilante
	(administrativo) — there's no contract/regime to resolve, so this writes the
	value (and optionally a different Salary Structure / effective date) straight
	to a Salary Structure Assignment. A Vigilante-linked Employee must use
	definir_salario_base instead (via the Vigilante), so the one-way pay floor
	(Vigilante._reter_salario_mais_alto) keeps governing them.

	estrutura defaults to the one in force, else SIGOS Settings.estrutura_salarial_padrao;
	data_efectiva defaults to today (or the admission date for a first assignment).
	Same pay-cut safety: if the new base is LOWER than the current SSA base,
	nothing is written — returns {"requires_confirm": 1, "atual", "novo"} so the
	caller can confirm before re-calling with confirmar_reducao=1.
	Implementation: sigos.administrativos (shared with the bulk page).
	"""
	from sigos.administrativos import definir_salario
	return definir_salario(employee, valor, estrutura, data_efectiva, confirmar_reducao)


@frappe.whitelist()
def get_employee_hr360(employee):
	"""
	Aggregator for the "Painel RH 360" on the Employee form — default-on for every
	customer (SIGOS Settings.painel_rh_360_activo). Reuses the same canonical
	sources as the rest of SIGOS instead of recomputing anything:
	  - faltas: sigos.utils.calcular_faltas_vigilante / calcular_faltas_detalhado
	    (Vigilante-keyed — same source as the Cumulativo de Faltas report and payroll);
	  - férias: sigos.ferias._saldo, ledger-summed per Leave Type (same source as
	    Pedido De Licenca's consultar_saldo) — never new_leaves_allocated;
	  - salário: resolver_salario_base + the latest submitted Salary Structure
	    Assignment + recent Salary Slips (all core HRMS, keyed on `employee`);
	  - money docs: Outras Deducoes / Emprestimo / Outras Remuneracoes /
	    Reclamacao De Salario — already keyed on Employee via `funcionario`, no
	    vigilante resolution needed for these.
	"""
	frappe.only_for(PAPEIS_SALARIO)
	from frappe.utils import add_months, flt, get_first_day, get_last_day, getdate, nowdate
	from sigos.ferias import _saldo
	from sigos.utils import calcular_faltas_detalhado, calcular_faltas_vigilante

	emp = frappe.db.get_value(
		"Employee", employee,
		["employee_name", "custom_vigilante", "status"],
		as_dict=True,
	)
	if not emp:
		frappe.throw(_("Employee {0} não encontrado.").format(employee))

	vigilante = emp.custom_vigilante
	today = getdate(nowdate())
	inicio_mes, fim_mes = get_first_day(today), get_last_day(today)
	mes_ant = add_months(today, -1)
	inicio_mes_ant, fim_mes_ant = get_first_day(mes_ant), get_last_day(mes_ant)

	# ─── Faltas (Vigilante-keyed) ──────────────────────────────────────────────
	# mes_anterior feeds the Diretório profile's month-over-month delta pill.
	faltas = {"mes_atual": 0, "mes_anterior": 0, "recentes": []}
	if vigilante:
		faltas["mes_atual"] = calcular_faltas_vigilante(vigilante, inicio_mes, fim_mes)
		faltas["mes_anterior"] = calcular_faltas_vigilante(vigilante, inicio_mes_ant, fim_mes_ant)
		detalhe = calcular_faltas_detalhado(vigilante, add_months(today, -3), today)
		faltas["recentes"] = list(reversed(detalhe))[:15]
	elif frappe.db.table_exists("Ausencia Administrativa Linha"):
		# Administrativo: rows of Ausencia Administrativa sheets (1 falta per day, no turno).
		_fa_from = """FROM `tabAusencia Administrativa Linha` l
			JOIN `tabAusencia Administrativa` p ON p.name = l.parent AND l.parenttype = 'Ausencia Administrativa'
			WHERE l.funcionario = %s AND p.docstatus = 1"""

		def _soma(de, ate):
			return flt(frappe.db.sql(
				f"SELECT COALESCE(SUM(l.n_de_faltas), 0) {_fa_from} AND l.data_inicio BETWEEN %s AND %s",
				(employee, de, ate))[0][0])
		faltas["mes_atual"] = _soma(inicio_mes, fim_mes)
		faltas["mes_anterior"] = _soma(inicio_mes_ant, fim_mes_ant)
		faltas["recentes"] = [
			{"data": r.data_inicio, "turno": None, "tipo_de_ausencia": "Ausencia Administrativa",
			 "n_de_faltas": r.n_de_faltas, "tipo_justificacao": "Justificada" if r.justificada else None,
			 "ausencia": r.parent}
			for r in frappe.db.sql(
				f"""SELECT l.data_inicio, l.n_de_faltas, l.justificada, l.parent {_fa_from}
				AND l.data_inicio >= %s ORDER BY l.data_inicio DESC LIMIT 15""",
				(employee, add_months(today, -3)), as_dict=True)
		]

	# ─── Férias (ledger-correct, per Leave Type the employee actually holds) ───
	ferias = []
	for a in frappe.get_all(
		"Leave Allocation",
		filters={"employee": employee, "docstatus": 1, "to_date": [">=", today]},
		fields=["leave_type"],
		distinct=True,
	):
		ferias.append({"leave_type": a.leave_type, "saldo": flt(_saldo(employee, a.leave_type, today))})

	# ─── Salário ────────────────────────────────────────────────────────────────
	ssa_atual = frappe.get_all(
		"Salary Structure Assignment",
		filters={"employee": employee, "docstatus": 1},
		fields=["name", "salary_structure", "base", "from_date"],
		order_by="from_date desc",
		limit=1,
	)
	salario = {
		"base_resolvida": flt(resolver_salario_base(vigilante)) if vigilante else flt((ssa_atual[0].base) if ssa_atual else 0),
		"ssa_atual": ssa_atual[0] if ssa_atual else None,
		"slips_recentes": frappe.get_all(
			"Salary Slip",
			filters={"employee": employee, "docstatus": 1},
			fields=["name", "start_date", "end_date", "gross_pay", "total_deduction", "net_pay"],
			order_by="start_date desc",
			limit=6,
		),
	}

	# ─── Money docs (already Employee-keyed via `funcionario`) ─────────────────
	deducoes = frappe.get_all(
		"Outras Deducoes",
		filters={"funcionario": employee, "docstatus": ["<", 2], "estado": "Activo"},
		fields=["name", "tipo", "valor_a_pagar", "valor_mensal", "meses_a_pagar",
				"data_de_inicio", "data_de_fim", "estado", "docstatus"],
		order_by="data_de_inicio desc",
	)
	emprestimos = frappe.get_all(
		"Emprestimo",
		filters={"funcionario": employee, "docstatus": ["<", 2], "estado": "Activo"},
		fields=["name", "valor_a_pagar", "valor_mensal", "meses_a_pagar",
				"data_de_inicio", "data_de_fim", "estado", "docstatus"],
		order_by="data_de_inicio desc",
	)
	remuneracoes = frappe.get_all(
		"Outras Remuneracoes",
		filters={"funcionario": employee, "docstatus": ["<", 2]},
		fields=["name", "tipo_de_subsidios", "valor_a_pagar", "valor_mensal",
				"mes_referencia", "docstatus"]
				+ (["workflow_state"] if frappe.get_meta("Outras Remuneracoes").has_field("workflow_state") else []),
		order_by="creation desc",
		limit=10,
	)
	reclamacoes = frappe.get_all(
		"Reclamacao De Salario",
		filters={"funcionario": employee, "docstatus": ["<", 2]},
		fields=["name", "mes_a_ser_pago", "valor_a_reclamar", "motivo", "docstatus"]
				+ (["workflow_state"] if frappe.get_meta("Reclamacao De Salario").has_field("workflow_state") else []),
		order_by="creation desc",
		limit=10,
	)

	return {
		"employee": employee,
		"employee_name": emp.employee_name,
		"vigilante": vigilante,
		"faltas": faltas,
		"ferias": ferias,
		"salario": salario,
		"deducoes": deducoes,
		"emprestimos": emprestimos,
		"remuneracoes": remuneracoes,
		"reclamacoes": reclamacoes,
	}


@frappe.whitelist()
def get_employee_disciplinar(employee):
	"""
	Disciplinar summary for the Diretório de Colaboradores page — Processo
	Disciplinar + Participação, both Vigilante-keyed, resolved through the
	Employee's linked Vigilante (same resolution as get_employee_hr360). Kept as
	a separate call so get_employee_hr360's contract (already used by the
	shipped Employee "Painel RH 360" panel) doesn't change.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	vigilante = frappe.db.get_value("Employee", employee, "custom_vigilante")
	if not vigilante:
		return {"vigilante": None, "processos": [], "participacoes": []}

	processos = frappe.get_all(
		"Processo Disciplinar",
		filters={"vigilante": vigilante, "docstatus": ["<", 2]},
		fields=["name", "data", "gravidade", "motivo", "decisao", "valor_a_pagar", "docstatus"],
		order_by="data desc",
		limit=15,
	)
	participacoes = frappe.get_all(
		"Participacao",
		filters={"vigilante": vigilante, "docstatus": ["<", 2]},
		fields=["name", "data", "gravidade", "tipo_de_infracao", "relato", "docstatus"],
		order_by="data desc",
		limit=15,
	)
	return {"vigilante": vigilante, "processos": processos, "participacoes": participacoes}


@frappe.whitelist()
def get_employee_historico(employee):
	"""
	Full chronological history for the Diretório de Colaboradores' Histórico tab —
	one place for "everything that makes a record" on a guard. Doesn't recompute
	anything: every operational doctype that changes a guard's situation already
	writes an Info Comment on the Vigilante via sigos.timeline.registar (see that
	module's docstring for the full list — Rotatividade, Ausências, Participação,
	Processo Disciplinar, Troca De Regime/Categoria, Demissão, Readmissão, Férias,
	Turnos Extras, Alocação De Material...); this just reads that same feed back in
	chronological order, bookended by a synthetic Admissão entry (data_admissao
	isn't itself ever written as a timeline Comment) and a live "current status"
	snapshot pulled straight off the Vigilante record — the natural "last thing
	that happened" a free-text log entry can't be trusted to always spell out.
	Capped at the 200 most recent entries — plenty for any guard's real history,
	and keeps this fast for someone with years of tenure.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	vigilante_name = frappe.db.get_value("Employee", employee, "custom_vigilante")
	if not vigilante_name:
		return {"vigilante": None, "eventos": [], "actual": None}

	vig = frappe.db.get_value(
		"Vigilante", vigilante_name,
		["status", "data_admissao", "posto_de_vigilancia", "nome_do_projecto",
		 "regime_do_vigilante", "categoria", "delegacao", "cliente"],
		as_dict=True,
	)

	eventos = []
	if vig.data_admissao:
		eventos.append({"data": vig.data_admissao, "texto": _("Admissão do vigilante.")})

	comentarios = frappe.get_all(
		"Comment",
		filters={"reference_doctype": "Vigilante", "reference_name": vigilante_name, "comment_type": "Info"},
		fields=["content", "creation"],
		order_by="creation desc",
		limit=200,
	)
	for c in reversed(comentarios):
		eventos.append({"data": c.creation, "texto": c.content})

	posto_nome = (
		frappe.db.get_value("Posto De Vigilancia", vig.posto_de_vigilancia, "nome_do_posto")
		if vig.posto_de_vigilancia else None
	)

	return {
		"vigilante": vigilante_name,
		"eventos": eventos,
		"actual": {
			"status": vig.status,
			"posto": posto_nome,
			"projecto": vig.nome_do_projecto,
			"regime": vig.regime_do_vigilante,
			"categoria": vig.categoria,
			"delegacao": vig.delegacao,
			"cliente": vig.cliente,
		},
	}


@frappe.whitelist()
def get_employee_directory(filters=None):
	"""
	Lightweight, filterable/searchable Employee list for the Diretório de
	Colaboradores page. Deliberately does NO per-row aggregation — faltas/férias/
	salário/disciplinar are fetched only for the SELECTED employee (via
	get_employee_hr360 / get_employee_disciplinar), so this stays fast at any
	headcount instead of running N queries for N employees.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	import json as _json

	if isinstance(filters, str):
		filters = _json.loads(filters) if filters else {}
	filters = filters or {}

	conds = {}
	for campo in ("status", "custom_posto", "custom_regime", "custom_categoria", "custom_cliente"):
		valor = filters.get(campo.replace("custom_", ""))
		if valor:
			conds[campo] = valor

	or_filters = None
	texto = (filters.get("search") or "").strip()
	if texto:
		or_filters = [
			["employee_name", "like", f"%{texto}%"],
			["custom_mecanografico", "like", f"%{texto}%"],
		]

	return frappe.get_all(
		"Employee",
		filters=conds,
		or_filters=or_filters,
		fields=["name", "employee_name", "status",
				"custom_posto", "custom_regime", "custom_categoria", "custom_cliente", "image"],
		order_by="employee_name asc",
		limit_page_length=500,
	)


@frappe.whitelist()
def enviar_posto_para_reserva(posto, motivo):
	"""
	Bench every Activo guard at a (closing) posto: creates + submits a RES rotatividade
	per guard (status -> Reserva, posto cleared, escala removed), with a shared reason.
	"""
	frappe.only_for(PAPEIS_OPERACOES)
	from frappe.utils import today
	if not (motivo or "").strip():
		frappe.throw(_("Indique o motivo para enviar os vigilantes para reserva."))
	if not frappe.db.exists("Operacao De Rotatividade", "RES"):
		frappe.throw(_("Operação RES (Enviar para Reserva) não encontrada."))

	guards = frappe.get_all("Vigilante", filters={"posto_de_vigilancia": posto, "status": "Activo"}, pluck="name")
	criados = []
	for g in guards:
		v = frappe.db.get_value("Vigilante", g,
			["mecanografico", "delegacao", "regime_do_vigilante", "categoria"], as_dict=True)
		rot = frappe.get_doc({
			"doctype": "Rotatividade", "data": today(),
			"vigilante": g, "abreviatura_op": "RES", "antigo_posto": posto,
			"mecanografico": v.mecanografico, "delegacao": v.delegacao,
			"regime": v.regime_do_vigilante, "categoria_vigilante": v.categoria,
			"motivo": "Reserva", "motivo_rotatividade": motivo,
		})
		rot.insert(ignore_permissions=True)
		rot.submit()
		criados.append(rot.name)

	return {"benched": len(criados), "rotatividades": criados}


@frappe.whitelist()
def encerrar_posto(posto, motivo):
	"""
	Dismantle a posto in one guided action: bench the whole active team to Reserva
	(RES rotatividade per guard) AND inactivate the posto (which archives its escalas).
	Avoids the limbo of an Inactivo posto still holding Activo guards with no schedule.
	"""
	frappe.only_for(PAPEIS_OPERACOES)
	if not (motivo or "").strip():
		frappe.throw(_("Indique o motivo do encerramento do posto."))
	if not frappe.db.exists("Posto De Vigilancia", posto):
		frappe.throw(_("Posto <b>{0}</b> não encontrado.").format(posto))

	# 1. Bench every Activo guard -> Reserva (each RES rotatividade also drops them
	#    from their escala via the keystone). Safe with an empty team (benched = 0).
	resultado = enviar_posto_para_reserva(posto, motivo)

	# 2. Inactivate the posto — _tratar_estado archives any remaining active escalas.
	doc = frappe.get_doc("Posto De Vigilancia", posto)
	if doc.estado != "Inactivo":
		doc.estado = "Inactivo"
		doc.save(ignore_permissions=True)

	arquivadas = frappe.db.count(
		"Escala Do Vigilante", {"posto_de_vigilancia": posto, "estado": "Arquivado"}
	)
	return {
		"benched": resultado["benched"],
		"rotatividades": resultado["rotatividades"],
		"arquivadas": arquivadas,
	}


@frappe.whitelist()
def licencas_na_escala(escala_name):
	"""
	Read-only leave indicator for the escala grid. Returns {"<vig>|<YYYY-MM-DD>":
	"<leave_type>"} for every day a guard in this escala is on an APPROVED leave —
	any Leave Type (férias, doença, sem vencimento, ...), not just férias. It does
	NOT pull the guard off the escala — it only flags the cells. Maps guards ->
	Employees and reads their approved Leave Applications within the escala window.
	"""
	frappe.only_for(PAPEIS_INTERNOS)
	from frappe.utils import getdate, add_days

	datas = frappe.db.sql(
		"""
		SELECT DISTINCT te.vigilante, MIN(te.data) AS de, MAX(te.data) AS ate
		FROM `tabTabela De Escala De Vigilante` te
		WHERE te.parent = %s
		GROUP BY te.vigilante
		""",
		(escala_name,),
		as_dict=True,
	)
	if not datas:
		return {}

	vigs = [r.vigilante for r in datas if r.vigilante]
	de = min(getdate(r.de) for r in datas)
	ate = max(getdate(r.ate) for r in datas)

	# Guard -> Employee (and reverse) — only guards that have an Employee.
	pares = frappe.get_all(
		"Vigilante", filters={"name": ["in", vigs]},
		fields=["name", "funcionario"],
	)
	emp_de_vig = {p.name: p.funcionario for p in pares if p.funcionario}
	if not emp_de_vig:
		return {}
	vig_de_emp = {emp: vig for vig, emp in emp_de_vig.items()}

	apps = frappe.get_all(
		"Leave Application",
		filters={
			"employee": ["in", list(emp_de_vig.values())],
			"status": "Approved",
			"docstatus": 1,
			"from_date": ["<=", ate],
			"to_date": [">=", de],
		},
		fields=["employee", "leave_type", "from_date", "to_date"],
	)

	marcas = {}
	for a in apps:
		vig = vig_de_emp.get(a.employee)
		if not vig:
			continue
		d = max(getdate(a.from_date), de)
		fim = min(getdate(a.to_date), ate)
		while d <= fim:
			# If a guard somehow has two overlapping approved leaves the same day,
			# the last one read just wins — not expected in practice.
			marcas[f"{vig}|{d.isoformat()}"] = a.leave_type
			d = getdate(add_days(d, 1))
	return marcas
