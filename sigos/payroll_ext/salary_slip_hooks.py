"""
Salary Slip hooks for SIGOS.

Payroll model:
  - Escala is purely operational and is NEVER read here.
  - Faltas come exclusively from Ausencias (sum of n_de_faltas).
  - custom_dias_de_trabalho = the daily-value divisor (SIGOS Settings.base_dias_de_trabalho;
    default a fixed 30-day commercial month, so base/30 is the same every month).
  - The faltas deduction method is configurable in SIGOS Settings:
        "Proporcional ao Salário" → (base / dias_de_trabalho) × faltas_nao_justificadas
        "Valor Fixo por Falta"     → faltas_nao_justificadas × valor_fixo_por_falta
  - Customer-specific (SIGOS Settings.faltas_normal_vermelha_activo, default OFF):
    unjustified "Vermelha" faltas ALSO withhold days from the férias ledger, on top
    of the normal salary deduction above — see _deduzir_ferias_faltas_vermelhas.

Wire-up (hooks.py):
    doc_events = {
        "Salary Slip": {
            "before_insert":   "sigos.payroll_ext.salary_slip_hooks.before_insert",
            "before_validate": "sigos.payroll_ext.salary_slip_hooks.before_validate",
            "before_submit":   "sigos.payroll_ext.salary_slip_hooks.before_submit",
            "on_cancel":       "sigos.payroll_ext.salary_slip_hooks.on_cancel",
        }
    }
"""

import frappe
from frappe.utils import getdate, add_days, date_diff, flt, formatdate
from sigos.utils import (
	calcular_faltas_pendentes_vigilante,
	calcular_dobras_vigilante,
	calcular_meias_dobras_vigilante,
	calcular_horas_extras_vigilante,
	calcular_faltas_vermelhas_vigilante,
	calcular_faltas_detalhado,
)


def _aprovado_filter(doctype):
	"""
	Return {"workflow_state": "Aprovado"} only if the doctype actually has that
	field (i.e. a Workflow has been attached). Workflows are created manually,
	so before one exists the column is absent — filtering on it would raise
	'Unknown column'. A submitted (docstatus=1) doc without a workflow counts
	as approved.
	"""
	if frappe.get_meta(doctype).has_field("workflow_state"):
		return {"workflow_state": "Aprovado"}
	return {}


# ─── before_insert ─────────────────────────────────────────────────────────────

def before_insert(doc, method):
	_set_salary_structure(doc)
	_set_dia_da_falta_inicio(doc)
	_herdar_incluir_atrasadas(doc)


def _set_salary_structure(doc):
	if doc.salary_structure:
		return
	try:
		ssa_list = frappe.get_all(
			"Salary Structure Assignment",
			filters={"employee": doc.employee},
			fields=["salary_structure"],
			order_by="from_date desc",
			limit=1,
		)
		if ssa_list:
			doc.salary_structure = ssa_list[0].salary_structure
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao buscar salary_structure para {doc.employee}: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _set_dia_da_falta_inicio(doc):
	if not doc.employee:
		return
	try:
		last_slip = frappe.get_all(
			"Salary Slip",
			filters=[
				["employee", "=", doc.employee],
				["docstatus", "=", 1],
				["name", "!=", doc.name or "___"],
			],
			fields=["posting_date"],
			order_by="posting_date desc",
			limit=1,
		)
		doc.custom_dia_da_falta_inicio = last_slip[0].posting_date if last_slip else doc.start_date
		if doc.posting_date:
			doc.custom_dia_da_falta_fim = add_days(doc.posting_date, -1)
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao definir dia_da_falta_inicio: {e}",
			"SIGOS Salary Slip Hooks",
		)


# ─── before_validate ───────────────────────────────────────────────────────────

def _validar_periodo_sem_sobreposicao(doc):
	"""
	Guard against two Salary Slips for the same employee covering overlapping
	periods — a cheap safety net now that periods aren't necessarily calendar-
	month aligned (a hand-typed date range can easily overlap a neighbouring
	period by mistake, e.g. running a plain calendar month against a company
	configured with a cutoff day). Only checks against SUBMITTED slips: two
	drafts overlapping isn't yet a real problem, and HRMS itself lets drafts be
	freely edited/discarded.
	"""
	if not doc.employee or not doc.start_date or not doc.end_date:
		return
	conflito = frappe.get_all(
		"Salary Slip",
		filters=[
			["employee", "=", doc.employee],
			["docstatus", "=", 1],
			["name", "!=", doc.name or "___"],
			["start_date", "<=", doc.end_date],
			["end_date", ">=", doc.start_date],
		],
		fields=["name", "start_date", "end_date"],
		limit=1,
	)
	if conflito:
		c = conflito[0]
		frappe.throw(
			f"Já existe a Salary Slip submetida <b>{c.name}</b> para {doc.employee} "
			f"cobrindo um período que se sobrepõe ({formatdate(c.start_date)} a "
			f"{formatdate(c.end_date)}). Ajuste o período desta folha.",
			title="Período Sobreposto",
		)


def _bloquear_salario_congelado(doc):
	"""No Salary Slip (draft or submit) for a guard whose salary is frozen
	(Abandono de Posto) — the Payroll Entry already leaves them out; this closes
	the manual/API path. Unfreeze on the Vigilante first."""
	if not doc.employee or doc.docstatus == 2:
		return
	from sigos.abandono import vigilantes_congelados

	vig = vigilantes_congelados([doc.employee]).get(doc.employee)
	if vig:
		frappe.throw(
			f"O salário de <b>{vig}</b> ({doc.employee}) está <b>congelado</b> (Abandono de "
			"Posto). Descongele-o no Vigilante antes de processar a folha.",
			title="Salário Congelado",
		)


def passos_folha():
	"""The ordered before_validate steps as (function, origem, variavel). `origem` labels
	the earnings/deductions rows a step adds or changes (None = computes fields only);
	`variavel` = the value builds up during the period. Single source of truth for the
	real payroll (before_validate) AND the Employee salary preview
	(previsao_salario), so the preview can never drift from what payroll does.
	Add a new step HERE, not in before_validate."""
	return [
		(_bloquear_salario_congelado, None, False),
		(_validar_periodo_sem_sobreposicao, None, False),   # fail fast, before any computation
		(_add_project_subsidios, "Contrato", False),
		(_add_subsidio_arma, "Subsídio de Arma", False),
		(_add_subsidios_categoria_funcao, "Categoria / Função", False),
		(_add_subsidios_fixos, "Subsídio Fixo", False),     # administrativos: Employee.custom_subsidios_fixos
		(_add_remuneracoes, "Outras Remunerações", False),  # Outras Remuneracoes → earnings
		(_set_dias_de_trabalho, None, False),               # divisor — must run before the deduction
		(_compute_faltas, None, False),                     # Ausencias / Ausencia Administrativa
		(_add_deducoes, "Outras Deduções", False),
		(_add_emprestimos, "Empréstimo", False),            # Emprestimo → deductions
		(_add_reclamacao, "Retroativo", False),
		(_compute_justificadas, None, False),
		(_compute_faltas_nao_justificadas, None, False),
		(_add_faltas_deduction, "Faltas", True),            # uses the configured method
		(_add_dobras, "Dobras", True),                      # extra pay for covered shifts (earning)
		(_add_meia_dobra, "Meias Dobras", True),            # extra pay for HALF covered shifts (earning)
		(_add_horas_extras, "Horas Extras", True),          # extra pay for folga guard called in (earning)
		(_add_proporcional_admissao_demissao, "Dias Não Pagos", True),  # partial month / baixa / abandono
		(_compute_dias_trabalhados, None, False),
	]


def before_validate(doc, method):
	for passo, _origem, _variavel in passos_folha():
		passo(doc)


def validate(doc, method=None):
	"""Runs AFTER HRMS's own validate (doc_events fire after the controller method)."""
	reaplicar_faltas_sigos(doc)


def reaplicar_faltas_sigos(doc):
	"""
	HRMS's calculate_net_pay re-evaluates the Salary Structure's formulas AFTER
	before_validate — and the "Vigilantes" structure carries its own Faltas formula,
	(gross_pay/custom_dias_de_trabalho)*custom_faltas_nao_justificadas, which
	silently overwrote the SIGOS amount: gross instead of base, the configured
	método ignored, no cap at the base (Sal Slip/FUNC-1530/00005: 37 473 of Faltas
	on a 7 300 base). The deduction belongs to SIGOS (método + tecto in
	_add_faltas_deduction), so put it back and redo the totals — without re-running
	calculate_net_pay, which would just re-apply the formula.
	Shared with previsao_salario so the preview can't drift from payroll.
	"""
	componente = frappe.db.get_single_value("SIGOS Settings", "componente_faltas") or "Faltas"
	antes = [flt(d.amount) for d in doc.deductions if d.salary_component == componente]
	_add_faltas_deduction(doc)
	depois = [flt(d.amount) for d in doc.deductions if d.salary_component == componente]
	if antes == depois:
		return
	if hasattr(doc, "set_net_pay"):
		doc.set_net_pay()
	else:
		doc.total_deduction = sum(flt(d.amount) for d in doc.deductions if not d.get("do_not_include_in_total"))
		doc.net_pay = flt(doc.gross_pay) - flt(doc.total_deduction) - flt(doc.get("total_loan_repayment"))
		doc.rounded_total = round(doc.net_pay)


# ─── Subsídios ──────────────────────────────────────────────────────────────────

def _resolve_projecto(doc):
	"""
	The slip's custom_projecto has no fetch_from (the Employee carries no project),
	so derive it when empty. It is what File, Folha Processada and billing use to
	know the client, so the source is a setting (SIGOS Settings.projecto_da_folha):
	  - Vigilante (default): the guard's projecto at processing time, falling back
	    to the SSA in force (a guard in Reserva has no projecto of their own).
	  - Estrutura Salarial: the SSA in force first (old behaviour) — it only follows
	    a contract change when sync.actualizar_ssa_contrato is on.
	Without a projecto the project subsídios below never get appended.
	"""
	if doc.custom_projecto:
		return
	try:
		from sigos.sync import definicao
		do_vigilante = lambda: doc.custom_vigilante and frappe.db.get_value(
			"Vigilante", doc.custom_vigilante, "projecto")

		def da_ssa():
			if not (doc.salary_structure and doc.employee):
				return None
			filtros = {"employee": doc.employee, "salary_structure": doc.salary_structure, "docstatus": 1}
			if doc.end_date:
				filtros["from_date"] = ["<=", doc.end_date]
			ssa = frappe.get_all("Salary Structure Assignment", filters=filtros,
				fields=["custom_project"], order_by="from_date desc", limit=1)
			return ssa[0].custom_project if ssa else None

		if definicao("projecto_da_folha", "Vigilante") == "Estrutura Salarial":
			doc.custom_projecto = da_ssa() or do_vigilante() or None
		else:
			doc.custom_projecto = do_vigilante() or da_ssa() or None
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao resolver projecto: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _vigilante_em_reserva(doc):
	"""True when the guard behind this slip is currently benched (Reserva) or in
	Abandono de Posto — subsídios (arma/categoria/chefia/canino/projecto) don't
	apply to a guard with no active posto/projecto, even though base salary and
	faltas are unaffected by Reserva (see vigilante.limpar_campos_operacionais)."""
	if not doc.custom_vigilante:
		return False
	estado = frappe.db.get_value("Vigilante", doc.custom_vigilante, "status")
	return estado in ("Reserva", "Abandono de Posto", "Doente", "Suspenso Preventivamente")


def _componentes_aplicaveis(project, vigilante):
	"""Which of the project's subsídio components this specific guard is opted
	into, per the HR-managed matrix (Project Subsidio Aplicacao — see the "Gerir
	Subsídios" button on the Project form), mapped to that guard's own valor
	override (0/falsy when the row has no override — use the project's default
	rate for the component instead; a genuine "this guard gets none of it" is
	expressed by simply leaving the cell unchecked, not a 0 override). No row
	for a given (project, vigilante, component) means that guard simply doesn't
	receive it — the matrix has full control, there's no implicit "everyone
	gets it" default."""
	if not vigilante:
		return {}
	rows = frappe.get_all(
		"Project Subsidio Aplicacao",
		filters={"project": project, "vigilante": vigilante},
		fields=["salary_component", "valor_override"],
	)
	return {r.salary_component: r.valor_override for r in rows}


def _add_project_subsidios(doc):
	if _vigilante_em_reserva(doc):
		return
	_resolve_projecto(doc)
	if not doc.custom_projecto:
		return
	try:
		project = frappe.get_doc("Project", doc.custom_projecto)
		if not project.custom_subsidios:
			return
		aplicaveis = _componentes_aplicaveis(doc.custom_projecto, doc.custom_vigilante)
		existentes = {e.salary_component for e in doc.earnings}
		for row in project.custom_subsidios:
			if row.salary_component in existentes:
				continue
			if row.salary_component not in aplicaveis:
				continue
			override = aplicaveis[row.salary_component]
			doc.append("earnings", {
				"salary_component": row.salary_component,
				"amount": override or row.amount,
			})
			existentes.add(row.salary_component)
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar subsídios do projecto: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _add_subsidio_arma(doc):
	if doc.custom_categoria != "Vigilante Armado" or _vigilante_em_reserva(doc):
		return
	try:
		settings = frappe.get_single("SIGOS Settings")
		componente = settings.componente_subsidio_arma or "Subsidio De Arma"
		if not frappe.db.exists("Salary Component", componente):
			return

		existentes = {e.salary_component for e in doc.earnings}
		if componente not in existentes:
			arma_amount = settings.valor_subsidio_arma or 300
			doc.append("earnings", {
				"salary_component": componente,
				"amount": arma_amount,
			})
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar Subsidio de Arma: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _add_subsidios_categoria_funcao(doc):
	"""
	Customer-specific (SIGOS Settings.subsidios_categoria_funcao_activo, default OFF):
	stackable earnings on top of the default Subsídio de Arma above —
	  (a) one subsídio driven by the guard's Categoria (Categoria Vigilante.componente_subsidio
	      / valor_subsidio, when configured) — categoria is single-valued, so at most one
	      line comes from here;
	  (b) up to three INDEPENDENT role subsídios — Chefe de Turno / Chefe de Posto / Canino
	      (Vigilante Check fields), each with its own componente/valor in SIGOS Settings.
	      These are NOT mutually exclusive: a guard can have all three active at once, and
	      every applicable one is added.
	Every line is de-duped by Salary Component against what's already on the slip, so this
	never doubles up with _add_subsidio_arma if a customer points a categoria's componente at
	the same "Subsidio De Arma" component.
	"""
	settings = frappe.get_single("SIGOS Settings")
	if not settings.subsidios_categoria_funcao_activo or _vigilante_em_reserva(doc):
		return
	try:
		existentes = {e.salary_component for e in doc.earnings}

		def _adicionar(componente, valor):
			if not componente or not valor:
				return
			if componente in existentes or not frappe.db.exists("Salary Component", componente):
				return
			doc.append("earnings", {"salary_component": componente, "amount": valor})
			existentes.add(componente)

		if doc.custom_categoria:
			componente, valor = frappe.db.get_value(
				"Categoria Vigilante", doc.custom_categoria,
				["componente_subsidio", "valor_subsidio"],
			) or (None, None)
			_adicionar(componente, valor)

		if doc.custom_vigilante:
			vig = frappe.db.get_value(
				"Vigilante", doc.custom_vigilante,
				["chefe_de_turno", "chefe_de_posto", "com_cao"],
				as_dict=True,
			)
			if vig:
				if vig.chefe_de_turno:
					_adicionar(settings.componente_subsidio_chefia_turno, settings.valor_subsidio_chefia_turno)
				if vig.chefe_de_posto:
					_adicionar(settings.componente_subsidio_chefia_posto, settings.valor_subsidio_chefia_posto)
				if vig.com_cao:
					_adicionar(settings.componente_subsidio_canino, settings.valor_subsidio_canino)
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar subsídios de categoria/função: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _add_subsidios_fixos(doc):
	"""Administrativos (no Vigilante): the fixed monthly subsídios set on the Employee
	tab "Salário & INSS" (custom_subsidios_fixos). A row applies when its optional
	De/Até window overlaps the slip period (empty = open-ended), so HR can change a
	subsídio over time without touching already-submitted slips. De-duped by Salary
	Component like every other earning here. Vigilantes get theirs from
	projecto/categoria instead."""
	if doc.custom_vigilante or not doc.employee or not doc.start_date or not doc.end_date:
		return
	if not frappe.db.table_exists("Subsidio Fixo Funcionario"):
		return
	try:
		linhas = frappe.get_all(
			"Subsidio Fixo Funcionario",
			filters={"parenttype": "Employee", "parent": doc.employee, "parentfield": "custom_subsidios_fixos"},
			fields=["salary_component", "valor", "desde", "ate"],
			order_by="idx asc",
		)
		inicio, fim = getdate(doc.start_date), getdate(doc.end_date)
		existentes = {e.salary_component for e in doc.earnings}
		for linha in linhas:
			componente = linha.salary_component
			if not componente or not flt(linha.valor) or componente in existentes:
				continue
			if (linha.desde and getdate(linha.desde) > fim) or (linha.ate and getdate(linha.ate) < inicio):
				continue
			if not frappe.db.exists("Salary Component", componente):
				continue
			doc.append("earnings", {"salary_component": componente, "amount": flt(linha.valor)})
			existentes.add(componente)
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar subsídios fixos: {e}",
			"SIGOS Salary Slip Hooks",
		)


# ─── Outras Remuneracoes (earnings) ──────────────────────────────────────────────

def _add_remuneracoes(doc):
	"""
	Append every approved Outras Remuneracoes whose period covers the slip.
	The earnings counterpart of _add_deducoes — without this, Outras Remuneracoes
	records compute a valor_mensal but never reach the slip. Each row carries its
	own Salary Component (tipo_de_subsidios); same-component rows are de-duped so a
	remuneração never doubles a project subsídio already present.
	"""
	if not doc.employee or not doc.start_date or not doc.end_date:
		return
	try:
		filters = {
			"funcionario": doc.employee,
			"docstatus": 1,
			"data_de_inicio": ["<=", doc.start_date],
			"data_de_fim": [">=", doc.end_date],
		}
		filters.update(_aprovado_filter("Outras Remuneracoes"))
		remuneracoes = frappe.get_all(
			"Outras Remuneracoes",
			filters=filters,
			fields=["valor_mensal", "tipo_de_subsidios", "name"],
		)

		existentes = {e.salary_component for e in doc.earnings}
		for rem in remuneracoes:
			componente = rem.tipo_de_subsidios
			if not componente or componente in existentes:
				continue
			if not frappe.db.exists("Salary Component", componente):
				continue
			doc.append("earnings", {
				"salary_component": componente,
				"amount": rem.valor_mensal or 0,
			})
			existentes.add(componente)
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar Outras Remuneracoes: {e}",
			"SIGOS Salary Slip Hooks",
		)


# ─── Dias de trabalho (divisor) ──────────────────────────────────────────────────

def _set_dias_de_trabalho(doc):
	"""
	custom_dias_de_trabalho is the divisor for every proportional value (faltas,
	dobras, meias dobras, horas extras):
	  "30 Dias (Mês Comercial)" → always 30 — the base is fixed monthly, so the daily
	                               value is too (default)
	  "Dias do Mês"             → total days in the slip period (28-31)
	  "Dias Úteis (HRMS)"       → the slip's total_working_days
	"""
	base_setting = frappe.db.get_single_value("SIGOS Settings", "base_dias_de_trabalho") or "30 Dias (Mês Comercial)"

	if base_setting == "30 Dias (Mês Comercial)":
		doc.custom_dias_de_trabalho = 30
	elif base_setting == "Dias Úteis (HRMS)" and doc.total_working_days:
		doc.custom_dias_de_trabalho = doc.total_working_days
	elif doc.start_date and doc.end_date:
		doc.custom_dias_de_trabalho = date_diff(doc.end_date, doc.start_date) + 1
	else:
		doc.custom_dias_de_trabalho = 30


# ─── Deduções ─────────────────────────────────────────────────────────────────

def _add_deducoes(doc):
	if not doc.employee or not doc.start_date or not doc.end_date:
		return
	try:
		deducoes = frappe.get_all(
			"Outras Deducoes",
			filters={
				"funcionario": doc.employee,
				"docstatus": 1,
				"estado": "Activo",
				"data_de_inicio": ["<=", doc.start_date],
				"data_de_fim": [">=", doc.end_date],
			},
			fields=["valor_mensal", "name", "tipo"],
		)

		# Each record carries its own Salary Component directly in `tipo` (a Link),
		# mirroring Outras Remuneracoes' `tipo_de_subsidios` — no Settings map needed.
		existentes = {d.salary_component for d in doc.deductions}
		for deducao in deducoes:
			componente = deducao.tipo
			if not componente or componente in existentes:
				continue
			if not frappe.db.exists("Salary Component", componente):
				continue
			doc.append("deductions", {
				"salary_component": componente,
				"amount": deducao.valor_mensal or 0,
			})
			existentes.add(componente)
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar deduções: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _add_emprestimos(doc):
	"""
	Append the monthly installment of every active Emprestimo covering the slip
	period as a single 'Emprestimo' deduction. Only one loan per employee is
	active at a time, but summing keeps it safe if that ever changes.
	"""
	if not doc.employee or not doc.start_date or not doc.end_date:
		return
	try:
		componente = frappe.db.get_single_value("SIGOS Settings", "componente_emprestimo") or "Emprestimo"
		if not frappe.db.exists("Salary Component", componente):
			return
		if componente in {d.salary_component for d in doc.deductions}:
			return

		emprestimos = frappe.get_all(
			"Emprestimo",
			filters={
				"funcionario": doc.employee,
				"docstatus": 1,
				"estado": "Activo",
				"data_de_inicio": ["<=", doc.start_date],
				"data_de_fim": [">=", doc.end_date],
			},
			fields=["valor_mensal", "name"],
		)

		total = round(sum(e.valor_mensal or 0 for e in emprestimos), 2)
		if total > 0:
			doc.append("deductions", {
				"salary_component": componente,
				"amount": total,
			})
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar empréstimos: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _add_reclamacao(doc):
	if not doc.employee or not doc.start_date or not doc.end_date:
		return
	try:
		componente = frappe.db.get_single_value("SIGOS Settings", "componente_retroativo") or "Retroativo"

		filters = {
			"funcionario": doc.employee,
			"data_de_inicio": ["<=", doc.end_date],
			"data_de_fim": [">=", doc.start_date],
			"docstatus": 1,
		}
		filters.update(_aprovado_filter("Reclamacao De Salario"))
		reclamacoes = frappe.get_all(
			"Reclamacao De Salario",
			filters=filters,
			fields=["valor_a_reclamar", "name"],
		)

		if reclamacoes:
			reclamacao = reclamacoes[0]
			doc.custom_valor_a_reclamar = reclamacao.valor_a_reclamar or 0
			existentes = {e.salary_component for e in doc.earnings}
			if componente not in existentes and frappe.db.exists("Salary Component", componente):
				doc.append("earnings", {
					"salary_component": componente,
					"amount": reclamacao.valor_a_reclamar or 0,
				})
		else:
			doc.custom_valor_a_reclamar = 0
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar reclamação: {e}",
			"SIGOS Salary Slip Hooks",
		)


# ─── Faltas (from Ausencias only) ────────────────────────────────────────────────

def _compute_faltas(doc):
	"""
	Faltas not yet processado_em_folha, split by _separar_faltas: this period's always
	count; late ones from already-paid months are only offered (custom_faltas_atrasadas)
	and count when custom_incluir_faltas_atrasadas is ticked — if not, before_submit
	waives them for good (ignorada_em_folha). before_submit stamps whatever this
	ends up including so nothing is ever counted twice.
	"""
	if not doc.employee or not doc.start_date or not doc.end_date:
		return

	if doc.custom_vigilante:
		try:
			contadas, atrasadas = _faltas_vigilante(doc)
			doc.custom_faltas_no_mes = sum(r["n_de_faltas"] for r in contadas)
			doc.custom_faltas_atrasadas = sum(r["n_de_faltas"] for r in atrasadas)
		except Exception as e:
			frappe.log_error(
				f"SalarySlip {doc.name}: erro ao computar faltas: {e}",
				"SIGOS Salary Slip Hooks",
			)
		return

	# Administrativo: Ausencia Administrativa (1 per day), same rules.
	contadas, atrasadas = _faltas_admin(doc)
	doc.custom_faltas_no_mes = sum(flt(f.n_de_faltas) for f in contadas)
	doc.custom_faltas_atrasadas = sum(flt(f.n_de_faltas) for f in atrasadas)


def _incluir_atrasadas(doc):
	return bool(doc.get("custom_incluir_faltas_atrasadas"))


def _herdar_incluir_atrasadas(doc):
	"""A slip made by a Payroll Entry starts from the entry's tick (stored on the slip,
	so later saves keep it; RH can still change it per slip)."""
	if doc.get("payroll_entry") and not doc.get("custom_incluir_faltas_atrasadas"):
		if frappe.db.get_value("Payroll Entry", doc.payroll_entry, "custom_incluir_faltas_atrasadas"):
			doc.custom_incluir_faltas_atrasadas = 1


def _faltas_vigilante(doc):
	"""(contadas, atrasadas) — Ausencias rows this slip counts, and the late ones
	(from already-paid months) on offer. Same lists for the count (_compute_faltas)
	and the submit stamp (_marcar_faltas_processadas). No piso_data: a falta keyed
	in after its month was paid can be dated before the last slip's posting_date —
	exactly the late ones this has to find (processado_em_folha still bounds it)."""
	pendentes = calcular_faltas_pendentes_vigilante(
		vigilante=doc.custom_vigilante,
		end_date=doc.end_date,
	)
	return _separar_faltas(doc, pendentes, "data")


def _separar_faltas(doc, faltas, campo_data):
	"""
	Splits pending faltas into (contadas, atrasadas):
	  - this slip's own period (date >= start_date): always counted;
	  - before it, in a month that ALREADY has a submitted slip (keyed in after that
	    month was paid): "atrasadas" — counted only when custom_incluir_faltas_atrasadas
	    is ticked; otherwise ignored for good at submit (_marcar_faltas_processadas);
	  - before it, in a month with NO submitted slip (draft or never generated): left
	    alone for that month's own slip. Rolling those forward snowballed a run of
	    unpaid draft months into the next submitted slip (Sal Slip/FUNC-2737/00005:
	    44 faltas from Aug–Oct against a December the guard worked).
	"""
	if not faltas or not doc.start_date:
		return faltas or [], []
	inicio = getdate(doc.start_date)
	pagos = [
		(getdate(s.start_date), getdate(s.end_date))
		for s in frappe.get_all(
			"Salary Slip",
			filters={"employee": doc.employee, "docstatus": 1, "name": ["!=", doc.name or "__new__"]},
			fields=["start_date", "end_date"],
		)
	]

	do_periodo = [f for f in faltas if getdate(f[campo_data]) >= inicio]
	atrasadas = [
		f for f in faltas
		if getdate(f[campo_data]) < inicio
		and any(s <= getdate(f[campo_data]) <= e for s, e in pagos)
	]
	if _incluir_atrasadas(doc):
		return do_periodo + atrasadas, atrasadas
	return do_periodo, atrasadas


def _faltas_admin_pendentes(doc):
	"""Ausencia Administrativa rows this slip counts (see _faltas_admin)."""
	return _faltas_admin(doc)[0]


def _faltas_admin(doc):
	"""Ausencia Administrativa Linha rows (of submitted sheets) for this administrativo not
	yet processed in a submitted slip, starting up to the slip's end_date (no lower
	bound — a falta filed after its period's slip was submitted rolls into this one, as
	with Ausencias). A row stamped by a slip later cancelled counts as pending again.
	Each returned `name` is the CHILD row name (that's what gets stamped)."""
	if not doc.employee or not doc.end_date or not frappe.db.table_exists("Ausencia Administrativa Linha"):
		return [], []
	try:
		cond_wf = ""
		if _aprovado_filter("Ausencia Administrativa"):
			cond_wf = "AND p.workflow_state = 'Aprovado'"
		faltas = frappe.db.sql(f"""
			SELECT l.name, l.data_inicio, l.n_de_faltas, l.justificada, l.processado_em_folha
			FROM `tabAusencia Administrativa Linha` l
			JOIN `tabAusencia Administrativa` p ON p.name = l.parent AND l.parenttype = 'Ausencia Administrativa'
			WHERE l.funcionario = %(emp)s AND p.docstatus = 1 AND l.data_inicio <= %(fim)s {cond_wf}
		""", {"emp": doc.employee, "fim": doc.end_date}, as_dict=True)
		pendentes = [
			f for f in faltas
			if not f.processado_em_folha
			or f.processado_em_folha == doc.name
			or frappe.db.get_value("Salary Slip", f.processado_em_folha, "docstatus") != 1
		]
		return _separar_faltas(doc, pendentes, "data_inicio")
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao ler Faltas Administrativas: {e}",
			"SIGOS Salary Slip Hooks",
		)
		return [], []


def _marcar_faltas_processadas(doc):
	"""
	Stamp every Tabela Ausencia row counted into custom_faltas_no_mes with THIS
	slip's name (processado_em_folha) — the idempotency guard that lets
	calcular_faltas_pendentes_vigilante safely have no lower date bound. Fires
	once, at final submit, and is reversed in on_cancel (see
	_desmarcar_faltas_processadas) — mirrors the Leave Ledger Entry pattern in
	_deduzir_ferias_faltas_vermelhas just above.

	Recomputes fresh here rather than trusting whatever before_validate last saw,
	since the doc can be edited/re-validated multiple times before the eventual
	submit — only what's true AT submit time should ever get stamped.

	Anything included here whose data falls BEFORE doc.start_date rolled forward
	from an already-closed prior period (it was filed too late for that period's
	own, already-submitted slip) — flagged with a clear, non-blocking message.
	"""
	if not doc.end_date:
		return
	incluir = _incluir_atrasadas(doc)

	if not doc.custom_vigilante:
		contadas, atrasadas = _faltas_admin(doc)
		for f in contadas:
			frappe.db.set_value("Ausencia Administrativa Linha", f.name,
				{"processado_em_folha": doc.name, "ignorada_em_folha": 0}, update_modified=False)
		if not incluir:
			for f in atrasadas:
				frappe.db.set_value("Ausencia Administrativa Linha", f.name,
					{"processado_em_folha": doc.name, "ignorada_em_folha": 1}, update_modified=False)
		_avisar_atrasadas(atrasadas, incluir, "data_inicio", lambda f: "")
		return

	try:
		contadas, atrasadas = _faltas_vigilante(doc)
		for r in contadas:
			if r.get("tabela_ausencia_row"):
				frappe.db.set_value("Tabela Ausencia", r["tabela_ausencia_row"],
					{"processado_em_folha": doc.name, "ignorada_em_folha": 0}, update_modified=False)
		if not incluir:
			# not included now = waived for good: stamped with this slip so they're never
			# offered again (cancelling this slip puts them back — _desmarcar_faltas_processadas)
			for r in atrasadas:
				if r.get("tabela_ausencia_row"):
					frappe.db.set_value("Tabela Ausencia", r["tabela_ausencia_row"],
						{"processado_em_folha": doc.name, "ignorada_em_folha": 1}, update_modified=False)
		_avisar_atrasadas(atrasadas, incluir, "data", lambda r: r.get("ausencia") or "")
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao marcar faltas como processadas: {e}",
			"SIGOS Faltas Pendentes",
		)


def _avisar_atrasadas(atrasadas, incluidas, campo_data, origem):
	if not atrasadas:
		return
	linhas = "".join(
		f"<li>{getdate(f[campo_data]).strftime('%d-%m-%Y')} {origem(f)} ({f['n_de_faltas']} falta(s))</li>"
		for f in atrasadas
	)
	if incluidas:
		frappe.msgprint(
			"Faltas de meses anteriores já pagos, registadas tardiamente, foram "
			f"<b>incluídas</b> nesta folha: <ul>{linhas}</ul>",
			title="Faltas Atrasadas Incluídas", indicator="orange",
		)
	else:
		frappe.msgprint(
			"Faltas de meses anteriores já pagos, registadas tardiamente, foram "
			f"<b>ignoradas</b> (Incluir Faltas Atrasadas desmarcado) e não voltam a ser "
			f"propostas: <ul>{linhas}</ul>",
			title="Faltas Atrasadas Ignoradas", indicator="blue",
		)


def _desmarcar_faltas_processadas(doc):
	"""Undo the processado_em_folha stamp this slip made, so cancelling/amending
	doesn't permanently lock those faltas out of ever being processed again."""
	try:
		linhas = frappe.get_all(
			"Tabela Ausencia", filters={"processado_em_folha": doc.name}, pluck="name",
		)
		for row_name in linhas:
			frappe.db.set_value(
				"Tabela Ausencia", row_name, {"processado_em_folha": None, "ignorada_em_folha": 0},
				update_modified=False,
			)
		if frappe.db.table_exists("Ausencia Administrativa Linha"):
			for nome in frappe.get_all(
				"Ausencia Administrativa Linha", filters={"processado_em_folha": doc.name}, pluck="name",
			):
				frappe.db.set_value("Ausencia Administrativa Linha", nome, {"processado_em_folha": None, "ignorada_em_folha": 0},
					update_modified=False)
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao reverter faltas processadas: {e}",
			"SIGOS Faltas Pendentes",
		)


def _compute_justificadas(doc):
	# Match by vigilante — the same key faltas come from (Ausencias). Justificacao De
	# Faltas is vigilante-primary (reqd); its funcionario is only a fetched mirror, so
	# keying on it would silently miss justifications whenever the Vigilante→Employee
	# link is empty/stale, over-deducting the guard.
	if not doc.custom_vigilante:
		# Administrativo: the justificada flag on each Ausencia Administrativa.
		doc.custom_faltas_justificadas = sum(
			flt(f.n_de_faltas) for f in _faltas_admin_pendentes(doc) if f.justificada
		)
		return

	# Same window as the faltas being counted: only this period's, unless the late
	# ones (from paid months) are included — then from the last slip onwards, as before.
	inicio = doc.start_date
	if _incluir_atrasadas(doc) and doc.custom_dia_da_falta_inicio and doc.start_date:
		inicio = min(getdate(doc.custom_dia_da_falta_inicio), getdate(doc.start_date))
	fim = doc.custom_dia_da_falta_fim
	if not inicio or not fim:
		doc.custom_faltas_justificadas = 0
		return

	try:
		filters = {
			"vigilante": doc.custom_vigilante,
			"docstatus": 1,
			"data_do_justificativo": ["between", [inicio, fim]],
		}
		filters.update(_aprovado_filter("Justificacao De Faltas"))
		justificacoes = frappe.get_all(
			"Justificacao De Faltas",
			filters=filters,
			fields=["numero"],
		)
		doc.custom_faltas_justificadas = sum(j.get("numero") or 0 for j in justificacoes)
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao computar faltas justificadas: {e}",
			"SIGOS Salary Slip Hooks",
		)
		doc.custom_faltas_justificadas = 0


def _compute_faltas_nao_justificadas(doc):
	faltas = doc.custom_faltas_no_mes or 0
	justificadas = doc.custom_faltas_justificadas or 0
	doc.custom_faltas_nao_justificadas = max(0, faltas - justificadas)


def _get_salario_base(doc):
	"""Reliable base salary: slip.base first, fall back to the SSA base."""
	if doc.get("base"):
		return doc.base
	if doc.salary_structure and doc.employee:
		base = frappe.db.get_value(
			"Salary Structure Assignment",
			{
				"employee": doc.employee,
				"salary_structure": doc.salary_structure,
				"docstatus": 1,
			},
			"base",
		)
		return base or 0
	return 0


def _valor_fixo_faltas(doc, settings, faltas_nao):
	"""
	Valor Fixo method, split by subtipo: Vermelhas price at their own rate when the
	customer-specific Normal/Vermelha distinction is active (SIGOS Settings.
	faltas_normal_vermelha_activo); otherwise (or when no rate is configured for
	Vermelha) everything prices at valor_fixo_por_falta, same as before this split
	existed. Reuses the exact same "a justification clears the pool as a whole"
	approximation _deduzir_ferias_faltas_vermelhas already uses — a Justificacao De
	Faltas doesn't say which subtipo it covers, so both stay consistent with each
	other.
	"""
	valor_normal = settings.valor_fixo_por_falta or 0
	if not settings.faltas_normal_vermelha_activo or not doc.custom_vigilante:
		return faltas_nao * valor_normal

	vermelhas = calcular_faltas_vermelhas_vigilante(doc.custom_vigilante, doc.start_date, doc.end_date)
	vermelhas_nao = min(vermelhas, faltas_nao)
	normais_nao = faltas_nao - vermelhas_nao
	valor_vermelha = settings.valor_fixo_por_falta_vermelha or valor_normal
	return (normais_nao * valor_normal) + (vermelhas_nao * valor_vermelha)


def _add_faltas_deduction(doc):
	"""
	Add/update the Faltas deduction using the method configured in SIGOS Settings.
	"""
	faltas_nao = doc.custom_faltas_nao_justificadas or 0

	settings = frappe.get_single("SIGOS Settings")
	componente = settings.componente_faltas or "Faltas"
	if not frappe.db.exists("Salary Component", componente):
		return

	# Compute the amount
	if faltas_nao <= 0:
		amount = 0
	elif (settings.metodo_calculo_faltas or "Proporcional ao Salário") == "Valor Fixo por Falta":
		amount = _valor_fixo_faltas(doc, settings, faltas_nao)
	else:
		base = _get_salario_base(doc)
		dias = doc.custom_dias_de_trabalho or 0
		amount = (base / dias) * faltas_nao if dias > 0 else 0

	# Never more than the base: a guard absent a whole 31-day month (e.g. Abandono
	# de Posto in "Faltas" mode, 1 falta per calendar day) would otherwise owe
	# base/30 × 31.
	base_max = _get_salario_base(doc)
	if base_max > 0:
		amount = min(amount, base_max)
	amount = round(amount, 2)

	# Update existing row or append
	for d in doc.deductions:
		if d.salary_component == componente:
			d.amount = amount
			return

	if amount > 0:
		doc.append("deductions", {
			"salary_component": componente,
			"amount": amount,
		})


def _add_dobras(doc):
	"""
	Credit a guard for EXTRA shifts covered — Dobra (+ Adiantamento only when SIGOS
	Settings.pagar_adiantamento_como_dobra is on) — the earnings mirror
	of the Faltas deduction. Toggled by SIGOS Settings 'dobras_activo' (default OFF), so
	nothing changes until you enable it. Valuation mirrors faltas:
	  Proporcional ao Salário → (base / dias_de_trabalho) × nº dobras
	  Valor Fixo por Dobra     → nº dobras × valor_fixo_por_dobra
	Keyed on custom_vigilante (ops side of the bridge), like faltas.
	"""
	if not doc.custom_vigilante or not doc.start_date or not doc.end_date:
		return
	try:
		settings = frappe.get_single("SIGOS Settings")
		if not settings.dobras_activo:
			doc.custom_dobras_no_mes = 0
			return

		componente = settings.componente_dobra or "Dobra"
		if not frappe.db.exists("Salary Component", componente):
			return

		n_dobras = calcular_dobras_vigilante(doc.custom_vigilante, doc.start_date, doc.end_date)
		doc.custom_dobras_no_mes = n_dobras
		if n_dobras <= 0:
			return

		if (settings.metodo_calculo_dobra or "Proporcional ao Salário") == "Valor Fixo por Dobra":
			amount = n_dobras * (settings.valor_fixo_por_dobra or 0)
		else:
			base = _get_salario_base(doc)
			dias = doc.custom_dias_de_trabalho or 0
			amount = (base / dias) * n_dobras if dias > 0 else 0

		amount = round(amount, 2)
		if amount <= 0:
			return

		for e in doc.earnings:
			if e.salary_component == componente:
				e.amount = amount
				return
		doc.append("earnings", {
			"salary_component": componente,
			"amount": amount,
		})
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar dobras: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _add_meia_dobra(doc):
	"""
	Credit a guard for HALF shifts covered — Meia Dobra — a separate earnings line from
	the full Dobra above (own Salary Component, own count), same 'dobras_activo' gate
	and same método (Proporcional/Valor Fixo) as the full dobra, just priced for half a
	day:
	  Proporcional ao Salário → (base / dias_de_trabalho) × nº meias dobras × 0.5
	  Valor Fixo por Dobra     → nº meias dobras × valor_fixo_por_meia_dobra
	"""
	if not doc.custom_vigilante or not doc.start_date or not doc.end_date:
		return
	try:
		settings = frappe.get_single("SIGOS Settings")
		if not settings.dobras_activo:
			doc.custom_meias_dobras_no_mes = 0
			return

		componente = settings.componente_meia_dobra or "Meia Dobra"
		if not frappe.db.exists("Salary Component", componente):
			return

		n_meias = calcular_meias_dobras_vigilante(doc.custom_vigilante, doc.start_date, doc.end_date)
		doc.custom_meias_dobras_no_mes = n_meias
		if n_meias <= 0:
			return

		if (settings.metodo_calculo_dobra or "Proporcional ao Salário") == "Valor Fixo por Dobra":
			amount = n_meias * (settings.valor_fixo_por_meia_dobra or 0)
		else:
			base = _get_salario_base(doc)
			dias = doc.custom_dias_de_trabalho or 0
			amount = (base / dias) * n_meias * 0.5 if dias > 0 else 0

		amount = round(amount, 2)
		if amount <= 0:
			return

		for e in doc.earnings:
			if e.salary_component == componente:
				e.amount = amount
				return
		doc.append("earnings", {
			"salary_component": componente,
			"amount": amount,
		})
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar meia dobra: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _add_horas_extras(doc):
	"""
	Credit a guard for Horas Extras — an off-duty (folga) guard called in to cover an
	absence at their posto. Own gate/método/componente from SIGOS Settings, independent
	of dobras_activo — a materially different real-world event from Dobra (already
	present guard doubling up), priced like a full shift (no 0.5 factor).
	"""
	if not doc.custom_vigilante or not doc.start_date or not doc.end_date:
		return
	try:
		settings = frappe.get_single("SIGOS Settings")
		if not settings.horas_extras_activo:
			doc.custom_horas_extras_no_mes = 0
			return

		componente = settings.componente_horas_extras or "Horas Extras"
		if not frappe.db.exists("Salary Component", componente):
			return

		n_he = calcular_horas_extras_vigilante(doc.custom_vigilante, doc.start_date, doc.end_date)
		doc.custom_horas_extras_no_mes = n_he
		if n_he <= 0:
			return

		if (settings.metodo_calculo_horas_extras or "Proporcional ao Salário") == "Valor Fixo por Horas Extras":
			amount = n_he * (settings.valor_fixo_por_horas_extras or 0)
		else:
			base = _get_salario_base(doc)
			dias = doc.custom_dias_de_trabalho or 0
			amount = (base / dias) * n_he if dias > 0 else 0

		amount = round(amount, 2)
		if amount <= 0:
			return

		for e in doc.earnings:
			if e.salary_component == componente:
				e.amount = amount
				return
		doc.append("earnings", {
			"salary_component": componente,
			"amount": amount,
		})
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao adicionar horas extras: {e}",
			"SIGOS Salary Slip Hooks",
		)


# ─── Proporcional por admissão/demissão a meio do mês ───────────────────────────

def _dias_fora_emprego(doc):
	"""Calendar days within the slip period that are NOT paid: outside the
	employment window [date_of_joining, relieving_date] — not yet joined or already
	left — plus, inside it, sick days paid by INSS (the 3-day rule: Baixas Médicas
	and sickness-justified faltas longer than N days, sigos.doenca) and days of an
	Abandono de Posto episode (from the Presunção to the day before the return,
	sigos.abandono). 0 for a normal full-month employee."""
	if not (doc.employee and doc.start_date and doc.end_date):
		return 0
	emp = frappe.db.get_value(
		"Employee", doc.employee, ["date_of_joining", "relieving_date"], as_dict=True
	)
	if not emp:
		return 0
	start, end = getdate(doc.start_date), getdate(doc.end_date)
	total = date_diff(end, start) + 1
	emp_start = max(start, getdate(emp.date_of_joining)) if emp.date_of_joining else start
	emp_end = min(end, getdate(emp.relieving_date)) if emp.relieving_date else end
	empregado = (date_diff(emp_end, emp_start) + 1) if emp_start <= emp_end else 0
	fora = 0
	if doc.get("custom_vigilante") and emp_start <= emp_end:
		from sigos.abandono import dias_abandono
		from sigos.doenca import dias_inss
		# Union — a day is unpaid once, whatever the reason.
		from sigos.suspensao import dias_nao_pagos
		from sigos.disciplinar.tramitacao import dias_suspensao_trabalho
		fora = len(dias_inss(doc.custom_vigilante, emp_start, emp_end)
			| dias_abandono(doc.custom_vigilante, emp_start, emp_end)
			| dias_nao_pagos(doc.custom_vigilante, emp_start, emp_end)
			| dias_suspensao_trabalho(doc.custom_vigilante, emp_start, emp_end))
	return max(0, total - empregado + fora)


def _get_componente_proporcional():
	"""Deduction component for the partial-month proration; auto-created (type
	Deduction) if missing so proration never silently no-ops. None on failure."""
	nome = frappe.db.get_single_value("SIGOS Settings", "componente_proporcional") or "Proporcional"
	if frappe.db.exists("Salary Component", nome):
		return nome
	try:
		frappe.get_doc({
			"doctype": "Salary Component",
			"salary_component": nome,
			"type": "Deduction",
			"description": "Desconto proporcional por admissão/demissão a meio do mês (SIGOS).",
		}).insert(ignore_permissions=True)
		return nome
	except Exception as e:
		frappe.log_error(f"Falha ao criar Salary Component {nome}: {e}", "SIGOS Salary Slip Hooks")
		return None


def _add_proporcional_admissao_demissao(doc):
	"""Deduct the base portion for days the employee was NOT in service this period
	(joined or left mid-month, on Baixa Médica or in Abandono de Posto): base × dias_fora / total_dias. Uses the exact calendar
	fraction (independent of the faltas divisor) and is disjoint from faltas — no
	Ausencias exist outside the employment window. No-op for full-month employees."""
	if not (doc.employee and doc.start_date and doc.end_date):
		return
	try:
		dias_fora = _dias_fora_emprego(doc)
		if dias_fora <= 0:
			return
		total = date_diff(getdate(doc.end_date), getdate(doc.start_date)) + 1
		base = _get_salario_base(doc)
		if total <= 0 or base <= 0:
			return
		componente = _get_componente_proporcional()
		if not componente:
			return
		amount = round(base * dias_fora / total, 2)
		if amount <= 0:
			return
		for d in doc.deductions:
			if d.salary_component == componente:
				d.amount = amount
				return
		doc.append("deductions", {"salary_component": componente, "amount": amount})
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro no proporcional admissão/demissão: {e}",
			"SIGOS Salary Slip Hooks",
		)


def _compute_dias_trabalhados(doc):
	"""
	Days credited as worked for pay = divisor − unjustified faltas − days outside the
	employment window (partial month from admission/dismissal).
	(Justified faltas are paid, so they count as worked.)
	"""
	dias = doc.custom_dias_de_trabalho or 0
	faltas_nao = doc.custom_faltas_nao_justificadas or 0
	dias_fora = _dias_fora_emprego(doc)
	doc.custom_dias_trabalhados = max(0, dias - faltas_nao - dias_fora)


# ─── before_submit ─────────────────────────────────────────────────────────────

def before_submit(doc, method):
	"""Finalise dias_trabalhados before submit."""
	_compute_dias_trabalhados(doc)
	_deduzir_ferias_faltas_vermelhas(doc)
	_marcar_faltas_processadas(doc)


# ─── on_cancel ─────────────────────────────────────────────────────────────────

def on_cancel(doc, method):
	_reverter_ferias_faltas_vermelhas(doc)
	_desmarcar_faltas_processadas(doc)


def _deduzir_ferias_faltas_vermelhas(doc):
	"""
	Customer-specific (SIGOS Settings.faltas_normal_vermelha_activo, default OFF):
	unjustified 'Vermelha' faltas also withhold days from the férias ledger, on top
	of the normal salary deduction. Approximation: vermelhas_nao_justificadas =
	min(vermelhas no período, faltas_nao_justificadas total) — a Justificacao De
	Faltas doesn't say WHICH subtipo it covers, so this assumes a justification
	clears the guard's faltas as a whole, not per-subtipo.

	Fires once, at final submit — unlike the salary/dobra lines above (which just
	live inside the slip and are naturally undone by cancelling it), this writes a
	real submitted Leave Ledger Entry, so it needs its own idempotency guard and
	its own reversal on cancel (see on_cancel above).
	"""
	settings = frappe.get_single("SIGOS Settings")
	if not settings.faltas_normal_vermelha_activo:
		return
	if not doc.custom_vigilante or not doc.employee or not doc.start_date or not doc.end_date:
		return

	if frappe.db.exists("Leave Ledger Entry", {
		"transaction_type": "Salary Slip", "transaction_name": doc.name, "docstatus": 1,
	}):
		return

	try:
		vermelhas = calcular_faltas_vermelhas_vigilante(doc.custom_vigilante, doc.start_date, doc.end_date)
		nao_justificadas = min(vermelhas, doc.custom_faltas_nao_justificadas or 0)
		if nao_justificadas <= 0:
			return

		leave_type = settings.leave_type_ferias or "Ferias"
		from sigos.ferias import _buscar_alocacao
		alloc = _buscar_alocacao(doc.employee, leave_type)
		if not alloc:
			frappe.log_error(
				f"SalarySlip {doc.name}: sem Leave Allocation de '{leave_type}' para "
				f"{doc.employee} — não foi possível abater faltas vermelhas das férias.",
				"SIGOS Faltas Vermelhas",
			)
			return

		lle = frappe.get_doc({
			"doctype": "Leave Ledger Entry",
			"employee": doc.employee,
			"employee_name": doc.employee_name,
			"leave_type": leave_type,
			"transaction_type": "Salary Slip",
			"transaction_name": doc.name,
			"leaves": -flt(nao_justificadas),
			"from_date": alloc["from_date"],
			"to_date": alloc["to_date"],
			"is_carry_forward": 0,
			"is_expired": 0,
			"is_lwp": 0,
			"company": alloc.get("company") or doc.company,
		})
		lle.flags.ignore_permissions = True
		lle.insert()
		lle.submit()

		# Mirror the display fields, same as ferias.py's own ledger writes.
		frappe.db.set_value(
			"Leave Allocation", alloc["name"],
			{
				"new_leaves_allocated": flt(alloc.get("new_leaves_allocated")) - nao_justificadas,
				"total_leaves_allocated": flt(alloc.get("total_leaves_allocated")) - nao_justificadas,
			},
			update_modified=False,
		)
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao abater férias por faltas vermelhas: {e}",
			"SIGOS Faltas Vermelhas",
		)


def reinstituir_ferias_justificacao(doc, method=None):
	"""
	Justificacao De Faltas on_submit: give back the férias that already-processed
	payslips withheld for Vermelha faltas now justified (customer-specific, SIGOS
	Settings.faltas_normal_vermelha_activo — the only path where faltas cost
	férias, _deduzir_ferias_faltas_vermelhas). Faltas not yet processed need
	nothing: their payslip already sees the justification. Credit = min(Vermelha
	faltas in the window processed in a submitted slip, days those slips withheld),
	as a +Leave Ledger Entry owned by the justification (reversed on cancel).
	"""
	settings = frappe.get_single("SIGOS Settings")
	if not settings.faltas_normal_vermelha_activo or not doc.get("vigilante"):
		return
	try:
		emp = doc.get("funcionario") or frappe.db.get_value("Vigilante", doc.vigilante, "funcionario")
		if not emp or not (doc.dia_de_inicio and doc.dia_de_fim):
			return
		linhas = [
			r for r in calcular_faltas_detalhado(doc.vigilante, doc.dia_de_inicio, doc.dia_de_fim)
			if r.get("subtipo_falta") == "Vermelha" and r.get("processado_em_folha")
		]
		if not linhas:
			return
		folhas = list({r["processado_em_folha"] for r in linhas})
		retido = -sum(flt(l.leaves) for l in frappe.get_all(
			"Leave Ledger Entry",
			filters={"transaction_type": "Salary Slip", "transaction_name": ["in", folhas], "docstatus": 1},
			fields=["leaves"],
		))
		dias = min(sum(r["n_de_faltas"] or 0 for r in linhas), retido)
		if dias <= 0:
			return
		leave_type = settings.leave_type_ferias or "Ferias"
		from sigos.ferias import _buscar_alocacao
		alloc = _buscar_alocacao(emp, leave_type)
		if not alloc:
			frappe.log_error(
				f"Justificacao {doc.name}: sem Leave Allocation de '{leave_type}' para {emp} — "
				"não foi possível repor as férias.", "SIGOS Faltas Vermelhas",
			)
			return
		lle = frappe.get_doc({
			"doctype": "Leave Ledger Entry", "employee": emp, "leave_type": leave_type,
			"transaction_type": "Justificacao De Faltas", "transaction_name": doc.name,
			"leaves": flt(dias), "from_date": alloc["from_date"], "to_date": alloc["to_date"],
			"is_carry_forward": 0, "is_expired": 0, "is_lwp": 0,
			"company": alloc.get("company"),
		})
		lle.flags.ignore_permissions = True
		lle.insert()
		lle.submit()
		frappe.db.set_value(
			"Leave Allocation", alloc["name"],
			{
				"new_leaves_allocated": flt(alloc.get("new_leaves_allocated")) + dias,
				"total_leaves_allocated": flt(alloc.get("total_leaves_allocated")) + dias,
			},
			update_modified=False,
		)
		frappe.msgprint(
			f"Repostos <b>{dias:g}</b> dia(s) de férias retidos por faltas vermelhas agora justificadas.",
			indicator="green", alert=True,
		)
	except Exception as e:
		frappe.log_error(f"Justificacao {doc.name}: erro ao repor férias: {e}", "SIGOS Faltas Vermelhas")


def reverter_ferias_justificacao(doc, method=None):
	"""Justificacao De Faltas on_cancel: undo the férias credit it made (if any)."""
	try:
		for name in frappe.get_all(
			"Leave Ledger Entry",
			filters={"transaction_type": "Justificacao De Faltas", "transaction_name": doc.name, "docstatus": 1},
			pluck="name",
		):
			lle = frappe.get_doc("Leave Ledger Entry", name)
			lle.flags.ignore_permissions = True
			lle.cancel()
			alloc = frappe.db.get_value(
				"Leave Allocation",
				{"employee": lle.employee, "leave_type": lle.leave_type, "from_date": lle.from_date,
				 "to_date": lle.to_date, "docstatus": 1},
				["name", "new_leaves_allocated", "total_leaves_allocated"], as_dict=True,
			)
			if alloc:
				frappe.db.set_value("Leave Allocation", alloc.name, {
					"new_leaves_allocated": flt(alloc.new_leaves_allocated) - flt(lle.leaves),
					"total_leaves_allocated": flt(alloc.total_leaves_allocated) - flt(lle.leaves),
				}, update_modified=False)
	except Exception as e:
		frappe.log_error(f"Justificacao {doc.name}: erro ao reverter férias: {e}", "SIGOS Faltas Vermelhas")


def _reverter_ferias_faltas_vermelhas(doc):
	"""Cancel the Leave Ledger Entry (if any) this slip created for Vermelha
	faltas, so cancelling/correcting a payroll run doesn't leave a stale férias
	deduction behind."""
	nome = frappe.db.get_value("Leave Ledger Entry", {
		"transaction_type": "Salary Slip", "transaction_name": doc.name, "docstatus": 1,
	})
	if not nome:
		return
	try:
		lle = frappe.get_doc("Leave Ledger Entry", nome)
		lle.flags.ignore_permissions = True
		lle.cancel()
	except Exception as e:
		frappe.log_error(
			f"SalarySlip {doc.name}: erro ao reverter abatimento de férias (faltas vermelhas): {e}",
			"SIGOS Faltas Vermelhas",
		)
