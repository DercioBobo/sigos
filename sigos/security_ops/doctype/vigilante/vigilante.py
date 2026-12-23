import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, getdate, today

# Statuses that require an active Employee record
_REQUER_EMPLOYEE = frozenset({"Pre-Adimissão", "Activo", "Reserva", "Abandono de Posto", "Doente",
	"Suspenso Preventivamente", "Inactivo", "Demitido"})

# Canonical Vigilante → Employee status map (single source of truth, shared with sync.py)
# "Reserva" = benched/available (posto closed) — still employed, so Employee stays Active.
# "Abandono de Posto" = Presunção de Abandono open (sigos.abandono) — off posto + escala,
# salary frozen, still employed until the process concludes, so also Active.
VIGILANTE_TO_EMP_STATUS = {
	"Pre-Adimissão RH": "Active",
	"Pre-Adimissão":    "Active",
	"Activo":            "Active",
	"Reserva":          "Active",
	"Abandono de Posto": "Active",
	# "Doente" = on sick leave (Baixa Médica, sigos.doenca) — off posto + escala, still
	# employed (paid by INSS, left out of the company payroll meanwhile).
	"Doente":           "Active",
	# "Suspenso Preventivamente" = taken off the posto by CCO from a Participação while
	# the Jurista works the process (sigos.suspensao) — still employed.
	"Suspenso Preventivamente": "Active",
	"Inactivo":         "Suspended",
	"Demitido":         "Left",
}

# Fields released when a guard is benched/suspended (Reserva/Inactivo) — Categoria AND
# Delegação are deliberately left standing. Delegação in particular survives a bench:
# it's the guard's "home" delegation, not tied to the posto/contract they're leaving,
# so a Reserva/Inactivo move (temporary, still employed) must never blank it out — only
# an actual Demissão does (handled separately, in demissao.py's own on_submit) or a
# Rotatividade that deliberately transfers the guard to a different delegação (which
# assigns the NEW value directly, it never routes through this clear-all). Shared by
# every path that can send a guard to Reserva/Inactivo (this doctype's own action
# buttons AND Rotatividade's "Enviar para Reserva" branch) so they can never drift into
# clearing different subsets. The Employee side follows automatically —
# sync.vigilante_to_employee mirrors these fields fill-and-clear (see sync._mirror).
CAMPOS_OPERACIONAIS_RESERVA = (
	"posto_de_vigilancia", "nome_do_posto", "tipo_de_posto",
	"regime_do_vigilante", "tipo_de_vigilante",
	"projecto", "cliente", "nome_do_projecto",
)


# Statuses whose salary is frozen while in them (no Payroll Entry, no Salary Slip):
# a known abandonment (Presunção open) and sick leave (paid by INSS). Applied and
# lifted automatically by Vigilante._congelar_por_estado.
_ESTADOS_SALARIO_CONGELADO = {
	"Abandono de Posto": "Abandono de Posto",
	"Doente": "Doente (Baixa Médica — pago pelo INSS)",
	# only when that case's remuneração is "Salário Congelado" (see _congela_neste_estado)
	"Suspenso Preventivamente": "Suspensão Preventiva",
}


def limpar_campos_operacionais(vig):
	"""Release posto/contrato/regime/tipo (NOT delegação — see CAMPOS_OPERACIONAIS_RESERVA)
	on a Vigilante doc in memory (caller still has to .save())."""
	for f in CAMPOS_OPERACIONAIS_RESERVA:
		vig.set(f, None)


@frappe.whitelist()
def projecto_desbloqueado():
	"""SIGOS Settings: Projecto temporarily open for every vigilante (e.g. for an import)."""
	return frappe.utils.cint(frappe.db.get_single_value("SIGOS Settings", "desbloquear_projecto_vigilante"))


def _inicio_periodo_actual():
	from sigos.payroll_ext.previsao_salario import periodo_actual
	return periodo_actual()[0]


@frappe.whitelist()
def admissao_tardia(data_admissao):
	"""Admission dated before the current payroll period (dia_corte_folha) — the
	guard was hired earlier but only registered now. Whitelisted for the form."""
	return bool(data_admissao) and getdate(data_admissao) < _inicio_periodo_actual()


class Vigilante(Document):

	def before_insert(self):
		self._calcular_idade()
		self._auto_admitir_sem_rh()

	def before_save(self):
		self._calcular_idade()

	def validate(self):
		self._projecto_do_posto()               # before anything that reads the contract (salary…)
		self._validar_data_admissao()           # required before admission/Employee creation
		self._gerar_mecanografico()             # on admission, if automatic
		self._bloquear_mecanografico_duplicado()  # hard stop — before an Employee gets created for a dupe
		self._validar_uniforme_admissao_tardia()  # RH decision, before the Employee (and the seed) exist
		self._criar_employee_se_necessario()    # must run before the link check
		self._auto_activar_com_posto()
		self._validar_status_com_posto()
		self._carimbar_abandono()
		self._congelar_por_estado()
		self._validar_capacidade_posto()
		self._validar_link_employee()
		self._guardar_mudanca_regime()
		self._aplicar_salario_padrao_reserva()
		self._reter_salario_mais_alto()
		self._avisar_duplicado_por_documento()

	def _projecto_do_posto(self):
		"""The posto decides the contract. Projecto is only filled by hand when there's no
		posto, or the posto has no contract (posto interno) — cliente then follows it.

		While SIGOS Settings.desbloquear_projecto_vigilante is on, a projecto typed or
		imported wins over the posto's, and changes ONLY the projecto (no salary). Locked
		again, it stays until the guard changes posto or the posto changes contract."""
		antes = self.get_doc_before_save()
		mudou_posto = not antes or antes.posto_de_vigilancia != self.posto_de_vigilancia
		mudou_projecto = self.projecto != (antes.projecto if antes else None)
		do_posto = self.posto_de_vigilancia and frappe.db.get_value(
			"Posto De Vigilancia", self.posto_de_vigilancia, "project")
		if do_posto:
			if self.projecto and mudou_projecto and projecto_desbloqueado():
				self.flags.so_projecto = not mudou_posto
			else:
				self.projecto = do_posto if mudou_posto else (antes.projecto or do_posto)
		elif antes and mudou_posto and not mudou_projecto:
			self.projecto = None  # left that posto, so its contract too
		elif antes and mudou_projecto and not mudou_posto and projecto_desbloqueado():
			self.flags.so_projecto = True
		proj = self.projecto and frappe.db.get_value(
			"Project", self.projecto, ["project_name", "customer"], as_dict=True)
		self.nome_do_projecto = proj.project_name if proj else None
		if proj:
			self.cliente = proj.customer
		elif not self.posto_de_vigilancia:
			self.cliente = None

	def on_update(self):
		self._registar_congelamento_auto()
		self._fechar_presuncao_se_saiu()
		self._fechar_baixa_se_saiu()
		self._fechar_suspensao_se_saiu()
		self._atualizar_ocupacao_postos()
		self._migrar_escala_se_mudou()
		self._seed_salario_base()
		self._seed_deducao_uniforme()

	def _aplicar_salario_padrao_reserva(self):
		"""
		A vigilante created (or first activated) directly into Reserva — never
		having held a real posto — has no contract/regime to resolve a base
		from, so would otherwise fall through to Categoria/Salário Mínimo.
		SIGOS Settings.salario_base_padrao_reserva gives HR a dedicated default
		for exactly this case. Only fires when there is NO prior submitted SSA
		at all (a genuinely first-ever salary) and no value already set
		(manual override or an earlier freeze) — an existing salary is never
		overwritten. Marked salario_retido_automaticamente so a later real
		posto assignment releases it automatically, same as any other
		Reserva-held value (see _reter_salario_mais_alto). The same default is
		also available on demand via the "Repor Salário Padrão de Reserva"
		button (sigos.api.repor_salario_padrao_reserva), for any vigilante
		currently in Reserva, not just first-timers.
		"""
		if self.status != "Reserva" or not self.funcionario:
			return

		from frappe.utils import flt
		if flt(self.salario_base_manual) > 0:
			return  # already has a value — don't overwrite

		padrao = flt(frappe.db.get_single_value("SIGOS Settings", "salario_base_padrao_reserva"))
		if padrao <= 0:
			return

		if frappe.db.exists("Salary Structure Assignment", {"employee": self.funcionario, "docstatus": 1}):
			return  # already has real salary history — not a first-timer

		self.salario_base_manual = padrao
		self.salario_retido_automaticamente = 1

	def _reter_salario_mais_alto(self):
		"""
		A move between two real assignments (posto change, regime change, or
		into/out of Reserva) never LOWERS base pay by itself — the guard keeps
		earning at least whatever they already earn. It CAN go UP: if the new
		posto/regime's own contract rate beats the guard's current top salary,
		that higher rate applies — a move to a better-paying posto is a real
		raise, not something to suppress. Base pay only ever DROPS through a
		deliberate action ("Definir Salário", Ajuste de Salários, or a
		contract-driven bulk apply) — never as a side effect of a rotation.

		Applies uniformly across a Reserva stint too: a guard benched after
		posto A and later placed on posto B keeps posto A's rate as a floor —
		posto B's own (possibly lower) rate is not a "fresh start" that can pay
		them less. Only the guard's own top salary and the new posto/regime's
		rate are compared; the higher one wins.

		Entering/staying in Reserva itself can only ever FLOOR, never raise via
		a categoria default: there's no real posto there, so the Categoria's
		global rate (meant to price an actual assignment for customers who bill
		by categoria, not by project) must not read as "the new posto's own
		rate" and bump pay up. Only Salário Mínimo Padrão (a real wage floor
		that applies to anyone employed) can still raise pay on a Reserva move —
		see the `usar_categoria` flag on _resolver_salario_contrato.

		salario_retido_automaticamente distinguishes a value THIS method wrote
		from one RH deliberately set via "Definir Salário": only our own value
		is ever touched here — an RH override is never overwritten, in either
		direction. Only the base salary is affected — subsídios are unrelated.
		Opt-out: SIGOS Settings.reter_salario_base_em_rotatividade (when off,
		base always resolves fresh from the new posto/regime, up or down).
		"""
		if self.status not in ("Activo", "Reserva") or not self.funcionario:
			return

		before = self.get_doc_before_save()
		if not before or before.status not in ("Activo", "Reserva"):
			return  # new doc, or first-ever assignment — nothing to floor from

		mudou = (
			(before.projecto != self.projecto and not self.flags.so_projecto)
			or before.regime_do_vigilante != self.regime_do_vigilante
			or before.status != self.status
		)
		if not mudou:
			return

		if frappe.db.get_single_value("SIGOS Settings", "reter_salario_base_em_rotatividade") == 0:
			return

		from frappe.utils import flt
		from sigos.api import _resolver_salario_contrato
		from sigos.timeline import registar

		# An RH-set override already persists through any project/regime change
		# on its own — leave it untouched, in either direction.
		tem_override_rh = flt(self.salario_base_manual) > 0 and not self.salario_retido_automaticamente
		if tem_override_rh:
			return

		ultima_ssa = frappe.get_all(
			"Salary Structure Assignment",
			filters={"employee": self.funcionario, "docstatus": 1},
			fields=["base"],
			order_by="from_date desc",
			limit=1,
		)
		topo_anterior = flt(ultima_ssa[0].base) if ultima_ssa else 0
		if topo_anterior <= 0:
			return

		novo_resolvido = flt(_resolver_salario_contrato({
			"projecto": self.projecto,
			"regime_do_vigilante": self.regime_do_vigilante,
			"categoria": self.categoria,
		}, usar_categoria=(self.status == "Activo")))
		alvo = max(topo_anterior, novo_resolvido)

		if flt(self.salario_base_manual) == alvo and self.salario_retido_automaticamente:
			return  # already at the right value

		self.salario_base_manual = alvo
		self.salario_retido_automaticamente = 1
		if alvo > topo_anterior:
			registar(self.name, _(
				"Salário base actualizado para <b>{0}</b> — o novo posto/regime paga mais."
			).format(frappe.format_value(alvo, {"fieldtype": "Currency"})))
		else:
			registar(self.name, _(
				"Salário base mantido em <b>{0}</b> — mudança de posto/regime/Reserva não reduz "
				"automaticamente o salário base."
			).format(frappe.format_value(alvo, {"fieldtype": "Currency"})))

	def _seed_salario_base(self):
		"""
		Auto-assign the contract/regime base salary to a newly-onboarded or
		re-deployed guard's Salary Structure Assignment. Fires for Activo or
		Reserva guards with a Funcionário when the relevant fields actually
		changed — Reserva is included so a first-timer's
		salario_base_padrao_reserva (or a retained value from
		_reter_salario_mais_alto) actually lands on a Salary Structure
		Assignment, not just the Vigilante field; it's idempotent (no-op if the
		SSA already matches) and silent so a missing default structure or any
		error never blocks the guard's save.
		"""
		if self.status not in ("Activo", "Reserva") or not self.funcionario:
			return

		before = self.get_doc_before_save()
		mudou = (
			before is None
			or before.funcionario != self.funcionario
			or before.regime_do_vigilante != self.regime_do_vigilante
			or (before.projecto != self.projecto and not self.flags.so_projecto)
			or before.status != self.status
			or before.salario_base_manual != self.salario_base_manual
		)
		if not mudou:
			return

		try:
			from sigos.api import aplicar_salario_base
			aplicar_salario_base(vigilante=self.name, silent=True)
		except Exception as e:
			frappe.log_error(f"seed salario base {self.name}: {e}", "SIGOS Salario Base")

	def _seed_deducao_uniforme(self):
		"""
		Auto-create the "Uniforme" Outras Deducoes the moment a brand-new guard gets
		their Employee (see _criar_employee_se_necessario) — the uniform cost is
		owed from day one, not something RH has to remember to key in by hand.
		Fires exactly once per guard: gated on funcionario going from unset to set
		(the real onboarding transition, not a later posto/regime move), with a
		defensive existence check in case on_update ever re-fires for the same
		save. Same defaults ("Uniforme" / valor_padrao_uniforme / meses_padrao_uniforme
		in SIGOS Settings) Outras Deducoes' own form prefills when that component is
		picked by hand — see outras_deducoes.js's _ded_aplicar_valores_uniforme.
		Silent: a missing/misconfigured componente_uniforme, or any insert error,
		must never block the guard's own save.
		"""
		if not self.funcionario:
			return
		before = self.get_doc_before_save()
		if before and before.funcionario:
			return  # not the onboarding transition — already had a Funcionário

		if self.uniforme_admissao_tardia == "Não Criar":
			# late admission, RH chose not to — leave the who/why on the timeline
			self.add_comment("Comment", _("Dedução de Uniforme não criada (admissão tardia). Motivo: {0}").format(
				frappe.utils.escape_html(self.motivo_sem_uniforme or "")))
			return

		try:
			from frappe.utils import cint, flt
			componente = frappe.db.get_single_value("SIGOS Settings", "componente_uniforme") or "Uniforme"
			valor = flt(frappe.db.get_single_value("SIGOS Settings", "valor_padrao_uniforme")) or 3240
			meses = cint(frappe.db.get_single_value("SIGOS Settings", "meses_padrao_uniforme")) or 6
			if valor <= 0 or meses <= 0:
				return
			if frappe.db.exists("Outras Deducoes", {"funcionario": self.funcionario, "tipo": componente}):
				return

			doc = frappe.get_doc({
				"doctype": "Outras Deducoes",
				"funcionario": self.funcionario,
				"tipo": componente,
				"tipo_de_pagamento": "Em Prestações",
				"valor_a_pagar": valor,
				"meses_a_pagar": meses,
				# start of the current payroll period, not today(): _add_deducoes only
				# picks it up when data_de_inicio <= the slip's start_date, so today()
				# mid-period silently skipped the first month
				"data_de_inicio": _inicio_periodo_actual(),
				"descricao": _("Dedução automática de Uniforme — gerada na admissão."),
			})
			doc.flags.inicio_no_periodo_actual = True  # may fall in the previous calendar month (dia_corte)
			doc.insert(ignore_permissions=True)
			doc.submit()
		except Exception as e:
			frappe.log_error(f"seed deducao uniforme {self.name}: {e}", "SIGOS Dedução Uniforme")

	# ─── Keystone: escala follows the guard ──────────────────────────────────────

	def _migrar_escala_se_mudou(self):
		"""
		When the guard's posto OR regime changes, migrate them between escalas.
		Universal — fires for Rotatividade, Troca De Regime, Atribuir, manual edits.
		A guard is only ADDED to the new escala when Activo with a posto+regime;
		otherwise (demitido / inactivo / no posto) they are just removed from the old.
		Also runs the Reserva-escala counterpart (delegação-scoped, no posto) —
		see _migrar_escala_reserva_se_mudou, called unconditionally below since its
		own trigger condition (entering/leaving Reserva) is independent of the
		posto/regime-change gate this real-escala migration short-circuits on.
		"""
		before = self.get_doc_before_save()
		if not before:
			return

		# Categorias whose faltas RH marks have no escala: joining one takes the guard
		# off theirs, leaving it puts them back on their posto's.
		from sigos.utils import categorias_sem_escala
		categorias = categorias_sem_escala()
		sem_antes, sem_agora = before.categoria in categorias, self.categoria in categorias

		self._migrar_escala_reserva_se_mudou(before, sem_antes, sem_agora)

		old_posto, old_regime = before.posto_de_vigilancia, before.regime_do_vigilante
		new_posto, new_regime = self.posto_de_vigilancia, self.regime_do_vigilante

		# Trigger on posto/regime change OR on activeness change (e.g. demissão:
		# status leaves Activo with same posto, so they must be pulled from the escala).
		posto_regime_mudou = (old_posto, old_regime) != (new_posto, new_regime)
		activo_mudou = (before.status == "Activo") != (self.status == "Activo")
		if not (posto_regime_mudou or activo_mudou or sem_antes != sem_agora):
			return
		if sem_antes:
			old_posto, old_regime = None, None  # they were on none

		# Only place the guard into a new escala if they are active and assigned.
		# escala_modo == "sem_escala" (set by Troca De Regime "Deixar sem escala") forces
		# a remove-only migration: the guard leaves the old escala but joins none.
		if sem_agora or self.flags.get("escala_modo") == "sem_escala":
			destino = (None, None)
		elif self.status == "Activo" and new_posto and new_regime:
			destino = (new_posto, new_regime)
		else:
			destino = (None, None)

		from sigos.security_ops.doctype.escala_do_vigilante.escala_do_vigilante import (
			migrar_escala_vigilante,
		)
		# Optional carry-forward slot (e.g. Rotatividade handing a substitute the exact
		# rotation position vacated by the guard they're replacing) — see
		# escala_do_vigilante.obter_turno_inicial_actual.
		turno_inicial = self.flags.get("turno_inicial_preferido")
		# via_cobridor (set by escala_do_vigilante.deployar_cobridor): this guard is
		# intentionally co-locating with the colleague they're covering, not
		# displacing them — skip the normal collision-avoidance.
		via_cobridor = bool(self.flags.get("via_cobridor"))
		migrar_escala_vigilante(
			self.name, old_posto, old_regime, destino[0], destino[1], turno_inicial=turno_inicial,
			evitar_colisao=not via_cobridor,
		)

	def _migrar_escala_reserva_se_mudou(self, before, sem_antes=False, sem_agora=False):
		"""
		Reserva-escala (delegação-scoped, no posto — Escala Do Vigilante
		tipo_de_escala == "Reserva") membership follows Reserva status the same
		way a real escala follows posto/regime. Entering Reserva adds the guard
		to their delegação's Reserva escala (if exactly one exists — never
		auto-created); leaving Reserva, or changing delegação while STILL in
		Reserva, removes them from the old one. Silent no-op whenever there's no
		Reserva escala for a delegação (most won't have one); warns when there's
		more than one (ambiguous — needs a manual pick).
		"""
		# On a Reserva escala = in Reserva AND in a categoria that has escalas.
		estava = before.status == "Reserva" and not sem_antes
		esta = self.status == "Reserva" and not sem_agora
		entrou_reserva = esta and not estava
		saiu_reserva = estava and not esta
		delegacao_mudou_em_reserva = (
			estava and esta
			and before.delegacao != self.delegacao
		)
		if not (entrou_reserva or saiu_reserva or delegacao_mudou_em_reserva):
			return

		from sigos.security_ops.doctype.escala_do_vigilante.escala_do_vigilante import (
			adicionar_vigilante_a_escala_reserva, remover_vigilante_da_escala_reserva,
		)

		if (saiu_reserva or delegacao_mudou_em_reserva) and before.delegacao:
			remover_vigilante_da_escala_reserva(self.name, before.delegacao)

		if (entrou_reserva or delegacao_mudou_em_reserva) and self.delegacao:
			# Carry over the guard's just-vacated real turno when possible — set by
			# whoever put them in Reserva (Rotatividade, or Vigilante's own
			# _mudar_estado_operacional) via the same turno_inicial_preferido flag
			# the real-escala migration above reuses for substitutes.
			turno_vago = self.flags.get("turno_inicial_preferido")
			_, aviso = adicionar_vigilante_a_escala_reserva(self.name, self.delegacao, turno_inicial=turno_vago)
			if aviso:
				frappe.msgprint(aviso, indicator="orange", alert=True)

	# ─── Auto-admission (customer-specific) ────────────────────────────────────────

	def _auto_admitir_sem_rh(self):
		"""
		Customer-specific (SIGOS Settings.admissao_automatica_activo): skip the
		Admitir (RH) gate entirely so Operações can create-and-activate a Vigilante
		end to end. Only touches a brand-new doc still at the default Pre-Adimissão
		RH status — fills in the one field (Data de Admissão) that's mandatory to
		get past _validar_data_admissao, then Employee creation happens exactly as
		it always has (_criar_employee_se_necessario, triggered by status alone).
		RH-only fields (banking, INSS, salário, empresa) are untouched and stay
		permlevel-2-locked to Aprovador RH — this only removes the button click,
		not the field protection.
		"""
		if not frappe.db.get_single_value("SIGOS Settings", "admissao_automatica_activo"):
			return
		if self.status != "Pre-Adimissão RH":
			return
		self.status = "Pre-Adimissão"
		if not self.data_admissao:
			self.data_admissao = today()

	# ─── Auto-activation ─────────────────────────────────────────────────────────

	def _auto_activar_com_posto(self):
		"""
		Assigning a posto to an admitted OR reserve guard (with a Funcionário) promotes
		them to Activo automatically — this is how a Reserva guard is re-deployed.
		Keeps occupation counters correct (only Activo guards are counted).
		"""
		if (
			self.status in ("Pre-Adimissão", "Reserva")
			and self.posto_de_vigilancia
			and self.funcionario
		):
			self.status = "Activo"

	# ─── Validation ────────────────────────────────────────────────────────────

	def _validar_uniforme_admissao_tardia(self):
		"""
		A guard admitted before the current payroll period but only now keyed into
		the system (RH forgot) may already have had the uniform settled outside it —
		the automatic Uniforme deduction (_seed_deducao_uniforme) must not just fire
		blindly. RH has to decide on the admission itself: create it anyway, or not
		create it with a mandatory reason (kept on the timeline). Only on the
		onboarding transition — same gate as _criar_employee_se_necessario.
		"""
		if self.funcionario or self.status not in ("Pre-Adimissão", "Activo"):
			return
		if frappe.flags.in_import or frappe.flags.in_patch:
			return  # bulk loads of historical guards: nobody to ask, keep the old behaviour
		if not admissao_tardia(self.data_admissao):
			self.uniforme_admissao_tardia = self.motivo_sem_uniforme = None
			return
		if not self.uniforme_admissao_tardia:
			frappe.throw(
				_("A Data de Admissão (<b>{0}</b>) é anterior ao período de folha actual. Indique em "
				  "<b>Dedução de Uniforme (admissão tardia)</b> se a dedução de Uniforme deve ser criada.").format(
					frappe.format(self.data_admissao, {"fieldtype": "Date"})),
				title=_("Admissão Tardia — Uniforme"),
			)
		if self.uniforme_admissao_tardia == "Não Criar" and not (self.motivo_sem_uniforme or "").strip():
			frappe.throw(_("Indique o motivo para não criar a dedução de Uniforme."),
				title=_("Admissão Tardia — Uniforme"))

	def _validar_data_admissao(self):
		"""
		Data de Admissão must be set before RH admits (status leaves 'Pre-Adimissão RH').
		It becomes the Employee's Date of Joining, so an empty value would force a
		fallback to today() — RH must enter the real admission date.
		"""
		if self.status in _REQUER_EMPLOYEE and not self.data_admissao:
			frappe.throw(
				_("Preencha a <b>Data de Admissão</b> antes de admitir o vigilante — "
				  "é a data de início (Date of Joining) do Funcionário."),
				title=_("Data de Admissão Obrigatória"),
			)

	def _gerar_mecanografico(self):
		"""SIGOS Settings.mecanografico_automatico: number a guard being admitted — same
		moment as _criar_employee_se_necessario, so a candidate RH never admits doesn't
		use one up."""
		self.mecanografico = (self.mecanografico or "").strip() or None
		if self.mecanografico or self.funcionario or self.status not in ("Pre-Adimissão", "Activo"):
			return
		from sigos.mecanografico import automatico, gerar_proximo

		if automatico():
			self.mecanografico = gerar_proximo()

	def _bloquear_mecanografico_duplicado(self):
		"""
		Hard stop — unlike _avisar_duplicado_por_documento below (numero_documento)
		and the form's fuzzy-name hint (buscar_vigilantes_similares in api.py),
		which are both advisory only, mecanografico is the guard's permanent
		personnel number and is mirrored 1:1 onto Employee.custom_mecanografico
		(sync.py) plus used as the VIG<->FUNC number mirror at Employee creation.
		Two Vigilantes sharing one would make payroll/HR reports and that mirror
		ambiguous, so this actually blocks the save (checked across ALL statuses,
		including Demitido — a departed guard's number is not up for reuse).
		"""
		if not self.mecanografico:
			return
		outro = frappe.db.get_value(
			"Vigilante",
			{"mecanografico": self.mecanografico, "name": ["!=", self.name or "__new__"]},
			["name", "nome_completo"],
		)
		if outro:
			frappe.throw(
				_("Já existe um vigilante com o número mecanográfico <b>{0}</b> — "
				  "<b>{1}</b> ({2}). Cada vigilante deve ter um número mecanográfico único.")
				.format(self.mecanografico, outro[1], outro[0]),
				title=_("Número Mecanográfico Duplicado"),
			)
		# Administrativos share the same numbers (they only have the Employee).
		if self.has_value_changed("mecanografico"):
			from sigos.mecanografico import validar_unico_em_employee

			validar_unico_em_employee(self.mecanografico, self.funcionario, self.name)

	def _guardar_mudanca_regime(self):
		"""
		Block direct regime changes once the guard is scheduled. Regime drives the
		Escala (one per posto+regime); changing it here would orphan the guard in an
		escala built for the old regime. Changes must go through 'Troca De Regime',
		which migrates the escala properly. Initial set (onboarding) is allowed.
		"""
		before = self.get_doc_before_save()
		if not before:
			return  # new doc — initial regime is fine
		if before.regime_do_vigilante == self.regime_do_vigilante:
			return  # unchanged
		if self.status != "Activo":
			return  # only active scheduled guards are protected (demissão/inactive may clear regime)
		if self.flags.get("via_troca_regime"):
			return  # the Troca De Regime flow set this — allow

		from sigos.security_ops.doctype.escala_do_vigilante.escala_do_vigilante import (
			get_escalas_com_vigilante,
		)
		if get_escalas_com_vigilante(self.name):
			frappe.throw(
				_("Não altere o <b>Regime</b> directamente aqui — o vigilante está numa "
				  "escala activa. Use o documento <b>Troca De Regime</b>, que migra a escala "
				  "corretamente e mantém tudo consistente."),
				title=_("Use Troca De Regime"),
			)

	def _validar_link_employee(self):
		"""Enforce Employee link and status consistency for every operational status."""
		if self.status not in _REQUER_EMPLOYEE:
			return

		if not self.funcionario:
			frappe.throw(
				_("Vigilante em estado <b>{0}</b> exige um Funcionário (Employee) associado. "
				  "Use o botão <b>Admitir (RH)</b> para criar o registo.").format(self.status),
				title=_("Funcionário Obrigatório"),
			)

		if not frappe.db.exists("Employee", self.funcionario):
			frappe.throw(
				_("O Funcionário <b>{0}</b> não existe. Verifique o campo Funcionário.").format(
					self.funcionario
				),
				title=_("Funcionário Inválido"),
			)

		# One Employee ↔ one Vigilante. Nothing stopped a second guard from pointing
		# at the same Employee (Duplicar on the form copied funcionario; a Data Import
		# can set it too) — both then fed the same payroll/escala/faltas history.
		# Only when the link is new/changed: pairs that already exist must not freeze
		# every save of those guards — they're listed in Saúde (funcionario_partilhado).
		if self.is_new() or self.has_value_changed("funcionario"):
			self._validar_funcionario_unico()

		# Status consistency — auto-correct the Employee side; only warn user when
		# the divergence is severe (Active employee being marked as Demitido vigilante
		# or vice-versa) so they know something is being fixed.
		expected = VIGILANTE_TO_EMP_STATUS.get(self.status)
		if expected:
			current = frappe.db.get_value("Employee", self.funcionario, "status")
			if current != expected:
				updates = {"status": expected}
				# Reactivating a previously-Left employee (readmissão): clear the stale
				# leaving date too, so HR/payroll stop treating them as gone.
				if expected == "Active" and current == "Left":
					updates["relieving_date"] = None
				frappe.db.set_value(
					"Employee", self.funcionario, updates, update_modified=False
				)
				frappe.msgprint(
					_("Estado do Funcionário <b>{0}</b> actualizado de <b>{1}</b> para <b>{2}</b> "
					  "para reflectir o estado do Vigilante.").format(
						self.funcionario, current, expected
					),
					indicator="blue",
					alert=True,
				)

	def _validar_funcionario_unico(self):
		outro = frappe.db.get_value(
			"Vigilante",
			{"funcionario": self.funcionario, "name": ["!=", self.name or "__new__"]},
			["name", "nome_completo"],
		)
		if outro:
			frappe.throw(
				_("O Funcionário <b>{0}</b> já está associado ao vigilante <b>{1}</b> ({2}). "
				  "Cada vigilante tem o seu próprio Funcionário — se for a mesma pessoa, use "
				  "<b>Duplicados De Vigilante</b> para fundir os registos.").format(
					self.funcionario, outro[1], outro[0]),
				title=_("Funcionário já Associado"),
			)
		dono = frappe.db.get_value("Employee", self.funcionario, "custom_vigilante")
		if dono and dono != self.name and frappe.db.exists("Vigilante", dono):
			frappe.throw(
				_("O Funcionário <b>{0}</b> pertence ao vigilante <b>{1}</b>.").format(self.funcionario, dono),
				title=_("Funcionário já Associado"),
			)

	def _validar_status_com_posto(self):
		if self.status == "Activo" and not self.posto_de_vigilancia:
			frappe.throw(
				_("Um Vigilante com estado <b>Activo</b> deve ter um Posto de Vigilância atribuído."),
				title=_("Posto Obrigatório"),
			)
		# Regime is required once Activo — it drives the escala (one per posto+regime)
		# AND the billing tariff (per project+regime). A blank regime would orphan the
		# guard from both, so we lock it at activation.
		if self.status == "Activo" and not self.regime_do_vigilante:
			frappe.throw(
				_("Um Vigilante com estado <b>Activo</b> deve ter um <b>Regime</b> atribuído — "
				  "define a escala e a tarifa de facturação."),
				title=_("Regime Obrigatório"),
			)

	def _carimbar_abandono(self):
		"""
		Entering Abandono de Posto (sigos.abandono.criar_presuncao, which sets the
		date itself) opens a fresh episode: data_inicio_abandono defaults to today
		when missing or left over from a previous episode, and the previous
		episode's data_fim_abandono is cleared. Leaving the status by any path
		(registar_regresso sets its own end; a DEM Rotatividade doesn't) closes it
		at yesterday — the end of the Presunção's faltas and of the deadline-free
		justification window and of the unpaid period.
		"""
		before = self.get_doc_before_save()
		if self.status != "Abandono de Posto":
			if (
				before and before.status == "Abandono de Posto"
				and self.data_inicio_abandono and not self.data_fim_abandono
			):
				self.data_fim_abandono = max(
					getdate(add_days(today(), -1)),
					getdate(add_days(self.data_inicio_abandono, -1)),
				)
			return
		if before and before.status == "Abandono de Posto":
			return
		if not self.data_inicio_abandono or (
			before and before.data_inicio_abandono == self.data_inicio_abandono
		):
			self.data_inicio_abandono = today()
		self.data_fim_abandono = None
		# Where the absence really began (the streak before the marking) — bounds
		# the deadline-free justification window (JustificacaoDeFaltas._cobre_abandono)
		# and is the Regresso dialog's default "Justificar desde".
		self.abandono_inicio_ausencia = self.abandono_primeira_falta
		if not self.abandono_inicio_ausencia and not self.is_new():
			from sigos.abandono import calcular_sequencia_ausencia
			seq = calcular_sequencia_ausencia(
				self.name, ate=add_days(self.data_inicio_abandono, -1)
			)
			self.abandono_inicio_ausencia = seq["inicio"]
		if not self.abandono_inicio_ausencia or (
			getdate(self.abandono_inicio_ausencia) > getdate(self.data_inicio_abandono)
		):
			self.abandono_inicio_ausencia = self.data_inicio_abandono

	def _congelar_por_estado(self):
		"""Entering Abandono de Posto or Doente freezes the salary; leaving it (return
		/ dismissal) lifts the freeze — pay restarts on the return date (the period
		itself is deducted by salary_slip_hooks._dias_fora_emprego)."""
		before = self.get_doc_before_save()
		antes = before.status if before else None
		if antes == self.status:
			return
		if self.status in _ESTADOS_SALARIO_CONGELADO and self._congela_neste_estado():
			if not self.salario_congelado:
				self.salario_congelado = 1
				self.salario_congelado_desde = (
					self.flags.get("congelado_desde")
					or (self.data_inicio_abandono if self.status == "Abandono de Posto" else None)
					or today()
				)
				self.salario_congelado_motivo = _("Congelado automaticamente — {0}.").format(
					_ESTADOS_SALARIO_CONGELADO[self.status])
				self.salario_congelado_por = frappe.session.user
				self.flags.salario_congelado_auto = _ESTADOS_SALARIO_CONGELADO[self.status]
		elif antes in _ESTADOS_SALARIO_CONGELADO and self.salario_congelado:
			self._descongelar_campos()
			self.flags.salario_descongelado = _ESTADOS_SALARIO_CONGELADO[antes]

	def _congela_neste_estado(self):
		if self.status != "Suspenso Preventivamente":
			return True
		from sigos.suspensao import REM_CONGELADO, remuneracao
		return remuneracao(self) == REM_CONGELADO

	def _fechar_suspensao_se_saiu(self):
		"""Left Suspenso Preventivamente another way (e.g. Demissão decided by the
		Processo Disciplinar): close the episode on the Participação."""
		before = self.get_doc_before_save()
		if before and before.status == "Suspenso Preventivamente" and self.status != "Suspenso Preventivamente":
			from sigos.suspensao import ao_sair
			ao_sair(self)

	def _fechar_presuncao_se_saiu(self):
		"""Left Abandono (return / dismissal): close the open Presunção — Concluída
		on dismissal, Regressou otherwise (sigos.abandono.fechar_presuncao)."""
		before = self.get_doc_before_save()
		if not (before and before.status == "Abandono de Posto" and self.status != "Abandono de Posto"):
			return
		from sigos.abandono import PRESUNCAO_CONCLUIDA, PRESUNCAO_REGRESSOU, fechar_presuncao

		estado = PRESUNCAO_CONCLUIDA if self.status == "Demitido" else PRESUNCAO_REGRESSOU
		fechar_presuncao(self.name, estado, self.flags.get("nota_fecho_presuncao"), self.data_fim_abandono)

	def _fechar_baixa_se_saiu(self):
		"""Left Doente by a path other than Registar Regresso (e.g. a DEM dismissal):
		close the open Baixa Médica as of today (sigos.doenca)."""
		before = self.get_doc_before_save()
		if before and before.status == "Doente" and self.status != "Doente":
			from sigos.doenca import ao_sair_de_doente
			ao_sair_de_doente(self)

	def _registar_congelamento_auto(self):
		"""Timeline + message for the freeze changes _carimbar_abandono made."""
		if not (self.flags.salario_congelado_auto or self.flags.salario_descongelado):
			return
		from sigos.timeline import registar
		congelou, descongelou = self.flags.salario_congelado_auto, self.flags.salario_descongelado
		self.flags.salario_congelado_auto = self.flags.salario_descongelado = False
		if congelou:
			registar(self.name, _("<b>Salário congelado</b> automaticamente — {0}.").format(congelou), self)
			self.run_method("sigos_salario_congelado")  # Notification signal (sigos.notificacoes)
		if descongelou:
			from sigos.abandono import aviso_descongelado
			registar(self.name, _("<b>Salário descongelado</b> — fim de {0}.").format(descongelou), self)
			frappe.msgprint(aviso_descongelado(self.name), title=_("Salário Descongelado"), indicator="blue")
			self.run_method("sigos_salario_descongelado")

	def _descongelar_campos(self):
		self.salario_congelado = 0
		self.salario_congelado_desde = None
		self.salario_congelado_motivo = None
		self.salario_congelado_por = None

	def _validar_capacidade_posto(self):
		"""Prevent assigning more vigilantes than the posto's maximum."""
		if self.flags.get("via_cobridor"):
			# Deliberately co-located with the guard being covered — not a real
			# second headcount. See escala_do_vigilante.deployar_cobridor.
			return
		if not self.posto_de_vigilancia or self.status != "Activo":
			return

		max_vagas = frappe.db.get_value(
			"Posto De Vigilancia", self.posto_de_vigilancia, "numero_de_vagas"
		) or 0

		if not max_vagas:
			return  # No limit defined

		# Count other active vigilantes at this posto (exclude self AND any active
		# Cobridor shadows — they intentionally co-locate with who they cover,
		# not a real second headcount; see escala_do_vigilante.deployar_cobridor).
		ocupados = frappe.db.count(
			"Vigilante",
			{
				"posto_de_vigilancia": self.posto_de_vigilancia,
				"status": "Activo",
				"name": ["!=", self.name or "__new__"],
				"cobertura_de_posto_activa": ["is", "not set"],
			},
		)

		if ocupados >= max_vagas:
			frappe.throw(
				_(
					"O posto <b>{0}</b> já atingiu a capacidade máxima de "
					"<b>{1}</b> vigilante(s). Não é possível adicionar mais."
				).format(self.posto_de_vigilancia, max_vagas),
				title=_("Posto no Limite Máximo"),
			)

	def _avisar_duplicado_por_documento(self):
		"""
		Non-blocking heads-up when this Vigilante shares an exact document number
		with another record — a much stronger duplicate signal than a name match
		(the form's live fuzzy-name hint, see buscar_vigilantes_similares in
		api.py), so it's worth catching even outside the form UI (Data Import,
		API-created records). Never blocks save — RH/Ops decide whether it's a
		real duplicate or a coincidence (blank/placeholder document numbers).
		"""
		if not self.numero_documento:
			return
		outro = frappe.db.get_value(
			"Vigilante",
			{"numero_documento": self.numero_documento, "name": ["!=", self.name or "__new__"]},
			["name", "nome_completo"],
		)
		if outro:
			frappe.msgprint(
				_("Atenção: já existe um vigilante com o mesmo número de documento — "
				  "<b>{0}</b> ({1}). Verifique se não é um duplicado.").format(outro[1], outro[0]),
				title=_("Possível Duplicado"),
				indicator="orange",
				alert=True,
			)

	# ─── Occupation tracking ───────────────────────────────────────────────────

	def _atualizar_ocupacao_postos(self):
		"""Update occupation counters for old posto (if changed) and new posto."""
		from sigos.utils import atualizar_ocupacao_posto

		if self.posto_de_vigilancia:
			atualizar_ocupacao_posto(self.posto_de_vigilancia)

		# Also update the old posto if the guard moved
		doc_before = self.get_doc_before_save()
		if (
			doc_before
			and doc_before.posto_de_vigilancia
			and doc_before.posto_de_vigilancia != self.posto_de_vigilancia
		):
			atualizar_ocupacao_posto(doc_before.posto_de_vigilancia)

	# ─── Private helpers ───────────────────────────────────────────────────────

	def _calcular_idade(self):
		if not self.data_de_nascimento:
			return
		dob = getdate(self.data_de_nascimento)
		hoje = getdate(today())
		self.idade = (
			hoje.year - dob.year
			- ((hoje.month, hoje.day) < (dob.month, dob.day))
		)

	def _criar_employee_se_necessario(self):
		"""
		Auto-create an Employee when RH admits (status → Pre-Adimissão/Activo).
		Runs inside validate() so self.funcionario is set BEFORE the link check.
		On failure it raises a clear error instead of silently leaving the guard
		without an Employee (which would trip _validar_link_employee downstream).
		"""
		if self.funcionario:
			return
		if self.status not in ("Pre-Adimissão", "Activo"):
			return

		empresa = self.empresa or frappe.db.get_single_value("SIGOS Settings", "empresa_padrao")
		if not empresa:
			frappe.throw(
				_("Defina a <b>Empresa</b> do vigilante ou a <b>Empresa Padrão</b> em "
				  "SIGOS Settings antes de admitir — é necessária para criar o Funcionário."),
				title=_("Empresa em Falta"),
			)

		try:
			emp = frappe.new_doc("Employee")
			parts = (self.nome_completo or "").strip().split()
			emp.first_name = parts[0] if parts else (self.nome_completo or "Sem Nome")
			emp.last_name  = " ".join(parts[1:]) if len(parts) > 1 else ""
			emp.employee_name = self.nome_completo
			emp.date_of_birth = self.data_de_nascimento
			emp.gender = "Male" if self.sexo == "Masculino" else "Female"
			emp.cell_number = self.contacto
			emp.date_of_joining = self.data_admissao or today()
			emp.company = empresa
			emp.status = "Active"
			emp.custom_vigilante = self.name
			emp.custom_mecanografico = self.mecanografico
			emp.custom_categoria = self.categoria
			emp.custom_regime = self.regime_do_vigilante
			emp.custom_delegacao = self.delegacao
			emp.custom_posto = self.posto_de_vigilancia

			# Mirror the guard's number onto the Employee: VIG-02 → FUNC-02 (same suffix),
			# so a vigilante and their funcionário always share one number. FUNC- is
			# reserved for vigilante employees; admin staff use the ADM-.## series.
			# We force the name (flags.name_set bypasses the Employee naming series) only
			# when that exact FUNC-<n> is free — otherwise fall back to the normal series.
			mirror = None
			if self.name and "-" in self.name:
				cand = "FUNC-" + self.name.rsplit("-", 1)[1]
				if not frappe.db.exists("Employee", cand):
					mirror = cand
					emp.name = mirror
					emp.employee = mirror
					emp.flags.name_set = True

			# ignore_links: self.name (VIG-####) is assigned by autoname but this
			# Vigilante row isn't written to the DB yet — validate() runs before
			# db_insert() — so a strict link check on custom_vigilante would fail
			# with "Could not find Vigilante". Same transaction/request, so the
			# row will exist by the time it commits.
			emp.flags.ignore_sync = True
			emp.insert(ignore_permissions=True, ignore_links=True)

			# Safety net: if the install's Employee naming overrode our forced name,
			# rename to the mirror so VIG/FUNC stay in lock-step.
			if mirror and emp.name != mirror and not frappe.db.exists("Employee", mirror):
				frappe.rename_doc("Employee", emp.name, mirror, force=True)
				emp.name = mirror
		except Exception as e:
			frappe.log_error(f"Erro ao criar Employee para Vigilante {self.name}: {e}", "SIGOS")
			frappe.throw(
				_("Não foi possível criar o Funcionário automaticamente:<br><b>{0}</b>").format(e),
				title=_("Erro ao Criar Funcionário"),
			)

		# Set in memory — written when this Vigilante save commits (no db.set_value
		# on a possibly-unsaved row). Name is already assigned (autoname runs before validate).
		self.funcionario = emp.name
		frappe.msgprint(
			_("Funcionário <b>{0}</b> criado automaticamente.").format(emp.name),
			indicator="green",
			alert=True,
		)

	# ─── Operational state transitions (called from the form buttons) ────────────

	@frappe.whitelist()
	def colocar_em_reserva(self, motivo=None):
		"""Bench the guard: release posto + contract, keep them employed (Reserva)."""
		return self._mudar_estado_operacional("Reserva", motivo)

	@frappe.whitelist()
	def registar_regresso(self, motivo=None, justificado=0, justificar_desde=None,
			justificativo=None, observacoes=None, destino="Reserva", justificar_ate=None, doenca=0):
		"""
		A guard in Abandono de Posto came back. The episode ends yesterday (unpaid
		up to there, salary unfrozen — pay restarts today) and the open Presunção
		closes as "Regressou" (_fechar_presuncao_se_saiu). destino:
		  - "Posto Anterior": back to Activo on the posto they held before the
		    Presunção — only if it is still active and has room;
		  - "Reserva": benched;
		  - "Novo Posto": benched, then the form opens the APR wizard.
		Dismissal instead goes through a DEM Rotatividade (Presunção → Concluída).

		`justificado`: the guard brought a justification — file a Justificacao De
		Faltas over [`justificar_desde`, `justificar_ate`] (defaults: the streak's
		first falta .. yesterday). A partial justification (10 of 17 days) just
		narrows the range; the rest stays deducted. The justification also gives
		back férias withheld for those faltas (salary_slip_hooks.
		reinstituir_ferias_justificacao) but does NOT pay the frozen period. Filed
		BEFORE the status change so the closing Presunção leaves those faltas out.
		"""
		from sigos.abandono import justificar_abandono

		if self.status != "Abandono de Posto":
			frappe.throw(
				_("O vigilante não está em <b>Abandono de Posto</b>."), title=_("Sem alteração")
			)
		justificado = cint(justificado)
		if justificado and not justificativo and frappe.db.get_single_value(
			"SIGOS Settings", "justificativo_faltas_obrigatorio"
		) not in (0, "0"):
			frappe.throw(_("Anexe o <b>Justificativo</b> para justificar o abandono."))

		if destino not in ("Posto Anterior", "Reserva", "Novo Posto"):
			frappe.throw(_("Destino inválido: {0}").format(destino))
		pres = None
		if destino == "Posto Anterior":
			pres = frappe.db.get_value(
				"Presuncao De Abandono", self.presuncao_abandono,
				["posto_de_vigilancia", "regime", "turno_anterior", "tipo_de_vigilante_anterior"],
				as_dict=True,
			) if self.presuncao_abandono else None
			if not (pres and pres.posto_de_vigilancia and pres.regime):
				frappe.throw(_("Sem posto anterior — escolha Reserva ou Novo Posto."))
			if frappe.db.get_value("Posto De Vigilancia", pres.posto_de_vigilancia, "estado") != "Activo":
				frappe.throw(_("O posto anterior <b>{0}</b> já não está activo.").format(pres.posto_de_vigilancia))

		ontem = getdate(add_days(today(), -1))
		inicio = getdate(self.data_inicio_abandono) if self.data_inicio_abandono else ontem
		primeira_falta = (
			self.abandono_inicio_ausencia or self.abandono_primeira_falta or self.data_inicio_abandono
		)

		just = None
		if justificado:
			de = getdate(justificar_desde or primeira_falta or inicio)
			ate = min(getdate(justificar_ate) if justificar_ate else ontem, ontem)  # back today
			if de > ate:
				frappe.throw(
					_("Período de justificação inválido: <b>{0}</b> a <b>{1}</b>.").format(
						frappe.format_value(de, {"fieldtype": "Date"}),
						frappe.format_value(ate, {"fieldtype": "Date"})),
					title=_("Justificação"),
				)
			just = justificar_abandono(self.name, de, ate, justificativo, observacoes, doenca)

		# Returning the same day it was opened — keep fim >= inicio-1 (empty episode).
		self.data_fim_abandono = max(ontem, getdate(add_days(inicio, -1)))
		self.abandono_detectado_em = None
		self.abandono_primeira_falta = None
		self.flags.nota_fecho_presuncao = motivo
		if destino == "Posto Anterior":
			# Capacity is re-checked on save (_validar_capacidade_posto) — the slot
			# may have been filled meanwhile; the old turno is preferred if free.
			self.posto_de_vigilancia = pres.posto_de_vigilancia
			self.regime_do_vigilante = pres.regime
			if pres.tipo_de_vigilante_anterior:
				self.tipo_de_vigilante = pres.tipo_de_vigilante_anterior
			if pres.turno_anterior:
				self.flags.turno_inicial_preferido = pres.turno_anterior
			self.status = "Activo"
			self.save()
		else:
			self._mudar_estado_operacional("Reserva", motivo)

		from sigos.timeline import registar
		fica = (
			_("volta ao posto <b>{0}</b>").format(self.nome_do_posto or self.posto_de_vigilancia)
			if destino == "Posto Anterior" else _("fica em <b>Reserva</b>")
		)
		texto = _("<b>Regressou</b> do Abandono de Posto ({0} a {1}) — {2}.").format(
			frappe.format_value(self.data_inicio_abandono, {"fieldtype": "Date"}),
			frappe.format_value(self.data_fim_abandono, {"fieldtype": "Date"}),
			fica,
		)
		if just:
			texto += _(" Justificado de {0} a {1} ({2}{3}).").format(
				frappe.format_value(de, {"fieldtype": "Date"}),
				frappe.format_value(ate, {"fieldtype": "Date"}),
				just["name"], "" if just["submetida"] else _(", pendente de aprovação"))
		if destino == "Novo Posto":
			texto += _(" A destacar para um novo posto.")
		if motivo:
			texto += _(" — motivo: {0}").format(motivo)
		registar(self.name, texto, self)
		return {"status": self.status, "justificacao": just}

	@frappe.whitelist()
	def marcar_doente(self, data_inicio=None, atestado=None, observacoes=None):
		"""Sick leave: open a Baixa Médica, take the guard off posto + escala (the
		vacated turno becomes a Vaga). See sigos.doenca."""
		from sigos.doenca import marcar_doente
		return marcar_doente(self, data_inicio, atestado, observacoes)

	@frappe.whitelist()
	def registar_regresso_doenca(self, destino="Reserva", data_regresso=None, atestado=None, observacoes=None):
		"""Back from sick leave: Posto Anterior (if it still has room) / Reserva /
		Novo Posto (the form then opens APR). Closes the Baixa Médica."""
		from sigos.doenca import registar_regresso
		return registar_regresso(self, destino, data_regresso, atestado, observacoes)

	@frappe.whitelist()
	def registar_regresso_suspensao(self, destino="Reserva", data_regresso=None, pagar_periodo=1, observacoes=None):
		"""End of a preventive suspension without dismissal (sigos.suspensao)."""
		from sigos.suspensao import registar_regresso
		return registar_regresso(self, destino, data_regresso, pagar_periodo, observacoes)

	@frappe.whitelist()
	def congelar_salario(self, motivo=None):
		"""RH: freeze a guard in Abandono de Posto out of payroll until the process
		ends. Written with db.set_value (no full save — nothing else changes, and a
		stale open form then gets the usual "modified" conflict instead of silently
		unfreezing)."""
		from sigos.abandono import PAPEIS_CONGELAR

		frappe.only_for(PAPEIS_CONGELAR)
		if self.status not in _ESTADOS_SALARIO_CONGELADO:
			frappe.throw(_("Só é possível congelar o salário de um vigilante em <b>Abandono de Posto</b>, "
				"<b>Doente</b> ou <b>Suspenso Preventivamente</b>."))
		if self.salario_congelado:
			frappe.throw(_("O salário já está congelado."), title=_("Sem alteração"))
		motivo = (motivo or "").strip()
		if not motivo:
			frappe.throw(_("Indique o motivo do congelamento."))
		frappe.db.set_value("Vigilante", self.name, {
			"salario_congelado": 1,
			"salario_congelado_desde": today(),
			"salario_congelado_motivo": motivo,
			"salario_congelado_por": frappe.session.user,
		})
		from sigos.timeline import registar
		registar(self.name, _("<b>Salário congelado</b> — {0}").format(motivo), self)
		from sigos.notificacoes import sinal
		sinal("Vigilante", self.name, "sigos_salario_congelado")
		return True

	@frappe.whitelist()
	def descongelar_salario(self, motivo=None):
		"""RH: lift the freeze by hand (it also lifts itself on return/dismissal)."""
		from sigos.abandono import PAPEIS_CONGELAR, aviso_descongelado

		frappe.only_for(PAPEIS_CONGELAR)
		if not self.salario_congelado:
			frappe.throw(_("O salário não está congelado."), title=_("Sem alteração"))
		frappe.db.set_value("Vigilante", self.name, {
			"salario_congelado": 0,
			"salario_congelado_desde": None,
			"salario_congelado_motivo": None,
			"salario_congelado_por": None,
		})
		from sigos.timeline import registar
		texto = _("<b>Salário descongelado</b>")
		if (motivo or "").strip():
			texto += _(" — {0}").format(motivo.strip())
		registar(self.name, texto, self)
		from sigos.notificacoes import sinal
		sinal("Vigilante", self.name, "sigos_salario_descongelado")
		return aviso_descongelado(self.name)

	@frappe.whitelist()
	def inactivar(self, motivo=None):
		"""Suspend the guard: release posto + contract; Employee becomes Suspended."""
		return self._mudar_estado_operacional("Inactivo", motivo)

	def _mudar_estado_operacional(self, novo_estado, motivo=None):
		"""
		Move the guard to Reserva/Inactivo from a form action. Releases the posto and
		the derived contract fields, then saves — the save cascades the keystone escala
		migration, occupation recount and Employee status sync (Reserva→Active,
		Inactivo→Suspended). This is the controlled path that keeps the status read-only.
		"""
		if self.status == novo_estado:
			frappe.throw(
				_("O vigilante já está em <b>{0}</b>.").format(novo_estado),
				title=_("Sem alteração"),
			)

		if novo_estado == "Reserva" and self.posto_de_vigilancia and self.regime_do_vigilante:
			# Capture the vacated rotation slot BEFORE limpar_campos_operacionais
			# wipes posto/regime — carried into the Reserva escala (if one exists
			# for this guard's delegação) via _migrar_escala_reserva_se_mudou, same
			# turno_inicial_preferido flag Rotatividade uses for a substitute.
			from sigos.security_ops.doctype.escala_do_vigilante.escala_do_vigilante import (
				obter_turno_inicial_actual,
			)
			turno_vago = obter_turno_inicial_actual(
				self.name, self.posto_de_vigilancia, self.regime_do_vigilante
			)
			if turno_vago:
				self.flags.turno_inicial_preferido = turno_vago

		self.status = novo_estado
		limpar_campos_operacionais(self)
		self.save()

		from sigos.timeline import registar
		rotulo = (
			_("colocado em <b>Reserva</b>")
			if novo_estado == "Reserva"
			else _("<b>inactivado</b> (Funcionário suspenso)")
		)
		texto = _("Vigilante {0}").format(rotulo)
		if motivo:
			texto += _(" — motivo: {0}").format(motivo)
		registar(self.name, texto, self)

		frappe.msgprint(_("Vigilante {0}.").format(rotulo), indicator="blue", alert=True)
		return self.status
