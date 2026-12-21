import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate, nowdate, add_days, add_months, get_first_day, get_last_day


class EscalaDoVigilante(Document):

	def autoname(self):
		# Posto+regime (or delegação+regime, for Reserva) is already enforced unique
		# elsewhere (_validar_um_por_posto / _validar_um_por_delegacao) — mutable
		# fields, so a sequential ESC-01 series never meant anything durable anyway.
		# Named directly from them instead (mirrors Posto De Vigilancia's own
		# autoname): readable at a glance, e.g. "ESC-BH-H24". The numeric suffix only
		# kicks in for the edge case of two postos sharing the same indicativo on the
		# same regime — same pattern as Posto's own PT-{indicativo}-{##}.
		if not self.regime_do_vigilante:
			frappe.throw(_("Defina o <b>Regime</b> antes de gravar."))

		if self.tipo_de_escala == "Reserva":
			if not self.delegacao:
				frappe.throw(_("Defina a <b>Delegação</b> antes de gravar."))
			base = f"ESC-RES-{self.delegacao}-{self.regime_do_vigilante}"
		else:
			if not self.posto_de_vigilancia:
				frappe.throw(_("Defina o <b>Posto de Vigilância</b> antes de gravar."))
			indicativo = frappe.db.get_value(
				"Posto De Vigilancia", self.posto_de_vigilancia, "indicativo"
			)
			base = f"ESC-{indicativo or self.posto_de_vigilancia}-{self.regime_do_vigilante}"

		self.name = base
		if frappe.db.exists("Escala Do Vigilante", self.name):
			n = 2
			while frappe.db.exists("Escala Do Vigilante", f"{base}-{n}"):
				n += 1
			self.name = f"{base}-{n}"

	def validate(self):
		self._bloquear_mudanca_de_identidade()
		self._retirar_faltas_pelo_rh()
		self._validar_um_por_posto()
		self._validar_um_por_delegacao()
		self._aplicar_calendario()   # calendar regimes; else the old per-escala team sync
		self._validar_turnos()
		self._validar_capacidade_posto()
		self._auto_arquivar_se_vazia()   # before reconcile — skips generation when empty
		self.reconciliar_escala()
		self._avisar_descanso()

	def on_update(self):
		self._registar_mudancas_de_equipa()

	def _retirar_faltas_pelo_rh(self):
		"""Guards of a Categoria with faltas_pelo_rh have no escala. Every path saves
		through here (migration, sync, manual row, daily roll), so none can add one.
		Past days stay as history; future ones go, even if the escala is archived next."""
		from sigos.utils import categorias_sem_escala
		nomes = [g.vigilante for g in self.tab_vigilante_do_posto or [] if g.vigilante]
		categorias = categorias_sem_escala() if nomes else None
		if not categorias:
			return
		fora = {v.name: v.nome_completo or v.name for v in frappe.get_all(
			"Vigilante", filters={"name": ["in", nomes], "categoria": ["in", list(categorias)]},
			fields=["name", "nome_completo"])}
		if not fora:
			return
		hoje = getdate(nowdate())
		self.set("tab_vigilante_do_posto", [
			g for g in self.tab_vigilante_do_posto if g.vigilante not in fora])
		self.set("tabela_de_escala", [
			r for r in self.tabela_de_escala or []
			if r.vigilante not in fora or getdate(r.data) < hoje])
		frappe.msgprint(
			_("Sem escala, porque as faltas são marcadas pelo RH: <b>{0}</b>.").format(
				", ".join(sorted(fora.values()))),
			indicator="orange", alert=True,
		)

	# ─── Calendário de Equipas (sigos.calendario_equipas) ───────────────────────

	def _aplicar_calendario(self):
		"""Regime with an active Calendário de Equipas: every guard row gets a team
		(planear) and the team's turno_inicial, counted from the calendar's reference
		date (see reconciliar_escala). Without a calendar: the per-escala team sync."""
		from sigos import calendario_equipas as ce
		cal = ce.calendario(self.regime_do_vigilante) if self.regime_do_vigilante else None
		if not cal:
			if self.usa_calendario:
				self._sair_do_calendario(ce)
			self.usa_calendario = 0
			self.calendario_de_equipas = None
			self._sincronizar_turno_por_equipa()
			return
		if int(self.ajuste_local_dias or 0) and not (self.ajuste_local_motivo or "").strip():
			frappe.throw(_("Indique o <b>Motivo do Ajuste</b> local."), title=_("Ajuste Local"))
		if not int(self.ajuste_local_dias or 0):
			self.ajuste_local_motivo = None
		for p in ce.planear(self, cal, rectificar_desde=self.flags.get("rectificar_desde")):
			p["row"].turno_equipa = p["equipa"]
			p["row"].turno_inicial = p["turno_inicial"]
		self.usa_calendario = 1
		self.calendario_de_equipas = cal.name

	def _sair_do_calendario(self, ce):
		"""Calendar switched off (or removed) for this escala: re-anchor every guard's
		turno_inicial on the escala's own data_de_inicio so the rotation continues
		exactly where the calendar left it — nobody's turno jumps."""
		cal = ce.carregar(self.calendario_de_equipas)
		if not (cal and self.data_de_inicio):
			return
		seq = [x["turno"] for x in cal.sequencia]
		desloc = (getdate(self.data_de_inicio) - cal.data_referencia).days
		for g in self.tab_vigilante_do_posto or []:
			if g.turno_inicial in seq:
				g.turno_inicial = seq[(seq.index(g.turno_inicial) + desloc) % len(seq)]

	def _guardas_alterados(self):
		"""Guards whose (turno_inicial, team) changed this save, incl. new ones."""
		before = self.get_doc_before_save()
		antes = {g.vigilante: (g.turno_inicial, g.turno_equipa) for g in (before.tab_vigilante_do_posto if before else [])}
		return {g.vigilante: antes.get(g.vigilante) for g in self.tab_vigilante_do_posto or []
			if g.vigilante and antes.get(g.vigilante) != (g.turno_inicial, g.turno_equipa)}

	def _avisar_descanso(self):
		"""Warning only: a guard whose turno changed and who did a Noite yesterday now
		starts with a Manhã today (sigos.calendario_equipas.aviso_descanso)."""
		if self.estado == "Arquivado":
			return
		from sigos.calendario_equipas import activo
		if not activo():
			return  # part of the Calendário de Equipas feature
		alterados = self._guardas_alterados()
		if not alterados:
			return
		from sigos.calendario_equipas import aviso_descanso
		hoje = getdate(nowdate())
		avisos = []
		for r in self.tabela_de_escala or []:
			if r.vigilante in alterados and getdate(r.data) == hoje:
				a = aviso_descanso(r.vigilante, hoje, r.periodo, r.turno)
				if a:
					avisos.append(a)
		if avisos:
			frappe.msgprint("<br>".join(avisos), title=_("Atenção ao Descanso"), indicator="orange")

	def _registar_mudancas_de_equipa(self):
		"""Log (Mudanca De Equipa) every guard whose team differs from the last one
		logged for them — read by the Histórico do Vigilante."""
		if not self.usa_calendario:
			return
		before = self.get_doc_before_save()
		antes = {g.vigilante: g.turno_equipa for g in (before.tab_vigilante_do_posto if before else [])}
		hoje = getdate(nowdate())
		origem = frappe.flags.get("sigos_origem_escala") or (None, None)
		for g in self.tab_vigilante_do_posto or []:
			if not (g.vigilante and g.turno_equipa) or antes.get(g.vigilante) == g.turno_equipa:
				continue
			ultima = frappe.db.get_value("Mudanca De Equipa", {"vigilante": g.vigilante}, "equipa_nova",
				order_by="creation desc")
			if ultima == g.turno_equipa:
				continue
			turno_hoje = next((r.turno for r in self.tabela_de_escala or []
				if r.vigilante == g.vigilante and getdate(r.data) == hoje), None)
			frappe.get_doc({
				"doctype": "Mudanca De Equipa", "vigilante": g.vigilante, "data": hoje,
				"equipa_anterior": ultima, "equipa_nova": g.turno_equipa, "turno_hoje": turno_hoje,
				"escala": self.name, "posto": self.posto_de_vigilancia, "regime": self.regime_do_vigilante,
				"origem_doctype": origem[0], "origem": origem[1], "utilizador": frappe.session.user,
			}).insert(ignore_permissions=True)

	# ─── Validation ────────────────────────────────────────────────────────────

	def _bloquear_mudanca_de_identidade(self):
		"""
		posto / delegação / regime are the escala's IDENTITY (its name, its generated
		rows' posto+regime, the Vigilante↔escala keystone lookup, Vaga De Posto and
		billing all key on the pair) — editing them on a saved escala silently
		desyncs all of those. Locked after the first save, same as tipo_de_escala;
		enforced here (not only in the deck) so the API/list-view can't bypass it.
		Guards move between pairs via Troca De Regime / Rotatividade / Atribuir —
		the keystone migrates the escala for them.
		"""
		before = self.get_doc_before_save()
		if not before:
			return
		campos = {
			"posto_de_vigilancia": _("Posto"),
			"delegacao": _("Delegação"),
			"regime_do_vigilante": _("Regime"),
		}
		mudados = [
			rotulo for campo, rotulo in campos.items()
			if (self.get(campo) or None) != (before.get(campo) or None)
		]
		if mudados:
			frappe.throw(
				_("Não é possível alterar <b>{0}</b> de uma escala já criada — o posto e o regime "
				  "definem a identidade da escala (calendário, cobertura, vagas, faturação).<br><br>"
				  "Para mudar um vigilante de regime ou de posto use <b>Troca De Regime</b>, "
				  "<b>Rotatividade</b> ou <b>Atribuir Vigilantes</b> — a escala acompanha o vigilante "
				  "automaticamente. Se a escala foi criada com o posto/regime errado, arquive-a e "
				  "crie uma nova.").format(", ".join(mudados)),
				title=_("Identidade da Escala Bloqueada"),
			)

	def _auto_arquivar_se_vazia(self):
		"""
		Auto-archive an active escala when its LAST guard leaves (guard list goes
		from non-empty to empty). Applies to every flow that removes guards
		(Troca De Regime, Demissão, Rotatividade, manual). A brand-new empty
		Rascunho is untouched — we only archive a transition to empty.
		"""
		if self.estado != "Activo":
			return
		if self.tab_vigilante_do_posto:
			return  # still has guards
		before = self.get_doc_before_save()
		if before and before.tab_vigilante_do_posto:
			self.estado = "Arquivado"
			frappe.msgprint(
				_("Escala <b>{0}</b> arquivada automaticamente — o último vigilante saiu.").format(
					self.name
				),
				indicator="orange",
				alert=True,
			)

	def _validar_um_por_posto(self):
		"""Only one Escala per (posto, regime)."""
		if not (self.posto_de_vigilancia and self.regime_do_vigilante):
			return
		existing = frappe.db.get_value(
			"Escala Do Vigilante",
			{
				"posto_de_vigilancia": self.posto_de_vigilancia,
				"regime_do_vigilante": self.regime_do_vigilante,
				"name": ["!=", self.name or ""],
			},
			"name",
		)
		if existing:
			frappe.throw(
				_("Já existe uma escala para o posto <b>{0}</b> no regime <b>{1}</b>: "
				  "<a href='/app/escala-do-vigilante/{2}'>{2}</a>. "
				  "Cada combinação posto + regime tem uma única escala.").format(
					self.posto_de_vigilancia, self.regime_do_vigilante, existing
				),
				title=_("Escala Duplicada"),
			)

	def _validar_um_por_delegacao(self):
		"""Only one Escala de Reserva per (delegação, regime) — the tipo_de_escala
		== "Reserva" counterpart of _validar_um_por_posto, keyed by delegação
		instead of posto since this escala has no posto at all."""
		if self.tipo_de_escala != "Reserva" or not (self.delegacao and self.regime_do_vigilante):
			return
		existing = frappe.db.get_value(
			"Escala Do Vigilante",
			{
				"tipo_de_escala": "Reserva",
				"delegacao": self.delegacao,
				"regime_do_vigilante": self.regime_do_vigilante,
				"name": ["!=", self.name or ""],
			},
			"name",
		)
		if existing:
			frappe.throw(
				_("Já existe uma escala de Reserva para a delegação <b>{0}</b> no regime <b>{1}</b>: "
				  "<a href='/app/escala-do-vigilante/{2}'>{2}</a>. "
				  "Cada combinação delegação + regime tem uma única escala de Reserva.").format(
					self.delegacao, self.regime_do_vigilante, existing
				),
				title=_("Escala de Reserva Duplicada"),
			)

	def _sincronizar_turno_por_equipa(self):
		"""
		Team rostering (Turno da Equipa): guards
		sharing a turno_equipa (Equipa A/B/C...) must always share the same turno_inicial
		— editing one member's anchor via the native grid, the bulk dialog, the sync
		button, or the API all funnel through here, so it can't be bypassed. Rows without
		turno_equipa are untouched — non-team customers see no behaviour change.
		"""
		if not self.tab_vigilante_do_posto:
			return

		before = self.get_doc_before_save()
		antes_por_nome = {g.name: g.turno_inicial for g in before.tab_vigilante_do_posto} if before else {}

		grupos = {}
		for row in self.tab_vigilante_do_posto:
			if not row.turno_equipa:
				continue
			grupos.setdefault(row.turno_equipa, []).append(row)

		for rows in grupos.values():
			valores = {r.turno_inicial for r in rows if r.turno_inicial}
			if len(valores) <= 1:
				continue  # already consistent (or all empty)

			# Whichever row's turno_inicial actually changed this save is the guard the
			# user just edited — their choice wins for the whole team.
			canonico = next(
				(r.turno_inicial for r in rows
				 if r.turno_inicial and antes_por_nome.get(r.name) != r.turno_inicial),
				None,
			)
			if not canonico:
				canonico = next(r.turno_inicial for r in rows if r.turno_inicial)

			for r in rows:
				r.turno_inicial = canonico

	def _validar_turnos(self):
		if not self.regime_do_vigilante:
			return
		try:
			regime_doc = frappe.get_doc("Regime", self.regime_do_vigilante)
		except frappe.DoesNotExistError:
			frappe.throw(_("Regime '{0}' não encontrado.").format(self.regime_do_vigilante))
			return

		validos = {r.turno for r in regime_doc.turnos}
		for i, row in enumerate(self.tab_vigilante_do_posto or [], start=1):
			if row.turno_inicial and row.turno_inicial not in validos:
				frappe.throw(
					_("Linha {0}: turno inicial '<b>{1}</b>' não existe no Regime <b>{2}</b>. "
					  "Turnos válidos: {3}").format(
						i, row.turno_inicial, self.regime_do_vigilante, ", ".join(sorted(validos))
					)
				)

	def _validar_capacidade_posto(self):
		if not self.posto_de_vigilancia:
			return
		max_vagas = frappe.db.get_value(
			"Posto De Vigilancia", self.posto_de_vigilancia, "numero_de_vagas"
		) or 0
		if not max_vagas:
			return
		nomes = {r.vigilante for r in self.tab_vigilante_do_posto if r.vigilante}
		if not nomes:
			return
		# Active Cobridor shadows co-locate with the colleague they're covering —
		# not a real second headcount (see escala_do_vigilante.deployar_cobridor).
		# Query-based (not a one-time flag) so it stays correct on every future
		# save of this escala, not just the deployment moment.
		sombras = set(frappe.get_all(
			"Vigilante",
			filters={"name": ["in", list(nomes)], "cobertura_de_posto_activa": ["is", "set"]},
			pluck="name",
		))
		n = len(nomes - sombras)
		if n > max_vagas:
			frappe.throw(
				_("A escala inclui <b>{0}</b> vigilante(s), mas o posto <b>{1}</b> tem "
				  "capacidade máxima de <b>{2}</b>.").format(n, self.posto_de_vigilancia, max_vagas),
				title=_("Capacidade do Posto Excedida"),
			)

	# ─── Generation engine ─────────────────────────────────────────────────────

	def reconciliar_escala(self):
		"""
		Roll the schedule window forward (idempotent, future-only, override-safe):
		  - drop future days for guards no longer listed
		  - drop future non-override days for guards whose turno_inicial changed
		  - generate missing days for every guard up to the horizon
		  - trim days older than the keep-buffer
		Runs when estado is Rascunho or Activo (not Arquivado).
		The daily job only rolls Activo escalas; drafts generate when edited.
		"""
		if self.estado == "Arquivado":
			return
		if not (self.regime_do_vigilante and self.data_de_inicio):
			return

		hoje = getdate(nowdate())
		horizonte = frappe.db.get_single_value("SIGOS Settings", "meses_horizonte_escala") or 2
		janela_fim = get_last_day(add_months(hoje, horizonte))
		gerar_de = max(getdate(self.data_de_inicio), hoje)

		regime_doc = frappe.get_doc("Regime", self.regime_do_vigilante)
		sequence = [
			{"turno": r.turno, "periodo": r.periodo, "e_folga": r.e_folga}
			for r in sorted(regime_doc.turnos, key=lambda x: x.idx)
		]
		if not sequence:
			return
		working = [s for s in sequence if not s["e_folga"]]

		guards = {
			g.vigilante: g.turno_inicial
			for g in self.tab_vigilante_do_posto if g.vigilante
		}
		# Turno da Equipa: a
		# label/grouping only — carried onto generated rows below, never affects which
		# turno/periodo a guard is assigned.
		equipas = {
			g.vigilante: g.turno_equipa
			for g in self.tab_vigilante_do_posto if g.vigilante
		}

		# Detect turno_inicial / turno_equipa changes
		forcar = set()
		before = self.get_doc_before_save()
		if before:
			antes = {g.vigilante: (g.turno_inicial, g.turno_equipa) for g in before.tab_vigilante_do_posto}
			for v, t in guards.items():
				if antes.get(v) != (t, equipas.get(v)):
					forcar.add(v)
		# The cycle's anchor itself moved (escala joined/left the calendar, local
		# adjustment, or the calendar was re-applied): every guard regenerates.
		if self.flags.get("regenerar_tudo") or (before and (
				int(before.get("usa_calendario") or 0) != int(self.usa_calendario or 0)
				or int(before.get("ajuste_local_dias") or 0) != int(self.ajuste_local_dias or 0))):
			forcar.update(guards)

		# Prune future rows that must be dropped
		mantidas = []
		for r in self.tabela_de_escala:
			rdata = getdate(r.data)
			if r.vigilante not in guards and rdata >= hoje:
				continue  # removed guard's future
			if r.vigilante in forcar and rdata >= hoje and not r.override:
				continue  # turno changed → regenerate
			mantidas.append(r)
		self.set("tabela_de_escala", mantidas)

		existing = {(r.vigilante, str(getdate(r.data))) for r in self.tabela_de_escala}
		anchor_date = getdate(self.data_de_inicio)
		if self.usa_calendario:
			# calendar escala: turno_inicial is the team's turno ON the reference date
			from sigos.calendario_equipas import calendario
			cal = calendario(self.regime_do_vigilante)
			if cal:
				anchor_date = cal.data_referencia

		# Generate forward
		for vig, turno_ini in guards.items():
			if not turno_ini:
				continue
			d = gerar_de
			while d <= janela_fim:
				if (vig, str(d)) not in existing:
					item = _turno_para_data(regime_doc, sequence, working, anchor_date, turno_ini, d)
					if item:
						self.append("tabela_de_escala", {
							"vigilante": vig,
							"posto": self.posto_de_vigilancia,
							"data": str(d),
							"turno": item["turno"],
							"turno_equipa": equipas.get(vig),
							"periodo": item["periodo"],
							"regime": self.regime_do_vigilante,
							"override": 0,
						})
				d = add_days(d, 1)

		self._trim_passado(hoje)
		self.gerado_ate = janela_fim

	def _trim_passado(self, hoje):
		manter = frappe.db.get_single_value("SIGOS Settings", "manter_meses_passados") or 1
		limite = get_first_day(add_months(hoje, -manter))
		mantidas = [r for r in self.tabela_de_escala if getdate(r.data) >= limite]
		self.set("tabela_de_escala", mantidas)

	def limpar_futuro(self):
		"""Remove all future, non-override rows (manual reset)."""
		hoje = getdate(nowdate())
		mantidas = [
			r for r in self.tabela_de_escala
			if getdate(r.data) < hoje or r.override
		]
		self.set("tabela_de_escala", mantidas)

	def limpar_tudo(self):
		"""
		Full reset of the GENERATED CALENDAR (manual button) — unlike limpar_futuro
		(future non-override rows only), this drops every row, past and future.
		The roster (tab_vigilante_do_posto — guards, turno_inicial, turno_equipa) is
		left untouched; this is the alternative to deleting the whole Escala just to
		rebuild the calendar from scratch. Click Gerar / Estender Escala afterwards
		to regenerate it fresh from the current roster.
		"""
		self.set("tabela_de_escala", [])
		self.gerado_ate = None


# ─── Pure date-math turno resolver ───────────────────────────────────────────

def _weekdays_between(a, b):
	"""Count weekday dates d with a <= d < b (a is index 0)."""
	if b <= a:
		return 0
	total = (b - a).days
	cnt = (total // 7) * 5
	wd = a.weekday()
	for i in range(total % 7):
		if (wd + i) % 7 < 5:
			cnt += 1
	return cnt


def _turno_para_data(regime_doc, sequence, working, anchor_date, anchor_turno, target):
	"""Return the turno dict scheduled on `target`, or None (off day)."""
	tipo = regime_doc.tipo_ciclo

	if tipo == "Rotativo":
		L = len(sequence)
		ai = next((i for i, s in enumerate(sequence) if s["turno"] == anchor_turno), 0)
		idx = (ai + (target - anchor_date).days) % L
		return sequence[idx]

	if tipo == "Dias Úteis":
		if target.weekday() >= 5 or not working:
			return None
		return working[0]

	if tipo == "Dias Úteis Alternado":
		if target.weekday() >= 5 or not working:
			return None
		dpg = regime_doc.dias_por_grupo or 5
		start = next((i for i, s in enumerate(working) if s["turno"] == anchor_turno), 0)
		wd = _weekdays_between(anchor_date, target)
		grp = (start + (wd // dpg)) % len(working)
		return working[grp]

	return None


# ─── Shared helper (used by wizard / Rotatividade / Demissao) ─────────────────

def get_escalas_com_vigilante(vigilante: str) -> list:
	"""Return active Escalas that currently have FUTURE rows for the given vigilante."""
	if not vigilante:
		return []
	hoje = nowdate()
	return frappe.db.sql(
		"""
		SELECT DISTINCT e.name, e.posto_de_vigilancia, e.regime_do_vigilante,
		       e.data_de_inicio, e.gerado_ate
		FROM `tabTabela De Escala De Vigilante` te
		JOIN `tabEscala Do Vigilante` e ON e.name = te.parent
		WHERE te.vigilante = %(vig)s
		  AND e.estado = 'Activo'
		  AND te.data >= %(hoje)s
		ORDER BY e.posto_de_vigilancia
		""",
		{"vig": vigilante, "hoje": hoje},
		as_dict=True,
	)


# ─── KEYSTONE: escala follows the guard ───────────────────────────────────────
# A single engine that moves a guard between (posto, regime) escalas. Triggered by
# the Vigilante controller whenever posto OR regime changes — so Rotatividade,
# Troca De Regime, Atribuir Vigilantes and manual edits all migrate the escala the
# same correct way. The escala doesn't care WHY the guard moved, only the pair.

def retirar_faltas_pelo_rh_das_escalas(categoria=None):
	"""Re-save every live escala still listing guards that must have none (see
	EscalaDoVigilante._retirar_faltas_pelo_rh). Returns the escalas that failed."""
	from sigos.utils import categorias_sem_escala
	categorias = [categoria] if categoria else list(categorias_sem_escala())
	if not categorias:
		return []
	falhas = []
	for nome in frappe.db.sql("""
		SELECT DISTINCT e.name FROM `tabEscala Do Vigilante` e
		JOIN `tabTab Vigilante Do Posto` t ON t.parent = e.name AND t.parenttype = 'Escala Do Vigilante'
		JOIN `tabVigilante` v ON v.name = t.vigilante
		WHERE e.estado != 'Arquivado' AND v.categoria IN %(c)s
	""", {"c": tuple(categorias)}, pluck=True):
		try:
			frappe.get_doc("Escala Do Vigilante", nome).save(ignore_permissions=True)
		except frappe.ValidationError as e:
			frappe.log_error(f"Retirar faltas pelo RH da escala {nome}: {e}", "SIGOS Escala")
			falhas.append(nome)
	return falhas


def _escala_do_par(posto, regime):
	"""Active/Rascunho escala for a (posto, regime) pair, or None."""
	if not (posto and regime):
		return None
	return frappe.db.get_value(
		"Escala Do Vigilante",
		{"posto_de_vigilancia": posto, "regime_do_vigilante": regime, "estado": ["!=", "Arquivado"]},
		"name",
	)


def _turno_inicial_livre(esc, regime):
	"""Pick a free working turno to preserve coverage; fall back to the first working turno."""
	from sigos.utils import get_regime_turno_sequence
	seq = get_regime_turno_sequence(regime)
	working = [t["turno"] for t in seq if not t.get("e_folga")]
	if not working:
		return None
	usados = {g.turno_inicial for g in esc.tab_vigilante_do_posto if g.turno_inicial}
	livres = [t for t in working if t not in usados]
	return livres[0] if livres else working[0]


def _remover_vigilante_da_escala(vigilante, posto, regime):
	nome = _escala_do_par(posto, regime)
	if not nome:
		return None
	esc = frappe.get_doc("Escala Do Vigilante", nome)
	antes = len(esc.tab_vigilante_do_posto)
	esc.set("tab_vigilante_do_posto", [
		g for g in esc.tab_vigilante_do_posto if g.vigilante != vigilante
	])
	if len(esc.tab_vigilante_do_posto) == antes:
		return None  # guard wasn't in it
	esc.save(ignore_permissions=True)  # reconcile drops their future rows; auto-archives if empty
	return nome


def obter_turno_inicial_actual(vigilante, posto, regime):
	"""
	Current turno_inicial (rotation slot) of a guard on the (posto, regime) escala,
	or None if they're not on it / no such escala exists. Callers capture this
	BEFORE removing the guard (e.g. Rotatividade, before vig.save() cascades their
	removal) so it can be carried forward to whoever replaces them — see
	migrar_escala_vigilante's turno_inicial param.
	"""
	nome = _escala_do_par(posto, regime)
	if not nome:
		return None
	return frappe.db.get_value(
		"Tab Vigilante Do Posto", {"parent": nome, "vigilante": vigilante}, "turno_inicial"
	)


def _usa_calendario(regime):
	from sigos.calendario_equipas import calendario
	return bool(calendario(regime))


def obter_equipa_actual(vigilante, posto, regime):
	"""Guard's Turno da Equipa on the (posto, regime) escala, or None."""
	nome = _escala_do_par(posto, regime)
	if not nome:
		return None
	return frappe.db.get_value(
		"Tab Vigilante Do Posto", {"parent": nome, "vigilante": vigilante}, "turno_equipa"
	)


def _adicionar_vigilante_a_escala(vigilante, posto, regime, turno_inicial=None, evitar_colisao=True,
                                  turno_equipa=None):
	nome = _escala_do_par(posto, regime)
	criada = False
	if nome:
		esc = frappe.get_doc("Escala Do Vigilante", nome)
	else:
		esc = frappe.new_doc("Escala Do Vigilante")
		esc.posto_de_vigilancia = posto
		esc.regime_do_vigilante = regime
		esc.data_de_inicio = nowdate()
		esc.estado = "Activo"
		cliente = frappe.db.get_value("Posto De Vigilancia", posto, "cliente")
		if cliente:
			esc.cliente = cliente
		criada = True

	turno_ocupado = None
	calendario = _usa_calendario(regime)
	if calendario and not any(g.vigilante == vigilante for g in esc.tab_vigilante_do_posto):
		# Calendário de Equipas: the slot IS the team. A carried turno_inicial maps to
		# its team (same at every posto); else the guard keeps their team (plain move)
		# or joins the least-filled one — EscalaDoVigilante._aplicar_calendario decides.
		# Team members legitimately share a turno_inicial, so no collision bumping.
		esc.append("tab_vigilante_do_posto", {
			"vigilante": vigilante,
			"turno_inicial": turno_inicial or None,
			"turno_equipa": None if turno_inicial else turno_equipa,
		})
		esc.save(ignore_permissions=True)
		if evitar_colisao:
			turno_ocupado = next((g.turno_inicial for g in esc.tab_vigilante_do_posto
				if g.vigilante == vigilante), None)
			if turno_ocupado:
				from sigos.security_ops.doctype.vaga_de_posto.vaga_de_posto import fechar_vaga
				fechar_vaga(posto, regime, turno_ocupado, vigilante)
		return esc.name, criada
	if not any(g.vigilante == vigilante for g in esc.tab_vigilante_do_posto):
		if turno_inicial:
			# Explicit slot (typically a vacated one carried forward from whoever this
			# guard is replacing) — trusted as-is, NOT restricted to non-folga turnos
			# like _turno_inicial_livre: a guard can legitimately inherit a folga slot.
			turno = turno_inicial
			# evitar_colisao=False (Cobridor): the guard already holding this turno_inicial
			# is NOT displaced — they're still nominally on the roster (just away/absent),
			# and the whole point is the Cobridor SHARING their exact slot, not bumping them.
			if evitar_colisao:
				colidente = next(
					(g for g in esc.tab_vigilante_do_posto if g.turno_inicial == turno), None
				)
				if colidente:
					colidente.turno_inicial = _turno_inicial_livre(esc, regime)
		else:
			turno = _turno_inicial_livre(esc, regime)
		esc.append("tab_vigilante_do_posto", {
			"vigilante": vigilante,
			"turno_inicial": turno,
		})
		turno_ocupado = turno
	esc.save(ignore_permissions=True)  # reconcile generates their rows

	if turno_ocupado and evitar_colisao:
		# Whoever lands on a posto+regime+turno slot auto-closes any open Vaga De
		# Posto for it — universal hook (Rotatividade substituto, Atribuir, manual
		# edits all funnel through here via the keystone). Skipped for a Cobridor
		# co-locating with a still-present guard: nothing was ever vacated, so
		# there's no Vaga to close.
		from sigos.security_ops.doctype.vaga_de_posto.vaga_de_posto import fechar_vaga
		fechar_vaga(posto, regime, turno_ocupado, vigilante)

	return esc.name, criada


def migrar_escala_vigilante(vigilante, old_posto, old_regime, new_posto, new_regime, turno_inicial=None,
                             evitar_colisao=True, turno_equipa=None):
	"""
	Move a guard from the (old_posto, old_regime) escala to the (new_posto, new_regime)
	escala. Pass new_posto/new_regime as None to only remove (e.g. demissão / inactive).
	turno_inicial (optional): a specific rotation slot to give them on arrival — e.g. the
	slot vacated by whoever they're replacing (see obter_turno_inicial_actual) — instead
	of the generic "first free working turno" pick.
	evitar_colisao=False only for a Cobridor deployment (see deployar_cobridor) — they
	intentionally co-locate with a still-present guard instead of displacing them.
	Returns {removido_de, adicionado_a, criada} or None when nothing changed.
	"""
	if (old_posto, old_regime) == (new_posto, new_regime):
		return None

	# Plain move between calendar escalas: the guard keeps their team (same rhythm).
	if not turno_inicial and not turno_equipa and old_posto and old_regime:
		turno_equipa = obter_equipa_actual(vigilante, old_posto, old_regime)
	removido = _remover_vigilante_da_escala(vigilante, old_posto, old_regime)
	adicionado, criada = (None, False)
	if new_posto and new_regime:
		adicionado, criada = _adicionar_vigilante_a_escala(
			vigilante, new_posto, new_regime, turno_inicial=turno_inicial, evitar_colisao=evitar_colisao,
			turno_equipa=turno_equipa,
		)

	if not (removido or adicionado):
		return None
	return {"removido_de": removido, "adicionado_a": adicionado, "criada": criada}


# ─── Escala de Reserva (delegação-scoped, no posto) ────────────────────────────
# The Reserva counterpart of the keystone above — same "escala follows the
# guard" idea, but keyed by delegação instead of (posto, regime), and never
# auto-created: unlike a real posto (where posto+regime fully determine the
# escala), there's no safe default posto-less escala to conjure up, so this is
# opt-in infrastructure HR sets up deliberately (Escala Do Vigilante,
# tipo_de_escala == "Reserva"). Triggered from Vigilante._migrar_escala_reserva_se_mudou.

def _escalas_reserva_da_delegacao(delegacao):
	"""Every non-arquivada Reserva-tipo escala for a delegação."""
	if not delegacao:
		return []
	return frappe.get_all(
		"Escala Do Vigilante",
		filters={"tipo_de_escala": "Reserva", "delegacao": delegacao, "estado": ["!=", "Arquivado"]},
		pluck="name",
	)


def remover_vigilante_da_escala_reserva(vigilante, delegacao):
	"""Remove a guard from whatever Reserva escala(s) they're on for `delegacao`
	— used when a guard leaves Reserva, or moves to a different delegação while
	still in Reserva. Silent no-op if none found or they weren't in it."""
	removido = None
	for nome in _escalas_reserva_da_delegacao(delegacao):
		esc = frappe.get_doc("Escala Do Vigilante", nome)
		antes = len(esc.tab_vigilante_do_posto)
		esc.set("tab_vigilante_do_posto", [
			g for g in esc.tab_vigilante_do_posto if g.vigilante != vigilante
		])
		if len(esc.tab_vigilante_do_posto) != antes:
			esc.save(ignore_permissions=True)
			removido = nome
	return removido


def adicionar_vigilante_a_escala_reserva(vigilante, delegacao, turno_inicial=None):
	"""
	Add a guard to their delegação's Reserva-tipo escala, if EXACTLY one exists.
	Never auto-creates one (see module note above). turno_inicial (optional): the
	guard's just-vacated real turno (obter_turno_inicial_actual) — reused as-is
	ONLY if that exact Turno also exists in the Reserva escala's own Regime
	sequence (continuity); otherwise falls back to the generic "first free
	working turno" pick, same collision-avoidance as the real-posto engine.

	Returns (nome_da_escala_ou_None, aviso_ou_None) — `aviso` is a user-facing
	message for the ambiguous case (more than one Reserva escala for this
	delegação); the caller (Vigilante) surfaces it via msgprint. No escala at
	all is NOT a warning — most delegações won't have one set up, and that's
	fine, the guard just enters Reserva without turno-weighted faltas tracking.
	"""
	nomes = _escalas_reserva_da_delegacao(delegacao)
	if len(nomes) > 1:
		return None, _(
			"Existem <b>{0}</b> Escalas de Reserva para a delegação <b>{1}</b> — "
			"não é possível escolher automaticamente. Adicione o vigilante "
			"manualmente à escala correcta."
		).format(len(nomes), delegacao)
	if not nomes:
		return None, None

	esc = frappe.get_doc("Escala Do Vigilante", nomes[0])
	if any(g.vigilante == vigilante for g in esc.tab_vigilante_do_posto):
		return esc.name, None  # already on it

	turno = None
	if turno_inicial:
		validos = {r.turno for r in frappe.get_cached_doc("Regime", esc.regime_do_vigilante).turnos}
		if turno_inicial in validos:
			turno = turno_inicial

	if _usa_calendario(esc.regime_do_vigilante):
		pass  # team escala: _aplicar_calendario maps the carried slot / picks a team
	elif not turno:
		turno = _turno_inicial_livre(esc, esc.regime_do_vigilante)
	elif any(g.turno_inicial == turno for g in esc.tab_vigilante_do_posto):
		# Carried-over slot collides with someone already on it — bump THEM to a
		# free slot instead of silently overlapping two guards on the same turno,
		# same rule _adicionar_vigilante_a_escala applies for real postos.
		colidente = next(g for g in esc.tab_vigilante_do_posto if g.turno_inicial == turno)
		colidente.turno_inicial = _turno_inicial_livre(esc, esc.regime_do_vigilante)

	esc.append("tab_vigilante_do_posto", {"vigilante": vigilante, "turno_inicial": turno})
	esc.save(ignore_permissions=True)
	return esc.name, None


# ─── Cobridor (temporary named-cover deployment) ───────────────────────────────
# A Cobridor is a Reserva guard deployed onto ONE specific colleague's exact
# posto+regime+turno for the duration of the colleague's absence — Licença,
# Suspensão/Investigação, or any other reason (Cobertura De Posto.tipo_cobertura)
# — the covered guard's own row is never touched by the trigger flow (Pedido De
# Licença/Processo Disciplinar never save the Vigilante doc), so both rows
# coexist sharing one turno_inicial. See Cobertura De Posto for the record that
# drives this, including the "Efectivar" outcome where the Cobridor becomes the
# permanent holder instead of reverting.

def deployar_cobridor(vigilante_cobridor, cobertura, posto, regime, turno_inicial):
	"""
	Deploy a Reserva guard as a Cobridor onto (posto, regime, turno_inicial) —
	the exact slot of the colleague they're covering — WITHOUT displacing them.
	Mirrors Rotatividade's substituto deployment, plus the two markers that make
	the "Activo but shadow" distinction survive across requests: status flips to
	Activo (so pool-exclusion queries filtering status='Reserva' exclude them for
	free), and cobertura_de_posto_activa records why (read by
	EscalaDoVigilante._validar_capacidade_posto, Vigilante._validar_capacidade_posto,
	atualizar_ocupacao_posto and Faturacao Mensal's billing query, so none of them
	double-count this guard against the real posto headcount — until Cobertura De
	Posto.efectivar() clears it, at which point they become a real headcount).
	"""
	from sigos.utils import categorias_sem_escala
	sub = frappe.get_doc("Vigilante", vigilante_cobridor)
	if sub.categoria in categorias_sem_escala():
		frappe.throw(_("<b>{0}</b> ({1}) não entra em escalas, por isso não pode ser Cobridor.").format(
			sub.nome_completo or sub.name, sub.categoria))
	sub.posto_de_vigilancia = posto
	if sub.regime_do_vigilante != regime:
		sub.regime_do_vigilante = regime
		sub.flags.via_troca_regime = True  # deployment, not an arbitrary regime change
	sub.status = "Activo"
	sub.cobertura_de_posto_activa = cobertura
	sub.flags.turno_inicial_preferido = turno_inicial
	sub.flags.via_cobridor = True  # read by Vigilante._migrar_escala_se_mudou / _validar_capacidade_posto
	sub.save(ignore_permissions=True)


def reverter_cobridor(vigilante_cobridor):
	"""Send a deployed Cobridor back to Reserva, carrying their vacated turno
	into the delegação's Reserva escala when one exists — same continuity
	Vigilante._mudar_estado_operacional gives a guard sent to Reserva normally.
	The covered guard's own row/future rows are untouched (removal below is
	keyed by vigilante name, not turno_inicial). NOT called when a Cobertura is
	Efectivada instead of Concluída/Cancelada — the Cobridor stays deployed."""
	sub = frappe.get_doc("Vigilante", vigilante_cobridor)
	if sub.status != "Activo" or not (sub.posto_de_vigilancia and sub.regime_do_vigilante):
		return

	turno_vago = obter_turno_inicial_actual(
		vigilante_cobridor, sub.posto_de_vigilancia, sub.regime_do_vigilante
	)
	if turno_vago:
		sub.flags.turno_inicial_preferido = turno_vago

	from sigos.security_ops.doctype.vigilante.vigilante import limpar_campos_operacionais
	sub.status = "Reserva"
	limpar_campos_operacionais(sub)
	sub.cobertura_de_posto_activa = None
	sub.save(ignore_permissions=True)
