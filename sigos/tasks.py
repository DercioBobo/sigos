import frappe


def daily():
	"""Daily scheduled tasks for SIGOS."""
	_atualizar_idades()
	_atualizar_todas_ocupacoes()
	_rolar_escalas()
	_verificar_postos_temporarios()
	_acumular_ferias()
	_fechar_coberturas_expiradas()
	_verificar_abandonos()
	_processos_disciplinares()
	_reparar_sincronizacao()
	_saude()


def _reparar_sincronizacao():
	"""Safety net: realign contract clients + Employee mirrors that some write path
	skipped (see sigos.sync.reparar_tudo). Runs before _saude so the page is fresh."""
	from sigos.sync import reparar_tudo
	reparar_tudo()


def _saude():
	"""Saúde SIGOS: expired 'ignore' exceptions come back; fresh counts for the morning."""
	from sigos.saude import limpar_cache, limpar_excecoes_expiradas
	try:
		limpar_excecoes_expiradas()
		limpar_cache()
	except Exception as ex:
		frappe.db.rollback()
		frappe.log_error(f"Erro na limpeza da Saúde SIGOS: {ex}", "SIGOS Saúde")


def _processos_disciplinares():
	"""Processo Disciplinar: phase/expiry (Sindicato, Caducado) + despromoção start/end."""
	from sigos.disciplinar.tramitacao import actualizar_processos
	try:
		actualizar_processos()
	except Exception as ex:
		frappe.db.rollback()
		frappe.log_error(f"Erro na tramitação dos processos disciplinares: {ex}", "SIGOS Processo Disciplinar")


def _verificar_abandonos():
	"""Abandono de Posto: pile faltas onto open Presunções, then detect new streaks
	(alert / open the Presunção per SIGOS Settings.abandono_modo). Runs after
	_rolar_escalas so it reads the freshly reconciled escala."""
	from sigos.abandono import verificar_abandonos
	try:
		verificar_abandonos()
	except Exception as ex:
		frappe.db.rollback()
		frappe.log_error(f"Erro na verificação de abandono de posto: {ex}", "SIGOS Abandono de Posto")


def _fechar_coberturas_expiradas():
	"""Auto-close Cobertura De Posto records set to end by date (modo_termino ==
	'Automático pela Data') once their Fim Previsto has passed — reverts the
	Cobridor to Reserva the same way the manual 'Concluir' button does."""
	from frappe.utils import today

	nomes = frappe.get_all(
		"Cobertura De Posto",
		filters={
			"estado": "Activa",
			"modo_termino": "Automático pela Data",
			"data_fim_prevista": ["<=", today()],
		},
		pluck="name",
	)
	for nome in nomes:
		try:
			doc = frappe.get_doc("Cobertura De Posto", nome)
			doc.concluir()
			frappe.db.commit()
		except Exception as ex:
			frappe.db.rollback()
			frappe.log_error(
				f"Erro ao concluir cobertura {nome}: {ex}", "SIGOS Cobertura De Posto Daily"
			)


def _acumular_ferias():
	"""Progressive monthly leave accrual (each employee on their admission day)."""
	from sigos.ferias import acumular_ferias
	try:
		acumular_ferias()
	except Exception as ex:
		frappe.db.rollback()
		frappe.log_error(f"Erro na acumulação de férias: {ex}", "SIGOS Férias Daily")


def _verificar_postos_temporarios():
	"""Notify managers once when an active temporary post passes its expected end date."""
	from frappe.utils import today

	postos = frappe.get_all(
		"Posto De Vigilancia",
		filters={
			"tipo_de_posto": "Temporário",
			"estado": "Activo",
			"aviso_expiracao_enviado": 0,
			"data_fim_prevista": ["<=", today()],
		},
		fields=["name", "nome_do_posto", "data_fim_prevista"],
	)
	if not postos:
		return

	gestores = frappe.get_all(
		"Has Role",
		filters={"role": ["in", ["SIGOS Manager", "System Manager"]], "parenttype": "User"},
		pluck="parent",
	)
	gestores = [u for u in set(gestores) if u not in ("Administrator", "Guest")]

	for p in postos:
		try:
			for user in gestores:
				frappe.get_doc({
					"doctype": "Notification Log",
					"subject": f"Posto temporário expirado: {p.nome_do_posto}",
					"email_content": (
						f"O posto temporário <b>{p.nome_do_posto}</b> ({p.name}) atingiu o "
						f"fim previsto em {p.data_fim_prevista}. Reveja: encerrar, prorrogar ou "
						f"tornar permanente."
					),
					"for_user": user,
					"type": "Alert",
					"document_type": "Posto De Vigilancia",
					"document_name": p.name,
				}).insert(ignore_permissions=True)

			frappe.db.set_value(
				"Posto De Vigilancia", p.name, "aviso_expiracao_enviado", 1, update_modified=False
			)
			frappe.db.commit()
		except Exception as ex:
			frappe.db.rollback()
			frappe.log_error(f"Erro ao notificar posto temporário {p.name}: {ex}", "SIGOS Posto Temporário")


def _rolar_escalas():
	"""
	Roll every active Escala's window forward and trim old days.
	reconciliar_escala() is idempotent, future-only and override-safe, so this
	only appends new horizon days and removes days past the keep-buffer.
	"""
	escalas = frappe.get_all(
		"Escala Do Vigilante",
		filters={"estado": "Activo"},
		fields=["name"],
	)
	for e in escalas:
		try:
			doc = frappe.get_doc("Escala Do Vigilante", e.name)
			doc.reconciliar_escala()
			doc.save(ignore_permissions=True)
			frappe.db.commit()
		except Exception as ex:
			frappe.db.rollback()
			frappe.log_error(
				f"Erro ao rolar escala {e.name}: {ex}",
				"SIGOS Escala Daily Roll",
			)


def _atualizar_todas_ocupacoes():
	"""Nightly recalculation of all posto occupation counters."""
	from sigos.utils import atualizar_ocupacao_posto
	postos = frappe.get_all("Posto De Vigilancia", fields=["name"])
	for p in postos:
		atualizar_ocupacao_posto(p.name)


def _atualizar_idades():
	"""Recalculate age for all Vigilantes and Employees."""
	from frappe.utils import today, getdate

	hoje = getdate(today())

	def _idade(dob_str):
		dob = getdate(dob_str)
		return hoje.year - dob.year - ((hoje.month, hoje.day) < (dob.month, dob.day))

	for r in frappe.get_all(
		"Vigilante",
		filters={"data_de_nascimento": ["is", "set"]},
		fields=["name", "data_de_nascimento"],
	):
		frappe.db.set_value(
			"Vigilante", r.name, "idade", _idade(r.data_de_nascimento), update_modified=False
		)

	for r in frappe.get_all(
		"Employee",
		filters={"date_of_birth": ["is", "set"]},
		fields=["name", "date_of_birth"],
	):
		frappe.db.set_value(
			"Employee", r.name, "custom_idade", _idade(r.date_of_birth), update_modified=False
		)
