import frappe
from frappe import _
from frappe.model.document import Document


def cancelar_vagas_abertas(posto):
	"""Cancel every open Vaga De Posto of a posto (it was encerrado/inactivated)."""
	for nome in frappe.get_all(
		"Vaga De Posto", filters={"posto_de_vigilancia": posto, "estado": "Aberta"}, pluck="name"
	):
		frappe.db.set_value("Vaga De Posto", nome, "estado", "Cancelada", update_modified=False)


class PostoDeVigilancia(Document):

	def autoname(self):
		# format:PT-{indicativo}-{##} looked like a per-indicativo counter but isn't:
		# Frappe resolves each {..} group in isolation, so {##} was one counter shared
		# by every indicativo. This gives each indicativo its own independent sequence
		# (PT-BH-01, PT-BH-02, ... / PT-BZ-01, PT-BZ-02, ...).
		if not self.indicativo:
			frappe.throw(_("Defina o <b>Indicativo</b> antes de gravar."))

		prefix = f"PT-{self.indicativo}-"
		existing = frappe.get_all(
			"Posto De Vigilancia",
			filters={"name": ["like", f"{prefix}%"]},
			pluck="name",
		)
		max_n = 0
		for name in existing:
			suffix = name[len(prefix):]
			if suffix.isdigit():
				max_n = max(max_n, int(suffix))
		self.name = f"{prefix}{max_n + 1:02d}"

	def validate(self):
		self._preencher_nome_financeiro()
		self._validar_temporario()
		self._zerar_vagas_se_inactivo()

	def _zerar_vagas_se_inactivo(self):
		"""An encerrado/Inactivo posto needs nobody: Nº de vigilantes -> 0, so it
		never reads as Desfalcado (status_ocupacao becomes Sem Limite via
		_tratar_vagas). Reactivating means setting the vagas again by hand."""
		if self.estado == "Inactivo" and self.numero_de_vagas:
			self.numero_de_vagas = 0

	def after_insert(self):
		self._recalcular_ocupacao()

	def on_update(self):
		before = self.get_doc_before_save()
		self._tratar_vagas(before)
		self._tratar_estado(before)
		self._propagar_cliente_projecto(before)

	def _preencher_nome_financeiro(self):
		"""Nome Financeiro defaults to Nome do Posto on creation, but is then
		independently editable (finance may want a different label than ops)."""
		if not self.nome_financeiro:
			self.nome_financeiro = self.nome_do_posto

	# ─── Temporary posts ────────────────────────────────────────────────────────

	def _validar_temporario(self):
		if self.tipo_de_posto != "Temporário":
			# Clear temp-only fields when permanent (data_de_abertura is universal — keep it)
			self.data_fim_prevista = None
			self.aviso_expiracao_enviado = 0
			return

		# Temporário
		if not self.data_fim_prevista:
			frappe.msgprint(
				_("Posto temporário sem <b>Fim Previsto</b> definido. "
				  "Recomenda-se indicar a data prevista de encerramento."),
				indicator="orange",
				alert=True,
			)

		if self.data_fim_prevista and self.data_de_abertura:
			from frappe.utils import getdate
			if getdate(self.data_fim_prevista) < getdate(self.data_de_abertura):
				frappe.throw(_("O Fim Previsto não pode ser anterior à Data de Abertura."))

		# Reset expiry-notice flag if the end date was pushed forward
		before = self.get_doc_before_save()
		if before and before.data_fim_prevista != self.data_fim_prevista:
			self.aviso_expiracao_enviado = 0

	@frappe.whitelist()
	def tornar_permanente(self):
		"""Convert a temporary post into a permanent one (keeps data_de_abertura)."""
		self.tipo_de_posto = "Permanente"
		self.data_fim_prevista = None
		self.aviso_expiracao_enviado = 0
		self.save()
		frappe.msgprint(
			_("Posto <b>{0}</b> convertido em Permanente.").format(self.name),
			indicator="green",
			alert=True,
		)
		return True

	def on_trash(self):
		self._validar_eliminacao()

	# ─── Capacity ──────────────────────────────────────────────────────────────

	def _tratar_vagas(self, before):
		if before and before.numero_de_vagas == self.numero_de_vagas:
			return
		self._recalcular_ocupacao()

		atual = frappe.db.get_value("Posto De Vigilancia", self.name, "ocupacao_atual") or 0
		if self.numero_de_vagas and atual > self.numero_de_vagas:
			frappe.msgprint(
				_("O posto tem <b>{0}</b> vigilantes activos, acima da nova capacidade de "
				  "<b>{1}</b>. O estado de ocupação ficou <b>Excedido</b> — reveja as atribuições.").format(
					atual, self.numero_de_vagas
				),
				indicator="orange",
				alert=True,
			)

	def _recalcular_ocupacao(self):
		from sigos.utils import atualizar_ocupacao_posto
		atualizar_ocupacao_posto(self.name)

	# ─── Estado (Activo / Inactivo) ───────────────────────────────────────────────

	def _tratar_estado(self, before):
		if not before or before.estado == self.estado:
			return

		# Activo → Inactivo: archive active escalas so they stop generating
		if self.estado == "Inactivo":
			escalas = frappe.get_all(
				"Escala Do Vigilante",
				filters={"posto_de_vigilancia": self.name, "estado": "Activo"},
				pluck="name",
			)
			for e in escalas:
				frappe.db.set_value("Escala Do Vigilante", e, "estado", "Arquivado", update_modified=False)

			# Open vagas of a closed posto are not a desfalque anymore (Vigilantes de Hoje).
			cancelar_vagas_abertas(self.name)

			vigs = frappe.db.count("Vigilante", {"posto_de_vigilancia": self.name, "status": "Activo"})

			msg = []
			if escalas:
				msg.append(_("{0} escala(s) arquivada(s) — deixam de gerar.").format(len(escalas)))
			if vigs:
				msg.append(_("{0} vigilante(s) continuam atribuídos a este posto. Use o botão "
				             "<b>Acções → Enviar Vigilantes para Reserva</b> para os colocar "
				             "disponíveis, ou transfira/demita conforme necessário.").format(vigs))
			if msg:
				frappe.msgprint("<br>".join(msg), title=_("Posto Inactivado"), indicator="orange")

		# Inactivo → Activo: just a hint (escalas are not auto-reactivated)
		elif self.estado == "Activo":
			arquivadas = frappe.db.count(
				"Escala Do Vigilante",
				{"posto_de_vigilancia": self.name, "estado": "Arquivado"},
			)
			if arquivadas:
				frappe.msgprint(
					_("Posto reactivado. Existem {0} escala(s) arquivada(s) — reactive-as "
					  "manualmente se quiser retomar a geração.").format(arquivadas),
					indicator="blue",
					alert=True,
				)
			if not self.numero_de_vagas:
				frappe.msgprint(
					_("Posto reactivado com <b>Nº de vigilantes = 0</b> (foi zerado no encerramento). "
					  "Defina o número de vigilantes do posto."),
					indicator="orange",
					alert=True,
				)

	# ─── Cliente / Projecto / Tipo propagation ──────────────────────────────────

	def _propagar_cliente_projecto(self, before):
		if not before:
			return
		mudou = (
			before.cliente != self.cliente
			or before.project != self.project
			or before.tipo_de_posto != self.tipo_de_posto
		)
		if not mudou:
			return

		nome_proj = (
			frappe.db.get_value("Project", self.project, "project_name")
			if self.project else None
		)

		vigs = frappe.get_all(
			"Vigilante", filters={"posto_de_vigilancia": self.name}, pluck="name"
		)
		valores = {"tipo_de_posto": self.tipo_de_posto}
		# only when the contract itself changed: a guard's projecto may have been set by hand
		if before.project != self.project or before.cliente != self.cliente:
			valores.update(cliente=self.cliente, projecto=self.project, nome_do_projecto=nome_proj)
		for v in vigs:
			frappe.db.set_value("Vigilante", v, valores, update_modified=False)

		# db.set_value skips Vigilante.on_update, so sync.vigilante_to_employee never
		# runs — mirror the same fields onto the Employee here, or its custom_cliente /
		# custom_project go stale and every Employee-filtered payroll view (Payroll
		# Entry, Previsão/Folha Processada) silently drops these guards.
		if "cliente" in valores and vigs:
			mirror = {"custom_cliente": self.cliente or None, "custom_project": self.project or None}
			funcionarios = frappe.get_all(
				"Vigilante",
				filters={"name": ["in", vigs], "funcionario": ["is", "set"]},
				pluck="funcionario",
			)
			for f in funcionarios:
				frappe.db.set_value("Employee", f, mirror, update_modified=False)

		escalas = frappe.get_all(
			"Escala Do Vigilante", filters={"posto_de_vigilancia": self.name}, pluck="name"
		)
		for e in escalas:
			frappe.db.set_value(
				"Escala Do Vigilante", e, "cliente", self.cliente, update_modified=False
			)

		if vigs or escalas:
			frappe.msgprint(
				_("Cliente/Projecto/Tipo actualizado em <b>{0}</b> vigilante(s) e "
				  "<b>{1}</b> escala(s).").format(len(vigs), len(escalas)),
				indicator="blue",
				alert=True,
			)

	# ─── Deletion guard ──────────────────────────────────────────────────────────

	def _validar_eliminacao(self):
		n_vig = frappe.db.count("Vigilante", {"posto_de_vigilancia": self.name})
		if n_vig:
			frappe.throw(
				_("Não é possível eliminar o posto <b>{0}</b> — tem {1} vigilante(s) atribuído(s). "
				  "Transfira-os ou demita-os primeiro.").format(self.name, n_vig),
				title=_("Posto em Uso"),
			)
		n_esc = frappe.db.count("Escala Do Vigilante", {"posto_de_vigilancia": self.name})
		if n_esc:
			frappe.throw(
				_("Não é possível eliminar o posto <b>{0}</b> — existe(m) {1} escala(s) associada(s). "
				  "Elimine-as primeiro.").format(self.name, n_esc),
				title=_("Posto em Uso"),
			)
