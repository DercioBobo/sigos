"""
Payroll Entry hooks for SIGOS.

(1) Keeps the Payroll Entry's Payroll Payable account in step with the one
configured in SIGOS Settings — the same account the auto-created Salary
Structure Assignments use (see sigos.api._aplicar_salario_base_vigilante). We
only fill it when blank, so a deliberate per-run choice in the UI is never
clobbered.

(2) Narrows the "Get Employees" result by Grupo de Cliente / Cliente / Delegação /
Projecto / Situação / Categoria (custom_customer_group / custom_customer / custom_delegacao /
custom_project / custom_situacao / custom_categorias — SIGOS Setup custom fields). Deliberately does
NOT touch HRMS's own employee-fetch query (its internals aren't something we want
to depend on across upgrades) — instead it PRUNES the `employees` child table
after HRMS has already populated it, right before save. Re-run "Get Employee
Details" after changing a filter so the table is refetched before pruning.

Wire-up (hooks.py):
    "Payroll Entry": {
        "before_validate": "sigos.payroll_ext.payroll_entry_hooks.before_validate",
    }
"""

import frappe


def before_validate(doc, method):
	_default_payroll_payable_account(doc)
	_filtrar_employees_por_criterio(doc)
	_excluir_salarios_congelados(doc)
	_excluir_ja_processados(doc)


def _excluir_ja_processados(doc):
	"""Employees who already have a non-cancelled Salary Slip (draft OR submitted)
	overlapping this period from ANOTHER Payroll Entry (or made by hand) are pruned.
	HRMS alone doesn't cover it: remove_payrolled_employees only drops SUBMITTED
	slips with the exact same dates, and SalarySlip.check_existing only looks inside
	the SAME Payroll Entry — so running a client per projecto and then the whole
	client again produced a second draft for everyone of the first run (blocked
	only later, at submit, by salary_slip_hooks._validar_periodo_sem_sobreposicao)."""
	linhas = doc.get("employees") or []
	if not linhas or not doc.get("start_date") or not doc.get("end_date"):
		return
	existentes = frappe.get_all(
		"Salary Slip",
		filters=[
			["employee", "in", [l.employee for l in linhas if l.employee]],
			["docstatus", "!=", 2],
			["start_date", "<=", doc.end_date],
			["end_date", ">=", doc.start_date],
		],
		fields=["employee", "name", "payroll_entry", "docstatus"],
	)
	ja = {}
	for s in existentes:
		if doc.name and s.payroll_entry == doc.name:
			continue  # this entry's own slips (re-validate / submit)
		ja.setdefault(s.employee, s)
	if not ja:
		return
	doc.set("employees", [l for l in linhas if l.employee not in ja])
	if doc.meta.has_field("number_of_employees"):
		doc.number_of_employees = len(doc.employees)
	itens = sorted(ja.items())
	resto = len(itens) - 30
	frappe.msgprint(
		f"Retirados desta Payroll Entry <b>{len(itens)}</b> funcionário(s) por já terem recibo neste período: <ul>"
		+ "".join(
			f"<li>{emp} — {s.name} ({'submetido' if s.docstatus == 1 else 'rascunho'}"
			f"{', ' + s.payroll_entry if s.payroll_entry else ', manual'})</li>"
			for emp, s in itens[:30]
		)
		+ (f"<li>… e mais {resto}</li>" if resto > 0 else "")
		+ "</ul>Para refazer um recibo, apague ou cancele o existente primeiro.",
		title="Já Processados",
		indicator="orange",
	)


def _excluir_salarios_congelados(doc):
	"""Guards with Salário Congelado (Abandono de Posto / Doente) are never paid by a
	Payroll Entry — pruned on every save AND on submit (submit re-validates), so
	a freeze applied after "Get Employees" still takes effect. Their months are
	processed after the freeze is lifted."""
	from sigos.abandono import vigilantes_congelados

	linhas = doc.get("employees") or []
	congelados = vigilantes_congelados([l.employee for l in linhas if l.employee])
	if not congelados:
		return
	doc.set("employees", [l for l in linhas if l.employee not in congelados])
	if doc.meta.has_field("number_of_employees"):
		doc.number_of_employees = len(doc.employees)
	frappe.msgprint(
		"Retirados desta Payroll Entry por terem o <b>salário congelado</b> (Abandono de "
		"Posto): " + ", ".join(f"{emp} ({vig})" for emp, vig in sorted(congelados.items())),
		title="Salários Congelados",
		indicator="orange",
	)


def _default_payroll_payable_account(doc):
	if doc.get("payroll_payable_account"):
		return
	conta = frappe.db.get_single_value("SIGOS Settings", "payroll_payable_account")
	if conta:
		doc.payroll_payable_account = conta


def _filtrar_employees_por_criterio(doc):
	delegacao = doc.get("custom_delegacao")
	grupo_cliente = doc.get("custom_customer_group")
	cliente = doc.get("custom_customer")
	projecto = doc.get("custom_project")
	situacao = doc.get("custom_situacao") or "Activos"
	categorias = {r.categoria for r in doc.get("custom_categorias") or [] if r.categoria}
	excluir_categorias = doc.get("custom_excluir_categorias")
	if not (delegacao or grupo_cliente or cliente or projecto or categorias or situacao != "Todos"):
		return

	linhas = doc.get("employees") or []
	nomes = [l.employee for l in linhas if l.employee]
	if not nomes:
		return

	info_by_emp = {
		e.name: e for e in frappe.get_all(
			"Employee", filters={"name": ["in", nomes]},
			fields=["name", "status", "custom_delegacao", "custom_project", "custom_vigilante", "custom_categoria"],
		)
	}

	cliente_by_vig = {}
	status_vig_by_vig = {}
	vig_names = [e.custom_vigilante for e in info_by_emp.values() if e.custom_vigilante]
	if vig_names and (cliente or grupo_cliente or situacao == "Reserva"):
		for v in frappe.get_all(
			"Vigilante", filters={"name": ["in", vig_names]}, fields=["name", "cliente", "status"],
		):
			cliente_by_vig[v.name] = v.cliente
			status_vig_by_vig[v.name] = v.status

	# Grupo de Cliente lives on Customer, not Vigilante — resolve it once per
	# distinct cliente already gathered above, only when the filter is active.
	grupo_by_cliente = {}
	if grupo_cliente:
		clientes = {c for c in cliente_by_vig.values() if c}
		if clientes:
			for c in frappe.get_all(
				"Customer", filters={"name": ["in", list(clientes)]}, fields=["name", "customer_group"],
			):
				grupo_by_cliente[c.name] = c.customer_group

	def mantem(employee):
		info = info_by_emp.get(employee)
		if not info:
			return True  # can't classify (shouldn't happen) — don't silently drop
		if delegacao and info.custom_delegacao != delegacao:
			return False
		# in the chosen categorias — or, with the tick, in none of them
		if categorias and (info.custom_categoria in categorias) == bool(excluir_categorias):
			return False
		if projecto and info.custom_project != projecto:
			return False
		if cliente and cliente_by_vig.get(info.custom_vigilante) != cliente:
			return False
		if grupo_cliente and grupo_by_cliente.get(cliente_by_vig.get(info.custom_vigilante)) != grupo_cliente:
			return False
		if situacao == "Activos" and info.status != "Active":
			return False
		if situacao == "Demitidos" and info.status != "Left":
			return False
		# Reserva guards have no Cliente/Projecto (cleared on benching), so they're
		# invisible to those filters by construction — this option finds them by
		# Vigilante.status instead, bypassing that gap.
		if situacao == "Reserva" and status_vig_by_vig.get(info.custom_vigilante) != "Reserva":
			return False
		# Administrativos have no Vigilante at all, so custom_delegacao/custom_project
		# (Vigilante-sourced mirrors) are always blank for them too — same invisibility
		# to Cliente/Projecto/Delegação filters, for a different reason.
		if situacao == "Administrativos" and (info.custom_vigilante or info.status != "Active"):
			return False
		return True

	doc.set("employees", [l for l in linhas if mantem(l.employee)])
