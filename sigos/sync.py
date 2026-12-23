import frappe
from sigos.security_ops.doctype.vigilante.vigilante import VIGILANTE_TO_EMP_STATUS

# ─── Status maps ───────────────────────────────────────────────────────────────
# Reverse status is intentionally narrow: only Suspended→Inactivo and Left→Demitido
# are unambiguous; "Active" maps to several Vigilante states so we don't push it back.
_EMP_TO_VIGILANTE_STATUS = {
	"Suspended": "Inactivo",
	"Left":      "Demitido",
}

# ─── Value-mapped fields ───────────────────────────────────────────────────────
SEXO_TO_GENDER = {"Masculino": "Male", "Feminino": "Female"}
GENDER_TO_SEXO = {v: k for k, v in SEXO_TO_GENDER.items()}

ESTCIVIL_TO_MARITAL = {
	"Solteiro": "Single", "Casado": "Married", "Divorciado": "Divorced",
	"Viúvo": "Widowed", "União de Facto": "Married",
}
MARITAL_TO_ESTCIVIL = {
	"Single": "Solteiro", "Married": "Casado", "Divorced": "Divorciado", "Widowed": "Viúvo",
}

# ─── Field maps (Vigilante field, Employee field) ──────────────────────────────
# Personal data — BIDIRECTIONAL (either side may be the source of truth).
_PERSONAL = [
	("data_de_nascimento",   "date_of_birth"),
	("contacto",             "cell_number"),
	("contacto_alternativo", "custom_contacto_alternativo"),
	("email",                "personal_email"),
	("data_admissao",        "date_of_joining"),
	("empresa",              "company"),
	("mecanografico",        "custom_mecanografico"),
	("nuit",                 "custom_nuit"),
	("documento",            "custom_tipo_documento"),
	("numero_documento",     "custom_numero_documento"),
	("residencia",           "custom_residencia"),
	("dependentes",          "custom_dependentes"),
	("inss",                 "custom_inss"),
	("banco",                "custom_banco"),
	("conta",                "custom_conta"),
	("nib",                  "custom_contanib"),
]

# Operational data — FORWARD ONLY (Vigilante owns these; Employee fields are
# read-only mirrors, so we never push them back).
_OPS_MIRROR = [
	("categoria",           "custom_categoria"),
	("regime_do_vigilante", "custom_regime"),
	("posto_de_vigilancia", "custom_posto"),
	("delegacao",           "custom_delegacao"),
	("cliente",             "custom_cliente"),
	("projecto",            "custom_project"),
	("tipo_de_vigilante",   "custom_tipo_de_vigilante"),
	("idade",               "custom_idade"),
	("status",              "custom_estado_operacional"),
]


def _copy(src, dst, src_field, dst_field):
	"""
	Copy src_field→dst_field when the SOURCE has a real value and it differs.
	Fill, don't clear: an empty source must never blank out the destination
	(it would wipe required fields like Employee.date_of_joining / company).
	"""
	if not hasattr(dst, dst_field):
		return False
	val = getattr(src, src_field, None)
	if val in (None, ""):
		return False
	if getattr(dst, dst_field, None) != val:
		setattr(dst, dst_field, val)
		return True
	return False


def _mirror(src, dst, src_field, dst_field):
	"""
	Copy src_field→dst_field unconditionally — fills AND clears. Only for
	_OPS_MIRROR: Vigilante is the sole owner of those fields (Employee's side is
	a read-only mirror), so an empty source correctly blanks a stale Employee
	value too — e.g. posto/regime/delegação/tipo released when the guard is
	benched (Reserva) or suspended (Inactivo) via colocar_em_reserva/inactivar
	or Rotatividade's "Enviar para Reserva". Never use this for _PERSONAL —
	see _copy's warning about wiping required fields.
	"""
	if not hasattr(dst, dst_field):
		return False
	val = getattr(src, src_field, None) or None
	if getattr(dst, dst_field, None) != val:
		setattr(dst, dst_field, val)
		return True
	return False


# ─── Vigilante → Employee ──────────────────────────────────────────────────────

def vigilante_to_employee(doc, method=None):
	if doc.flags.get("ignore_sync"):
		return
	if not doc.funcionario:
		return

	try:
		emp = frappe.get_doc("Employee", doc.funcionario)
		emp.flags.ignore_sync = True
		changed = False

		# Status
		new_status = VIGILANTE_TO_EMP_STATUS.get(doc.status)
		if new_status and emp.status != new_status:
			emp.status = new_status
			changed = True

		# Name → first/last (HRMS rebuilds employee_name from the parts)
		if doc.nome_completo:
			parts = doc.nome_completo.strip().split()
			first = parts[0] if parts else doc.nome_completo
			last  = " ".join(parts[1:]) if len(parts) > 1 else ""
			if emp.first_name != first or (emp.last_name or "") != last:
				emp.first_name = first
				emp.last_name = last
				emp.employee_name = doc.nome_completo
				changed = True

		# Sexo → gender
		if doc.sexo:
			gender = SEXO_TO_GENDER.get(doc.sexo)
			if gender and emp.gender != gender:
				emp.gender = gender
				changed = True

		# Estado civil → marital_status
		if doc.estado_civil:
			marital = ESTCIVIL_TO_MARITAL.get(doc.estado_civil)
			if marital and getattr(emp, "marital_status", None) != marital:
				emp.marital_status = marital
				changed = True

		# Personal (bidirectional, fill-only) + operational (forward-only, fill-and-clear)
		for vig_f, emp_f in _PERSONAL:
			if _copy(doc, emp, vig_f, emp_f):
				changed = True
		for vig_f, emp_f in _OPS_MIRROR:
			if _mirror(doc, emp, vig_f, emp_f):
				changed = True

		# Keep relieving_date coherent with the Employee status:
		#  - Left  -> HRMS requires one; fill with today if a direct DB write left it empty
		#  - Active -> a working employee must NOT carry a leaving date (readmissão); clear it,
		#    otherwise HR/payroll keep treating them as having left on that date.
		if emp.status == "Left" and not emp.get("relieving_date"):
			from frappe.utils import today
			emp.relieving_date = today()
			changed = True
		elif emp.status == "Active" and emp.get("relieving_date"):
			emp.relieving_date = None
			changed = True

		if changed:
			emp.save(ignore_permissions=True)

	except Exception as e:
		frappe.log_error(f"Sync Vigilante→Employee falhou [{doc.name}]: {e}", "SIGOS Sync")

	try:
		actualizar_ssa_contrato([doc.name])
	except Exception as e:
		frappe.log_error(f"Sync Vigilante→SSA falhou [{doc.name}]: {e}", "SIGOS Sync")


# ─── Employee → Vigilante ──────────────────────────────────────────────────────

def employee_before_rename(doc, method=None, old=None, new=None, merge=False):
	"""Rename → "Merge with existing" repoints every link to `new` — Vigilante.funcionario
	included — without a Version. Merging the Employees of two DIFFERENT guards left
	both Vigilantes on one Employee (one slip a month for two people, the name flipping
	on every save). Same person twice → Duplicados De Vigilante, which merges both sides."""
	if not merge or not old or not new or old == new:
		return
	de = set(frappe.get_all("Vigilante", filters={"funcionario": old}, pluck="name"))
	para = set(frappe.get_all("Vigilante", filters={"funcionario": new}, pluck="name"))
	if de and para and de != para:
		frappe.throw(
			frappe._("Não é possível fundir <b>{0}</b> em <b>{1}</b>: pertencem a vigilantes diferentes "
			  "(<b>{2}</b> / <b>{3}</b>). Se for a mesma pessoa, funda os vigilantes em "
			  "<b>Duplicados De Vigilante</b>.").format(old, new, ", ".join(sorted(de)), ", ".join(sorted(para))),
			title=frappe._("Fusão de Funcionários Bloqueada"),
		)


def employee_to_vigilante(doc, method=None):
	if doc.flags.get("ignore_sync"):
		return

	vigilante_name = frappe.db.get_value("Vigilante", {"funcionario": doc.name}, "name")
	if not vigilante_name:
		return

	try:
		vig = frappe.get_doc("Vigilante", vigilante_name)
		vig.flags.ignore_sync = True
		changed = False

		# Name (employee_name → nome_completo)
		if doc.employee_name and vig.nome_completo != doc.employee_name:
			vig.nome_completo = doc.employee_name
			changed = True

		# Gender → sexo
		if doc.gender:
			sexo = GENDER_TO_SEXO.get(doc.gender)
			if sexo and vig.sexo != sexo:
				vig.sexo = sexo
				changed = True

		# Marital status → estado civil
		if getattr(doc, "marital_status", None):
			estciv = MARITAL_TO_ESTCIVIL.get(doc.marital_status)
			if estciv and vig.estado_civil != estciv:
				vig.estado_civil = estciv
				changed = True

		# Personal direct fields (ops mirrors are NOT pushed back — Vigilante owns them)
		for vig_f, emp_f in _PERSONAL:
			if _copy(doc, vig, emp_f, vig_f):
				changed = True

		# Status: Suspended/Left → Inactivo/Demitido
		new_vig_status = _EMP_TO_VIGILANTE_STATUS.get(doc.status)
		if new_vig_status and vig.status != new_vig_status:
			vig.status = new_vig_status
			changed = True

		if changed:
			vig.save(ignore_permissions=True)

	except Exception as e:
		frappe.log_error(f"Sync Employee→Vigilante falhou [{doc.name}]: {e}", "SIGOS Sync")


# ─── Bulk consistency (paths that skip on_update) ──────────────────────────────
# Several writers (Posto propagation, Project customer change, imports, db.set_value
# anywhere) change a Vigilante without firing on_update, so vigilante_to_employee never
# runs. These set-based helpers bring the live chain back in line:
#   Project.customer → Posto.cliente → Vigilante.cliente → Employee.custom_cliente
#   Vigilante (_OPS_MIRROR fields) → Employee
#   Vigilante.projecto/cliente → the Salary Structure Assignment IN FORCE (setting)
# Submitted Salary Slips are NEVER touched: each records which contract paid that month.

_NUMERICOS = {"Int", "Float", "Currency", "Check", "Percent"}


def definicao(campo, padrao):
	"""SIGOS Settings value, or `padrao` when it was never saved (a Check never saved
	reads as 0 through get_single_value — this tells that apart from an explicit 0)."""
	from sigos.utils import valor_settings_bruto
	v = valor_settings_bruto(campo)
	return padrao if v in (None, "") else v


def _colunas_espelho(pares=None):
	"""(Vigilante, Employee) pairs — _OPS_MIRROR by default — whose columns exist on
	this site, with a flag for numeric columns (compared as numbers, not as text)."""
	vmeta, emeta = frappe.get_meta("Vigilante"), frappe.get_meta("Employee")
	out = []
	for vf, ef in (pares or _OPS_MIRROR):
		df = emeta.get_field(ef)
		if df and vmeta.get_field(vf):
			out.append((vf, ef, df.fieldtype in _NUMERICOS))
	return out


def _cond_vigilantes(vigilantes, alias="v"):
	if vigilantes is None:
		return "", {}
	return f" AND {alias}.name IN %(vigs)s", {"vigs": tuple(vigilantes) or ("",)}


def employees_dessincronizados(vigilantes=None, pares=None):
	"""{vigilante: [(vig_field, emp_field, vig_value, emp_value), ...]} for every
	Employee whose ops-mirror fields (or `pares`) differ from its Vigilante."""
	cols = _colunas_espelho(pares)
	if not cols:
		return {}
	cond, params = _cond_vigilantes(vigilantes)
	sel = ", ".join(f"v.`{vf}` AS `v__{vf}`, e.`{ef}` AS `e__{ef}`" for vf, ef, _n in cols)
	rows = frappe.db.sql(
		f"""SELECT v.name, {sel}
		FROM `tabVigilante` v JOIN `tabEmployee` e ON e.name = v.funcionario
		WHERE 1=1 {cond}""",
		params, as_dict=True,
	)
	out = {}
	for r in rows:
		difs = []
		for vf, ef, numerico in cols:
			a, b = r[f"v__{vf}"], r[f"e__{ef}"]
			if numerico:
				igual = (a or 0) == (b or 0)
			else:
				igual = str(a or "").strip() == str(b or "").strip()
			if not igual:
				difs.append((vf, ef, a, b))
		if difs:
			out[r.name] = difs
	return out


def reparar_employees(vigilantes=None):
	"""Copy every _OPS_MIRROR field Vigilante → Employee where they differ (same
	fill-and-clear semantics as _mirror). Returns the number of Employees fixed."""
	alvos = employees_dessincronizados(vigilantes)
	for vig, difs in alvos.items():
		emp = frappe.db.get_value("Vigilante", vig, "funcionario")
		frappe.db.set_value(
			"Employee", emp, {ef: (a if a not in ("",) else None) for _vf, ef, a, _b in difs},
			update_modified=False,
		)
	return len(alvos)


def actualizar_ssa_contrato(vigilantes=None):
	"""Point the Salary Structure Assignment in force (latest submitted) at the guard's
	current projecto/cliente. aplicar_salario_base only creates a new SSA when the
	AMOUNT changes, so a move to another contract at the same salary left the SSA —
	and, with projecto_da_folha = Estrutura Salarial, the slip — on the old client.
	Fill, never blank: a guard with no projecto (Reserva) keeps the last contract.
	Past slips are untouched (they carry their own custom_projecto).
	Off with SIGOS Settings.actualizar_ssa_ao_mudar_contrato. Returns SSAs changed."""
	if not frappe.utils.cint(definicao("actualizar_ssa_ao_mudar_contrato", 1)):
		return 0
	if not frappe.db.has_column("Salary Structure Assignment", "custom_project"):
		return 0
	cond, params = _cond_vigilantes(vigilantes)
	rows = frappe.db.sql(
		f"""SELECT ssa.name, v.projecto, v.cliente
		FROM `tabVigilante` v
		JOIN `tabSalary Structure Assignment` ssa
		  ON ssa.employee = v.funcionario AND ssa.docstatus = 1
		 AND ssa.from_date = (SELECT MAX(s2.from_date) FROM `tabSalary Structure Assignment` s2
		                      WHERE s2.employee = v.funcionario AND s2.docstatus = 1)
		WHERE IFNULL(v.projecto, '') != ''
		  AND (NOT (IFNULL(ssa.custom_project, '') <=> v.projecto)
		       OR NOT (IFNULL(ssa.custom_cliente, '') <=> IFNULL(v.cliente, '')))
		  {cond}""",
		params, as_dict=True,
	)
	for r in rows:
		frappe.db.set_value("Salary Structure Assignment", r.name,
			{"custom_project": r.projecto, "custom_cliente": r.cliente or None}, update_modified=False)
	return len(rows)


def dados_pessoais_diferentes(vigilantes=None):
	"""Same as employees_dessincronizados, for the BIDIRECTIONAL personal fields
	(mecanográfico, NIB, conta, banco, NUIT, INSS…). Never auto-repaired: either side
	may be the right one, so a person picks (Saúde SIGOS)."""
	return employees_dessincronizados(vigilantes, _PERSONAL)


def copiar_dados_pessoais(vigilante, de="Vigilante"):
	"""Copy the differing personal fields from one side to the other, through a real
	save so validations (e.g. mecanográfico único) still apply."""
	difs = dados_pessoais_diferentes([vigilante]).get(vigilante)
	if not difs:
		return 0
	# fill, never blank (same rule as _copy): an empty source would wipe required
	# fields like Employee.date_of_joining / company
	if de == "Vigilante":
		alvo = frappe.get_doc("Employee", frappe.db.get_value("Vigilante", vigilante, "funcionario"))
		mudancas = [(ef, a) for _vf, ef, a, _b in difs if a not in (None, "")]
	else:
		alvo = frappe.get_doc("Vigilante", vigilante)
		mudancas = [(vf, b) for vf, _ef, _a, b in difs if b not in (None, "")]
	if not mudancas:
		frappe.throw(frappe._("O {0} não tem valores para copiar (os campos estão vazios).").format(frappe._(de)))
	for campo, valor in mudancas:
		alvo.set(campo, valor)
	alvo.flags.ignore_sync = True
	alvo.save(ignore_permissions=True)
	return len(mudancas)


def clientes_fora_do_contrato(projectos=None):
	"""Rows (doctype, name, campo, actual, esperado) where a live record's cliente
	disagrees with its contract's Project.customer (or, for escalas, its posto)."""
	cond_p = " AND p.name IN %(projs)s" if projectos is not None else ""
	params = {"projs": tuple(projectos or ()) or ("",)}
	out = []
	for dt, tabela, campo_proj in (
		("Posto De Vigilancia", "tabPosto De Vigilancia", "project"),
		("Vigilante", "tabVigilante", "projecto"),
	):
		for r in frappe.db.sql(
			f"""SELECT x.name, x.cliente, p.customer
			FROM `{tabela}` x JOIN `tabProject` p ON p.name = x.`{campo_proj}`
			WHERE NOT (IFNULL(x.cliente, '') <=> IFNULL(p.customer, '')) {cond_p}""",
			params, as_dict=True,
		):
			out.append((dt, r.name, "cliente", r.cliente, r.customer))
	if frappe.db.has_column("Escala Do Vigilante", "cliente"):
		cond_e = " AND ps.project IN %(projs)s" if projectos is not None else ""
		for r in frappe.db.sql(
			f"""SELECT es.name, es.cliente, ps.cliente AS esperado
			FROM `tabEscala Do Vigilante` es
			JOIN `tabPosto De Vigilancia` ps ON ps.name = es.posto_de_vigilancia
			WHERE ps.project IS NOT NULL AND ps.project != ''
			  AND NOT (IFNULL(es.cliente, '') <=> IFNULL(ps.cliente, '')) {cond_e}""",
			params, as_dict=True,
		):
			out.append(("Escala Do Vigilante", r.name, "cliente", r.cliente, r.esperado))
	return out


def alinhar_clientes_ao_contrato(projectos=None):
	"""Posto/Vigilante/Escala cliente := their contract's customer, then re-mirror the
	affected Employees. Returns the number of records changed."""
	difs = clientes_fora_do_contrato(projectos)
	vigs = []
	for dt, name, campo, _actual, esperado in difs:
		frappe.db.set_value(dt, name, campo, esperado or None, update_modified=False)
		if dt == "Vigilante":
			vigs.append(name)
		elif dt == "Posto De Vigilancia":
			vigs += frappe.get_all("Vigilante", filters={"posto_de_vigilancia": name}, pluck="name")
	if projectos is not None:
		# nome_do_projecto is a fetch_from copy too — keep it in step with a renamed contract
		frappe.db.sql(
			"""UPDATE `tabVigilante` v JOIN `tabProject` p ON p.name = v.projecto
			SET v.nome_do_projecto = p.project_name
			WHERE p.name IN %(projs)s AND NOT (IFNULL(v.nome_do_projecto, '') <=> IFNULL(p.project_name, ''))""",
			{"projs": tuple(projectos) or ("",)},
		)
		vigs += frappe.get_all("Vigilante", filters={"projecto": ["in", list(projectos)]}, pluck="name")
	if vigs:
		vigs = list(set(vigs))
		reparar_employees(vigs)
		actualizar_ssa_contrato(vigs)
	return len(difs)


def project_on_update(doc, method=None):
	"""A contract's customer (or name) changed: existing Postos, their guards, escalas
	and Employees only pick it up through fetch_from on their OWN next save — push it
	now so live payroll/ops filters don't keep the old client."""
	antes = doc.get_doc_before_save()
	if not antes or (antes.customer == doc.customer and antes.project_name == doc.project_name):
		return
	n = alinhar_clientes_ao_contrato([doc.name])
	if n:
		frappe.msgprint(
			frappe._("Cliente actualizado em {0} registo(s) ligados a este contrato.").format(n),
			indicator="blue", alert=True,
		)


def reparar_tudo():
	"""Daily safety net (tasks.daily): realign contract clients and Employee mirrors.
	Off with SIGOS Settings.reparacao_diaria_sincronizacao (Saúde SIGOS still flags)."""
	if not frappe.utils.cint(definicao("reparacao_diaria_sincronizacao", 1)):
		return
	try:
		n_cli = alinhar_clientes_ao_contrato()
		n_emp = reparar_employees()
		n_ssa = actualizar_ssa_contrato()
		frappe.db.commit()
		if n_cli or n_emp or n_ssa:
			frappe.log_error(
				f"Reparados automaticamente: {n_cli} cliente(s) fora do contrato, "
				f"{n_emp} Employee(s) dessincronizado(s) do Vigilante, "
				f"{n_ssa} Estrutura(s) Salarial(is) no contrato antigo. Algum caminho está a "
				f"gravar sem passar pelo sync — investigar se repetir.",
				"SIGOS Sync (reparação diária)",
			)
	except Exception as ex:
		frappe.db.rollback()
		frappe.log_error(f"Reparação diária de sincronização falhou: {ex}", "SIGOS Sync")
