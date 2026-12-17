import json
import os
import frappe


def after_install():
	_load_custom_fields()
	_load_default_data()
	_fix_tab_vigilante_do_posto()
	_set_project_naming()
	_clean_project_fields()
	_clean_payroll_entry_fields()
	_add_situacao_options()
	_sync_estado_operacional_options()
	_seccionar_contrato()
	_seccionar_cliente()
	_set_employee_naming()
	_ensure_ferias_leave_type()
	_seed_settings_defaults()
	_garantir_perfil_faturacao()
	_garantir_permissao_rh_employee()


def _garantir_permissao_rh_employee():
	from sigos.administrativos import garantir_permissao_rh_employee
	garantir_permissao_rh_employee()


def after_migrate():
	# "Tab Vigilante Do Posto" is a child table that links to Turno (SIGOS Setup).
	# Frappe syncs modules alphabetically (security_ops before sigos_setup), so
	# Turno may not exist when this doctype is first synced — leaving app=NULL.
	# Orphan detection then deletes it every migrate. We restore it immediately after.
	_fix_tab_vigilante_do_posto()
	# Idempotent — creates any custom fields newly added to custom_fields.json
	# without disturbing existing ones.
	_load_custom_fields()
	_set_project_naming()
	_clean_project_fields()
	_clean_payroll_entry_fields()
	_add_situacao_options()
	_sync_estado_operacional_options()
	_seccionar_contrato()
	_seccionar_cliente()
	_set_employee_naming()
	_ensure_ferias_leave_type()
	_seed_settings_defaults()
	_garantir_perfil_faturacao()
	_garantir_permissao_rh_employee()


def _garantir_perfil_faturacao():
	"""A 'Padrão' billing profile always exists and is the SIGOS Settings default
	(fresh sites; existing ones get theirs from patches.perfis_de_faturacao)."""
	try:
		from sigos.perfil_faturacao import PERFIL, PERFIL_PADRAO
		if not frappe.db.table_exists(PERFIL):
			return
		if not frappe.db.exists(PERFIL, PERFIL_PADRAO) and not frappe.db.count(PERFIL):
			frappe.get_doc({"doctype": PERFIL, "nome": PERFIL_PADRAO}).insert(ignore_permissions=True)
		if (not frappe.db.get_single_value("SIGOS Settings", "perfil_faturacao_padrao")
				and frappe.db.exists(PERFIL, PERFIL_PADRAO)):
			frappe.db.set_single_value("SIGOS Settings", "perfil_faturacao_padrao", PERFIL_PADRAO)
	except Exception as e:
		frappe.log_error(f"SIGOS: perfil de faturação padrão failed: {e}", "SIGOS Install")


def _seed_settings_defaults():
	"""
	Set SIGOS Settings' Link defaults PROGRAMMATICALLY, once their targets are known
	to exist — not as schema-level `default` values on the field. A Single doctype's
	default row is validated (Link targets included) during doctype sync, which runs
	BEFORE after_install/fixtures — so a schema default pointing at a record this app
	itself creates (the "Ferias" Leave Type) or a fixture-seeded Role blocks
	`bench install-app sigos` on every fresh site with a LinkValidationError. Doing it
	here instead, after those exist, sidesteps the ordering problem entirely. Never
	overwrites a value someone already configured; safe to call from after_migrate too
	(fixtures may not have landed yet on the very first install pass).
	"""
	valores = {
		"leave_type_ferias": ("Leave Type", "Ferias"),
		"aprovador_rh": ("Role", "Aprovador RH"),
		"aprovador_operacoes": ("Role", "Aprovador Operações"),
	}
	try:
		settings = frappe.get_single("SIGOS Settings")
		dirty = False
		for fieldname, (doctype, valor) in valores.items():
			if not settings.get(fieldname) and frappe.db.exists(doctype, valor):
				settings.set(fieldname, valor)
				dirty = True
		if dirty:
			settings.save(ignore_permissions=True)
			frappe.db.commit()
	except Exception as e:
		frappe.log_error(f"SIGOS: seed Settings defaults failed: {e}", "SIGOS Install")


def _ensure_ferias_leave_type():
	"""
	Seed the 'Ferias' Leave Type and pin its allocation horizon. _load_default_data
	only runs on after_install, so existing sites (after_migrate) need this. The
	far-future custom_allocation_end_date stops HRMS auto-expiring the rolling
	allocation — the SIGOS férias engine owns the 60-day cap/expiry. Idempotent.
	"""
	try:
		if not frappe.db.exists("Leave Type", "Ferias"):
			frappe.get_doc({
				"doctype": "Leave Type",
				"leave_type_name": "Ferias",
				"max_leaves_allowed": 0,
				"is_carry_forward": 0,
				"is_lwp": 0,
				"is_earned_leave": 0,
				"include_holiday": 1,
				"allow_negative": 0,
			}).insert(ignore_permissions=True)
		if frappe.get_meta("Leave Type").has_field("custom_allocation_end_date"):
			if not frappe.db.get_value("Leave Type", "Ferias", "custom_allocation_end_date"):
				frappe.db.set_value(
					"Leave Type", "Ferias", "custom_allocation_end_date", "2099-12-31",
					update_modified=False,
				)
		frappe.db.commit()
	except Exception as e:
		frappe.log_error(f"SIGOS: ensure Ferias Leave Type failed: {e}", "SIGOS Install")


def _set_employee_naming():
	"""
	Employee numbering policy:
	  • Vigilante employees MIRROR the guard's number (VIG-02 → FUNC-02), forced in
	    Vigilante._criar_employee_se_necessario — FUNC- is reserved for them.
	  • Admin (non-vigilante) employees use their own series ADM-.## so the two number
	    spaces never collide.
	So Employees are named by Naming Series, and the series defaults to ADM-.##. The
	vigilante path bypasses the series (forced name), so the ADM counter only advances
	for real admin staff. Idempotent (make_property_setter upserts).
	"""
	try:
		frappe.make_property_setter({
			"doctype": "Employee", "doctype_or_field": "DocField", "fieldname": "naming_series",
			"property": "options", "value": "ADM-.##", "property_type": "Text",
		})
		frappe.make_property_setter({
			"doctype": "Employee", "doctype_or_field": "DocField", "fieldname": "naming_series",
			"property": "default", "value": "ADM-.##", "property_type": "Data",
		})
		# Name employees by their Naming Series so the ADM series applies to admin staff.
		if frappe.db.exists("DocType", "HR Settings"):
			frappe.db.set_single_value("HR Settings", "emp_created_by", "Naming Series")
		frappe.db.commit()
	except Exception as e:
		frappe.log_error(f"SIGOS: set Employee naming failed: {e}", "SIGOS Install")


def _seccionar_contrato():
	"""
	Contract (Project) layout: an RH section (Salários por Regime + Subsídios) and a
	Finance section (método + Faturação por Regime). _load_custom_fields skips fields
	that already exist, so the RH fields that pre-date the RH/Finance split get their
	label/description/position re-synced from custom_fields.json here. Idempotent.
	"""
	try:
		path = os.path.join(os.path.dirname(__file__), "sigos_setup", "custom_fields.json")
		with open(path, encoding="utf-8") as f:
			defs = {d["fieldname"]: d for d in json.load(f) if d.get("dt") == "Project"}
		for fieldname in ("custom_sec_sigos", "custom_regime_rates",
				"custom_total_contratual", "custom_faturacao_regimes",
				"custom_sec_faturacao_regimes", "custom_linhas_adicionais", "custom_sec_faturacao_fim"):
			nome = frappe.db.get_value("Custom Field", {"dt": "Project", "fieldname": fieldname})
			if not nome or fieldname not in defs:
				continue
			for prop in ("label", "description", "insert_after"):
				if defs[fieldname].get(prop) is not None:
					frappe.db.set_value("Custom Field", nome, prop, defs[fieldname][prop],
						update_modified=False)
		# Finance section is single-column now: drop the old layout breaks if a site
		# already created them.
		for fieldname in ("custom_col_faturacao", "custom_sec_faturacao_tab"):
			nome = frappe.db.get_value("Custom Field", {"dt": "Project", "fieldname": fieldname})
			if nome:
				frappe.delete_doc("Custom Field", nome, ignore_permissions=True, force=True)
		frappe.clear_cache(doctype="Project")
	except Exception as e:
		frappe.log_error(f"SIGOS: seccionar contrato failed: {e}", "SIGOS Install")


def _seccionar_cliente():
	"""
	Customer layout: every SIGOS field lives in one 'Faturação SIGOS' tab (Factura /
	Faturação Automática / Tarifas por Regime). _load_custom_fields skips fields that
	already exist, so the ones created before the tab (detalhe da factura, faturação
	automática) are moved into it here, and new Select options (Detalhe da Factura)
	reach existing sites. Idempotent.
	"""
	try:
		path = os.path.join(os.path.dirname(__file__), "sigos_setup", "custom_fields.json")
		with open(path, encoding="utf-8") as f:
			defs = {d["fieldname"]: d for d in json.load(f) if d.get("dt") == "Customer"}
		for fieldname, d in defs.items():
			nome = frappe.db.get_value("Custom Field", {"dt": "Customer", "fieldname": fieldname})
			if not nome:
				continue
			for prop in ("label", "description", "insert_after", "options"):
				if d.get(prop) is not None:
					frappe.db.set_value("Custom Field", nome, prop, d[prop], update_modified=False)
		frappe.clear_cache(doctype="Customer")
	except Exception as e:
		frappe.log_error(f"SIGOS: seccionar cliente failed: {e}", "SIGOS Install")


def _fix_tab_vigilante_do_posto():
	try:
		frappe.reload_doc("security_ops", "doctype", "tab_vigilante_do_posto", force=True)
	except Exception as e:
		frappe.log_error(f"SIGOS: reload Tab Vigilante Do Posto failed: {e}", "SIGOS Install")


def _set_project_naming():
	"""
	Name the contract (Project) after the customer ('Access Bank 01') instead of
	PROJ-####. autoname=field:project_name makes the doc name = project_name (which
	contract_naming auto-fills), and links show it. Also lock the premise that every
	Project IS a client contract: customer is mandatory (Cliente is derived from it
	everywhere — posto, vigilante, billing). Idempotent (make_property_setter upserts).
	"""
	try:
		frappe.make_property_setter({
			"doctype": "Project", "doctype_or_field": "DocType",
			"property": "autoname", "value": "field:project_name", "property_type": "Data",
		})
		frappe.make_property_setter({
			"doctype": "Project", "doctype_or_field": "DocType",
			"property": "show_title_field_in_link", "value": "1", "property_type": "Check",
		})
		# Customer mandatory on every contract.
		frappe.make_property_setter({
			"doctype": "Project", "doctype_or_field": "DocField", "fieldname": "customer",
			"property": "reqd", "value": "1", "property_type": "Check",
		})
		frappe.db.commit()
	except Exception as e:
		frappe.log_error(f"SIGOS: set Project naming failed: {e}", "SIGOS Install")


def _clean_project_fields():
	"""
	Hide the standard ERPNext Project fields SIGOS doesn't use — Project is only a
	client CONTRACT here. We keep project_name, customer, status, is_active, company
	and the SIGOS custom fields (valor, tarifas, subsídios) visible. Section breaks are
	hidden too so no empty section headers are left behind. Orphan setters (fields that
	don't exist on this version) are harmless. Idempotent (make_property_setter upserts).
	"""
	ocultar = [
		# Whole sections to drop — real ERPNext v15 Project Section Break fieldnames.
		# (We KEEP "customer_details", which holds customer/project_name/status/is_active.)
		"users_section",     # Users
		"section_break0",    # Notes
		"section_break_18",  # Start and End Dates
		"project_details",   # Costing and Billing
		"margin",            # Margin
		"monitor_progress",  # Monitor Progress
		# Noise leaf-fields inside the kept "Customer Details" section
		"naming_series", "project_type", "priority", "department",
		"percent_complete_method", "percent_complete", "project_template",
		"copied_from", "sales_order",
		# Belt-and-suspenders: leaves inside the hidden sections above
		"expected_start_date", "expected_end_date",
		"actual_start_date", "actual_end_date", "actual_time",
		"notes", "collect_progress", "frequency", "from_time", "to_time",
		"first_email", "second_email", "daily_time_to_send", "day_to_send",
		"weekly_time_to_send", "message", "users", "holiday_list",
		"cost_center", "estimated_costing", "total_costing_amount",
		"total_purchase_cost", "total_sales_amount", "total_billable_amount",
		"total_billed_amount", "gross_margin", "per_gross_margin",
		"total_consumed_material_cost", "total_expense_claim",
	]
	for f in ocultar:
		try:
			frappe.make_property_setter({
				"doctype": "Project", "doctype_or_field": "DocField", "fieldname": f,
				"property": "hidden", "value": "1", "property_type": "Check",
			})
		except Exception as e:
			frappe.log_error(f"SIGOS: hide Project.{f} failed: {e}", "SIGOS Install")
	frappe.db.commit()


def _clean_payroll_entry_fields():
	"""
	Hide stock Payroll Entry fields SIGOS doesn't use: timesheet-based slips,
	the two tax-exemption toggles (no income-tax withholding module here),
	Branch/Grade (SIGOS filters by Delegação/Cliente/Projecto instead — see
	sigos.payroll_ext.payroll_entry_hooks), and attendance-based validation
	(faltas are computed by the SIGOS engine, not HRMS attendance records).
	Idempotent (make_property_setter upserts).
	"""
	ocultar = [
		"salary_slip_based_on_timesheet",
		"deduct_tax_for_unclaimed_employee_benefits",
		"deduct_tax_for_unsubmitted_tax_exemption_proof",
		"branch",
		"grade",
		"validate_attendance",
	]
	for f in ocultar:
		try:
			frappe.make_property_setter({
				"doctype": "Payroll Entry", "doctype_or_field": "DocField", "fieldname": f,
				"property": "hidden", "value": "1", "property_type": "Check",
			})
		except Exception as e:
			frappe.log_error(f"SIGOS: hide Payroll Entry.{f} failed: {e}", "SIGOS Install")
	frappe.db.commit()


def _add_situacao_options():
	"""
	Add the "Reserva"/"Administrativos" options to Payroll Entry.custom_situacao on
	sites that already had this Custom Field before they were added —
	_load_custom_fields skips fields that already exist, so a new option string in
	custom_fields.json never reaches an existing site on its own. Idempotent
	(no-op once both options are present).
	"""
	try:
		fieldname = {"dt": "Payroll Entry", "fieldname": "custom_situacao"}
		if not frappe.db.exists("Custom Field", fieldname):
			return
		options = (frappe.db.get_value("Custom Field", fieldname, "options") or "").split("\n")
		if "Reserva" in options and "Administrativos" in options:
			return
		frappe.db.set_value(
			"Custom Field", fieldname, "options",
			"\nActivos\nDemitidos\nReserva\nAdministrativos\nTodos",
		)
		frappe.clear_cache(doctype="Payroll Entry")
	except Exception as e:
		frappe.log_error(f"SIGOS: add situacao options failed: {e}", "SIGOS Install")


def _sync_estado_operacional_options():
	"""
	Keep Employee.custom_estado_operacional's options equal to Vigilante.status's.
	It mirrors that status (sync.py), so a status added later (e.g. "Abandono de
	Posto") would otherwise fail Select validation on every Employee save —
	_load_custom_fields never updates a Custom Field that already exists.
	Idempotent (no-op once they match).
	"""
	try:
		fieldname = {"dt": "Employee", "fieldname": "custom_estado_operacional"}
		if not frappe.db.exists("Custom Field", fieldname):
			return
		alvo = frappe.get_meta("Vigilante").get_field("status").options
		if not alvo or frappe.db.get_value("Custom Field", fieldname, "options") == alvo:
			return
		frappe.db.set_value("Custom Field", fieldname, "options", alvo)
		frappe.clear_cache(doctype="Employee")
	except Exception as e:
		frappe.log_error(f"SIGOS: sync estado operacional options failed: {e}", "SIGOS Install")


def _load_custom_fields():
	path = os.path.join(os.path.dirname(__file__), "sigos_setup", "custom_fields.json")
	with open(path, encoding="utf-8") as f:
		fields = json.load(f)

	for field in fields:
		fieldname = field.get("fieldname")
		dt = field.get("dt")
		if not fieldname or not dt:
			continue
		if frappe.db.exists("Custom Field", {"dt": dt, "fieldname": fieldname}):
			continue
		doc = frappe.get_doc(field)
		doc.insert(ignore_permissions=True)

	frappe.db.commit()


def _load_default_data():
	path = os.path.join(os.path.dirname(__file__), "sigos_setup", "default_data.json")
	with open(path, encoding="utf-8") as f:
		records = json.load(f)

	for record in records:
		doctype = record.get("doctype")
		if not doctype:
			continue

		name_field = {
			"Categoria Vigilante":     "nome",
			"Turno":                   "turno_nome",
			"Regime":                  "nome",
			"Operacao De Rotatividade": "abreviatura",
			"Tipo De Justificacao":    "justificacao",
			"Tipo De Infracao":        "nome",
			"Leave Type":              "leave_type_name",
		}.get(doctype)

		if name_field:
			name_val = record.get(name_field)
			if name_val and frappe.db.exists(doctype, name_val):
				continue

		try:
			doc = frappe.get_doc(record)
			doc.insert(ignore_permissions=True)
		except Exception as e:
			frappe.log_error(
				f"SIGOS install: erro ao inserir {doctype} — {e}",
				"SIGOS After Install",
			)

	frappe.db.commit()
