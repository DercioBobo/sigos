app_name = "sigos"
app_title = "SIGOS"
app_publisher = "Dércio Bobo"
app_description = "Sistema Integrado de Gestão Operacional de Segurança"
app_email = "derciobob@gmail.com"
app_license = "MIT"
app_version = "0.0.1"

required_apps = ["frappe", "erpnext", "hrms"]

after_install = "sigos.install.after_install"
after_migrate = "sigos.install.after_migrate"

# ─── Assets ───────────────────────────────────────────────────────────────────
app_include_css = ["/assets/sigos/css/sigos.css"]
app_include_js = [
	"/assets/sigos/js/sigos.js",
	"/assets/sigos/js/sigos_quick_docs.js",
	"/assets/sigos/js/sigos_datepicker.js",
	"/assets/sigos/js/escala_wizard.js",
	"/assets/sigos/js/rotatividade_wizard.js",
	"/assets/sigos/js/ficha_vigilante.js",
	"/assets/sigos/js/historico_vigilante.js",
	"/assets/sigos/js/project_subsidio_matrix.js",
	"/assets/sigos/js/vigilantes_contrato.js",
]

# Form scripts attached to standard (non-SIGOS) doctypes
doctype_js = {
	"Project": "public/js/project.js",
	"Customer": "public/js/customer.js",
	"Sales Invoice": "public/js/sales_invoice.js",
	"Employee": "public/js/employee_hr360.js",
	"Payroll Entry": "public/js/payroll_entry.js",
	"Salary Structure Assignment": "public/js/salary_structure_assignment.js",
}

# Show all Postos of a contract under the Project's Connections tab
# Earnings left out of the INSS / IRPS base (Salary Component checkboxes).
override_doctype_class = {
	"Salary Slip": "sigos.payroll_ext.salary_slip.SIGOSSalarySlip",
}

override_doctype_dashboards = {
	"Project": "sigos.overrides.project_dashboard",
}

# ─── Fixtures ─────────────────────────────────────────────────────────────────
fixtures = [
	{
		"dt": "Role",
		"filters": [["name", "in", [
			"Aprovador RH",
			"Aprovador Operações",
			"Operações SIGOS",
			"Supervisor SIGOS",
			"SIGOS Manager",
			"SMV Integration",
			"Jurista",
		]]],
	},
	{
		"dt": "Categoria Vigilante",
		"filters": [["nome", "in", [
			"Vigilante Normal", "Vigilante Armado", "Supervisor", "ADC", "Secretária",
		]]],
	},
	{
		"dt": "Operacao De Rotatividade",
		"filters": [["abreviatura", "in", ["RVP", "APV", "TPV", "DEM"]]],
	},
	{
		"dt": "Turno",
		"filters": [["turno_nome", "in", [
			"1a Manhã", "2a Manhã", "1a Noite", "2a Noite",
			"1a Folga", "2a Folga", "Normal", "Manhã", "Tarde", "24", "Folga",
		]]],
	},
	{
		"dt": "Regime",
		"filters": [["nome", "in", ["H24", "TDN", "TDU", "TDU-MT", "24h"]]],
	},
	{"dt": "Custom Field", "filters": [["module", "=", "SIGOS Setup"]]},
	{"dt": "Property Setter", "filters": [["module", "=", "SIGOS Setup"]]},
	{"dt": "Workflow", "filters": [["document_type", "in", [
		"Vigilante", "Rotatividade", "Ausencias",
		"Participacao", "Processo Disciplinar",
		"Demissao", "Readimissao", "Troca De Categoria", "Troca De Regime",
		"Outras Deducoes", "Outras Remuneracoes", "Emprestimo", "Justificacao De Faltas", "Reclamacao De Salario",
		"Pedido De Licenca",
	]]]},
	{"dt": "Workflow State", "filters": [["workflow_state_name", "in", [
		"Rascunho", "Pendente De Aprovação", "Aprovado", "Rejeitado", "Cancelado",
	]]]},
]

# ─── Document Events ──────────────────────────────────────────────────────────
# NOTE: A doctype's OWN lifecycle handlers (on_submit, before_save, etc.) live as
# class methods on its controller and are auto-called by Frappe — they must NOT be
# duplicated here (pointing a doc_event at a module-level function that doesn't exist
# raises AttributeError on the event). Only cross-cutting hooks on OTHER apps'
# doctypes belong below.
doc_events = {
	"Vigilante": {
		"on_update": "sigos.sync.vigilante_to_employee",
	},
	"Employee": {
		"validate": [
			"sigos.mecanografico.employee_validate",
			"sigos.administrativos.employee_validate",
		],
		"on_update": "sigos.sync.employee_to_vigilante",
		"before_rename": "sigos.sync.employee_before_rename",
	},
	"Customer": {
		"validate": "sigos.contrato.customer_validate",
	},
	"Project": {
		"before_insert": "sigos.contract_naming.project_before_insert",
		"validate": "sigos.contrato.project_validate",
		# customer/name change → Postos, Vigilantes, Escalas, Employees (live chain only)
		"on_update": "sigos.sync.project_on_update",
	},
	"Sales Invoice": {
		"validate": ["sigos.faturacao.sales_invoice_po", "sigos.faturacao.sales_invoice_validate"],
		"on_update_after_submit": "sigos.faturacao.sales_invoice_po_apos_submeter",
	},
	"Salary Slip": {
		"before_insert": "sigos.payroll_ext.salary_slip_hooks.before_insert",
		"before_validate": "sigos.payroll_ext.salary_slip_hooks.before_validate",
		"validate": "sigos.payroll_ext.salary_slip_hooks.validate",
		"before_submit": "sigos.payroll_ext.salary_slip_hooks.before_submit",
		"on_cancel": "sigos.payroll_ext.salary_slip_hooks.on_cancel",
	},
	"Payroll Entry": {
		"before_validate": "sigos.payroll_ext.payroll_entry_hooks.before_validate",
	},
	# Employee tab "Salário & INSS": keep the read-only salary mirrors in step.
	"Salary Structure Assignment": {
		"on_submit": "sigos.administrativos.ao_mudar_ssa",
		"on_cancel": "sigos.administrativos.ao_mudar_ssa",
	},
	# Live nudge for the Painel Operacional CCO (re-fetch when ground truth changes).
	# These run IN ADDITION to each doctype's own controller handlers.
	"Ausencias": {
		# + pile the new faltas onto an open Presunção de Abandono (sigos.abandono)
		"on_submit": ["sigos.painel.notificar_mudanca", "sigos.abandono.ao_mudar_ausencias"],
		"on_cancel": ["sigos.painel.notificar_mudanca", "sigos.abandono.ao_mudar_ausencias"],
		"on_update_after_submit": "sigos.painel.notificar_mudanca",
	},
	"Justificacao De Faltas": {
		# a justified falta leaves the open Presunção de Abandono's evidence, and
		# férias withheld for it (faltas vermelhas, already processed) come back
		"on_submit": [
			"sigos.abandono.ao_mudar_justificacao",
			"sigos.payroll_ext.salary_slip_hooks.reinstituir_ferias_justificacao",
		],
		"on_cancel": [
			"sigos.abandono.ao_mudar_justificacao",
			"sigos.payroll_ext.salary_slip_hooks.reverter_ferias_justificacao",
		],
	},
	"Ocorrencia": {
		"after_insert": "sigos.painel.notificar_mudanca",
		"on_update": "sigos.painel.notificar_mudanca",
	},
	"Escala Do Vigilante": {
		"on_update": "sigos.painel.notificar_mudanca",
	},
	"Rotatividade": {
		"on_submit": "sigos.painel.notificar_mudanca",
	},
}

# ─── Jinja (print formats) ────────────────────────────────────────────────────
jinja = {
	"methods": [
		"sigos.escala_print.render_escala_print",
	],
}

# ─── Scheduled Tasks ──────────────────────────────────────────────────────────
scheduler_events = {
	"daily": [
		"sigos.tasks.daily",
		"sigos.administrativos.sincronizar_ssa_do_dia",
	],
	# Automatic monthly billing (no-op unless enabled in SIGOS Settings) — long queue,
	# it can create one Sales Invoice per customer.
	"daily_long": [
		"sigos.faturacao.executar_faturacao_automatica",
	],
}
