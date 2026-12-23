"""
Administrativos — Employees with NO Vigilante (custom_vigilante empty, ADM-.## series).
A vigilante's salary is resolved from the contract/regime via the Vigilante; an
administrativo's is set directly here, on a Salary Structure Assignment.

  - Employee tab "Salário & INSS" (permlevel 2 — HR only, see garantir_permissao_rh_employee):
      custom_regime_inss (Normal / Isento / Pensionista) — read by the INSS component's
      condition/formula in the Salary Structure (HRMS merges the Employee doc into the
      formula context), so IRPS and everything after it stay consistent;
      custom_salario_base_actual / custom_estrutura_salarial_actual / custom_salario_desde —
      read-only mirrors of the SSA in force (sincronizar_salario, on SSA submit/cancel + daily);
      custom_subsidios_fixos — fixed monthly earnings (salary_slip_hooks._add_subsidios_fixos).
  - Page "Salários Administrativos" — bulk version of the same actions.
"""

import json

import frappe
from frappe import _
from frappe.utils import flt, getdate, today

PAPEIS_SALARIO = ("System Manager", "SIGOS Manager", "Aprovador RH", "RH Normal")
# Roles that see + edit the Employee "Salário & INSS" tab (permlevel 2).
PAPEIS_TAB_SALARIO = PAPEIS_SALARIO + ("HR Manager",)
REGIMES_INSS = ("Normal", "Isento", "Pensionista")


def _parse_lista(valor):
	if isinstance(valor, str):
		valor = json.loads(valor) if valor else []
	return list(valor or [])


# ─── SSA in force + Employee mirrors ────────────────────────────────────────────

def ssa_em_vigor(employee):
	"""Submitted SSA in force today (latest from_date <= today); else the earliest
	future one (a newly-admitted employee); else None."""
	campos = ["name", "salary_structure", "base", "from_date"]
	ssa = frappe.get_all(
		"Salary Structure Assignment",
		filters={"employee": employee, "docstatus": 1, "from_date": ["<=", today()]},
		fields=campos, order_by="from_date desc", limit=1,
	)
	if not ssa:
		ssa = frappe.get_all(
			"Salary Structure Assignment",
			filters={"employee": employee, "docstatus": 1},
			fields=campos, order_by="from_date asc", limit=1,
		)
	return ssa[0] if ssa else None


def sincronizar_salario(employee):
	"""Refresh the Employee's read-only salary mirrors from the SSA in force."""
	if not employee or not frappe.db.has_column("Employee", "custom_salario_base_actual"):
		return
	frappe.db.set_value("Employee", employee, _espelho_salario(employee), update_modified=False)


def _espelho_salario(employee):
	ssa = ssa_em_vigor(employee)
	return {
		"custom_salario_base_actual": flt(ssa.base) if ssa else 0,
		"custom_estrutura_salarial_actual": ssa.salary_structure if ssa else None,
		"custom_salario_desde": ssa.from_date if ssa else None,
	}


def employee_validate(doc, method=None):
	"""Employee validate (hooks.py): a form opened before the SSA was submitted still holds
	the old mirrors, and saving it would write them back — always take the SSA's."""
	if not doc.get("custom_vigilante") and doc.get("custom_estado_operacional"):
		# mirror of Vigilante.status only — an administrativo has none, and the Select
		# (no blank option) would otherwise default to "Pre-Adimissão RH" forever
		doc.custom_estado_operacional = None
	if doc.is_new() or not doc.meta.has_field("custom_salario_base_actual"):
		return
	doc.update(_espelho_salario(doc.name))


def ao_mudar_ssa(doc, method=None):
	"""Salary Structure Assignment on_submit / on_cancel (hooks.py)."""
	try:
		sincronizar_salario(doc.employee)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "SIGOS Sincronizar Salário Employee")


def sincronizar_ssa_do_dia():
	"""Daily: an SSA dated today (set in advance) becomes the one in force."""
	for emp in frappe.get_all(
		"Salary Structure Assignment",
		filters={"docstatus": 1, "from_date": today()},
		pluck="employee", distinct=True,
	):
		sincronizar_salario(emp)


# ─── Assign salary / structure (one employee) ───────────────────────────────────

def _dados_administrativo(employee):
	emp = frappe.db.get_value(
		"Employee", employee,
		["custom_vigilante", "date_of_joining", "company", "employee_name"], as_dict=True,
	)
	if not emp:
		frappe.throw(_("Funcionário {0} não encontrado.").format(employee))
	if emp.custom_vigilante:
		frappe.throw(
			_("<b>{0}</b> está ligado ao Vigilante <b>{1}</b> — defina o salário por lá para "
			  "manter o piso de salário aplicado nas movimentações.").format(employee, emp.custom_vigilante),
			title=_("Tem Vigilante Associado"),
		)
	return emp


def preparar_ssa(employee, valor=None, estrutura=None, data_efectiva=None):
	"""Resolve what a salary/structure change would do, without writing anything.
	valor None = keep the current base (structure-only change)."""
	emp = _dados_administrativo(employee)
	atual = ssa_em_vigor(employee)
	base_atual = flt(atual.base) if atual else 0

	valor = flt(valor) if valor not in (None, "") else base_atual
	if valor <= 0:
		frappe.throw(
			_("Indique um salário maior que zero para <b>{0}</b>.").format(emp.employee_name or employee),
			title=_("Valor Inválido"),
		)

	estrutura = (
		estrutura
		or (atual.salary_structure if atual else None)
		or frappe.db.get_single_value("SIGOS Settings", "estrutura_salarial_padrao")
	)
	if not estrutura:
		frappe.throw(_(
			"Escolha a Estrutura Salarial ou defina a <b>Estrutura Salarial Padrão</b> em SIGOS Settings."
		), title=_("Estrutura Salarial em Falta"))

	efetiva = getdate(data_efectiva) if data_efectiva else getdate(today() if atual else (emp.date_of_joining or today()))
	if emp.date_of_joining and efetiva < getdate(emp.date_of_joining):
		efetiva = getdate(emp.date_of_joining)
	if atual and efetiva < getdate(atual.from_date):
		frappe.throw(
			_("A data efectiva não pode ser anterior à estrutura em vigor ({0}).").format(
				frappe.format_value(atual.from_date, {"fieldtype": "Date"})
			),
			title=_("Data Inválida"),
		)

	return frappe._dict(
		emp=emp, atual=atual, base_atual=base_atual, valor=valor, estrutura=estrutura, efetiva=efetiva,
		sem_alteracao=bool(atual and valor == base_atual and estrutura == atual.salary_structure),
		reducao=bool(atual and valor < base_atual),
	)


def aplicar_ssa(employee, plano):
	"""Write (insert + submit) the SSA described by preparar_ssa's plano."""
	if plano.sem_alteracao:
		return
	conta_pagar = frappe.db.get_single_value("SIGOS Settings", "payroll_payable_account")
	dup = frappe.db.get_value("Salary Structure Assignment", {
		"employee": employee, "from_date": plano.efetiva, "docstatus": ["<", 2],
	}, ["name", "docstatus"], as_dict=True)

	if dup and dup.docstatus == 1:
		# Same day re-assignment: cancel the one submitted today and replace it.
		antigo = frappe.get_doc("Salary Structure Assignment", dup.name)
		antigo.flags.ignore_permissions = True
		antigo.cancel()
		dup = None

	if dup:
		ssa = frappe.get_doc("Salary Structure Assignment", dup.name)
		ssa.salary_structure = plano.estrutura
		ssa.base = plano.valor
	else:
		ssa = frappe.get_doc({
			"doctype": "Salary Structure Assignment",
			"employee": employee,
			"salary_structure": plano.estrutura,
			"from_date": plano.efetiva,
			"base": plano.valor,
			"company": plano.emp.company,
		})
	if conta_pagar:
		ssa.payroll_payable_account = conta_pagar
	ssa.flags.ignore_permissions = True
	ssa.save()
	ssa.submit()

	sincronizar_salario(employee)
	frappe.get_doc("Employee", employee).add_comment(
		"Info",
		_("Salário base definido para <b>{0}</b> — estrutura <b>{1}</b>, a partir de {2}.").format(
			frappe.format_value(plano.valor, {"fieldtype": "Currency"}),
			plano.estrutura,
			frappe.format_value(plano.efetiva, {"fieldtype": "Date"}),
		),
	)


def definir_salario(employee, valor=None, estrutura=None, data_efectiva=None, confirmar_reducao=0):
	"""Single-employee entry point (sigos.api.definir_salario_administrativo wraps it)."""
	frappe.only_for(PAPEIS_SALARIO)
	plano = preparar_ssa(employee, valor, estrutura, data_efectiva)
	if plano.sem_alteracao:
		return {"base": plano.valor, "estrutura": plano.estrutura}
	if plano.reducao and not int(confirmar_reducao or 0):
		return {"requires_confirm": 1, "atual": plano.base_atual, "novo": plano.valor}
	aplicar_ssa(employee, plano)
	return {"base": plano.valor, "estrutura": plano.estrutura}


# ─── Bulk page: Salários Administrativos ────────────────────────────────────────

@frappe.whitelist()
def get_salarios_administrativos(filters=None):
	frappe.only_for(PAPEIS_SALARIO)
	f = frappe._dict(json.loads(filters) if isinstance(filters, str) else (filters or {}))

	cond = {"status": "Active", "custom_vigilante": ["is", "not set"]}
	if f.departamento:
		cond["department"] = f.departamento
	if f.empresa:
		cond["company"] = f.empresa
	if f.regime_inss:
		cond["custom_regime_inss"] = f.regime_inss
	or_filters = None
	if f.search:
		or_filters = {"employee_name": ["like", f"%{f.search}%"], "name": ["like", f"%{f.search}%"]}

	rows = frappe.get_all(
		"Employee",
		filters=cond,
		or_filters=or_filters,
		fields=["name", "employee_name", "designation", "department", "company", "date_of_joining",
				"custom_regime_inss", "custom_salario_base_actual",
				"custom_estrutura_salarial_actual", "custom_salario_desde"],
		order_by="employee_name asc",
		limit_page_length=0,
	)

	subsidios = {}
	if rows:
		for s in frappe.db.sql("""
			SELECT parent, SUM(valor) AS total, COUNT(*) AS n
			FROM `tabSubsidio Fixo Funcionario`
			WHERE parenttype = 'Employee' AND parentfield = 'custom_subsidios_fixos'
			  AND parent IN %(nomes)s
			  AND (desde IS NULL OR desde <= %(hoje)s)
			  AND (ate IS NULL OR ate >= %(hoje)s)
			GROUP BY parent
		""", {"nomes": tuple(r.name for r in rows), "hoje": today()}, as_dict=True):
			subsidios[s.parent] = s

	for r in rows:
		s = subsidios.get(r.name)
		r.subsidios_total = flt(s.total) if s else 0
		r.subsidios_n = int(s.n) if s else 0
		r.custom_regime_inss = r.custom_regime_inss or "Normal"

	if int(f.so_sem_salario or 0):
		rows = [r for r in rows if not flt(r.custom_salario_base_actual)]

	stats = {
		"total": len(rows),
		"sem_salario": sum(1 for r in rows if not flt(r.custom_salario_base_actual)),
		"isentos": sum(1 for r in rows if r.custom_regime_inss == "Isento"),
		"pensionistas": sum(1 for r in rows if r.custom_regime_inss == "Pensionista"),
		"massa_salarial": sum(flt(r.custom_salario_base_actual) + r.subsidios_total for r in rows),
	}
	return {"rows": rows, "stats": stats}


@frappe.whitelist()
def definir_salario_bulk(employees, valor=None, estrutura=None, data_efectiva=None, confirmar_reducao=0):
	"""Same salary and/or structure for several administrativos. valor empty = keep each
	one's own base (structure-only change). Pay-cut safety like the single path: if any
	base would go DOWN, nothing is written until confirmed."""
	frappe.only_for(PAPEIS_SALARIO)
	employees = _parse_lista(employees)
	if not employees:
		frappe.throw(_("Seleccione pelo menos um funcionário."))
	if valor in (None, "", 0, "0") and not estrutura:
		frappe.throw(_("Indique o novo salário e/ou a estrutura salarial."))

	planos = {e: preparar_ssa(e, valor or None, estrutura, data_efectiva) for e in employees}

	if not int(confirmar_reducao or 0):
		reducoes = [e for e, p in planos.items() if p.reducao]
		if reducoes:
			return {"requires_confirm": 1, "reducoes": reducoes, "novo": flt(valor)}

	n = 0
	for e, p in planos.items():
		if p.sem_alteracao:
			continue
		aplicar_ssa(e, p)
		n += 1
	return {"n": n, "sem_alteracao": len(employees) - n}


@frappe.whitelist()
def definir_regime_inss_bulk(employees, regime):
	frappe.only_for(PAPEIS_SALARIO)
	employees = _parse_lista(employees)
	if regime not in REGIMES_INSS:
		frappe.throw(_("Regime INSS inválido: {0}").format(regime))
	for e in employees:
		frappe.db.set_value("Employee", e, "custom_regime_inss", regime)
		frappe.clear_document_cache("Employee", e)  # HRMS reads it via get_cached_doc
		frappe.get_doc("Employee", e).add_comment("Info", _("Regime INSS definido para <b>{0}</b>.").format(regime))
	return {"n": len(employees)}


# ─── Install: HR-only permlevel 2 on Employee ───────────────────────────────────

def garantir_permissao_rh_employee():
	"""The 'Salário & INSS' tab is permlevel 2: only HR roles may read/write it.
	add_permission copies Employee's standard rules into Custom DocPerm first, so
	existing access is untouched. Idempotent (after_migrate)."""
	from frappe.permissions import add_permission

	try:
		filtro = lambda role: {"parent": "Employee", "role": role, "permlevel": 2, "if_owner": 0}  # noqa: E731
		for role in PAPEIS_TAB_SALARIO:
			if not frappe.db.exists("Role", role):
				continue
			if not frappe.db.get_value("Custom DocPerm", filtro(role)):
				add_permission("Employee", role, 2)
			nome = frappe.db.get_value("Custom DocPerm", filtro(role))
			if nome:
				frappe.db.set_value("Custom DocPerm", nome, {"read": 1, "write": 1})
		frappe.clear_cache(doctype="Employee")
	except Exception:
		frappe.log_error(frappe.get_traceback(), "SIGOS Permissão RH Employee")
