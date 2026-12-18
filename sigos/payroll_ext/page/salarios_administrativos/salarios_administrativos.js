// SIGOS - Salários Administrativos. Bulk HR worklist for administrativos only
// (Employees with no Vigilante): salário base, Estrutura Salarial, Regime INSS and
// fixed subsídios side by side; select several and apply a salary/structure or a
// Regime INSS in one go. Backend: sigos.administrativos. Same "Operations Daylight"
// tokens as Ajuste de Salários (own sa- prefix so neither page depends on the other).
frappe.provide("sigos");

frappe.pages["salarios-administrativos"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Salários Administrativos"),
		single_column: true,
	});
	wrapper.salarios_adm = new sigos.SalariosAdministrativos(page, wrapper);
};
frappe.pages["salarios-administrativos"].on_page_show = function (wrapper) {
	if (wrapper.salarios_adm) wrapper.salarios_adm.refresh();
};

sigos.SalariosAdministrativos = class SalariosAdministrativos {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = wrapper;
		this.state = { search: "", departamento: null, empresa: null, regime_inss: "", so_sem_salario: 0 };
		this.rows = [];
		this.stats = {};
		this.selected = new Set();
		this._inject_css();
		this._build_shell();
		this._wire();
		this.refresh();
	}

	refresh() {
		this.selected.clear();
		this._load();
	}

	_build_shell() {
		this.page.main.addClass("sigos-sa");
		this.$body = $(`
			<div class="sa-root">
				<div class="sa-mast">
					<div>
						<div class="sa-up">${__("Recursos Humanos")}</div>
						<h1 class="sa-h1">${__("Salários Administrativos")}</h1>
					</div>
					<div class="sa-mast-r">
						<span class="sa-count" data-count></span>
						<button type="button" class="sa-btn sa-btn-light" data-nova-falta>${__("Registar Falta")}</button>
					</div>
				</div>
				<div class="sa-kpis" data-kpis></div>
				<div class="sa-toolbar">
					<input type="text" class="sa-search" data-search placeholder="${__("Pesquisar por nome ou ID…")}" />
					<select class="sa-select" data-filter="regime_inss">
						<option value="">${__("Todos os Regimes INSS")}</option>
						<option value="Normal">${__("INSS Normal")}</option>
						<option value="Isento">${__("Isento de INSS")}</option>
						<option value="Pensionista">${__("Pensionista")}</option>
					</select>
					<div data-ctrl="departamento"></div>
					<div data-ctrl="empresa"></div>
				</div>
				<div class="sa-table-wrap" data-table></div>
				<div class="sa-actionbar" data-actionbar>
					<span data-actionbar-txt></span>
					<div class="sa-actionbar-btns">
						<button type="button" class="sa-btn sa-btn-ghost" data-act-inss>${__("Regime INSS…")}</button>
						<button type="button" class="sa-btn" data-act-salario>${__("Salário / Estrutura…")}</button>
					</div>
				</div>
			</div>
		`).appendTo(this.page.main);
		this.$kpis = this.$body.find("[data-kpis]");
		this.$table = this.$body.find("[data-table]");
		this.$actionbar = this.$body.find("[data-actionbar]");

		this._ctrls = {};
		[["departamento", "Department", __("Departamento…")], ["empresa", "Company", __("Empresa…")]].forEach(([key, dt, ph]) => {
			this._ctrls[key] = frappe.ui.form.make_control({
				df: {
					fieldtype: "Link", fieldname: key, options: dt, placeholder: ph,
					onchange: () => { this.state[key] = this._ctrls[key].get_value() || null; this._load(); },
				},
				parent: this.$body.find(`[data-ctrl="${key}"]`),
				render_input: true,
			});
		});
	}

	_wire() {
		let t;
		this.$body.find("[data-search]").on("input", (e) => {
			clearTimeout(t);
			t = setTimeout(() => { this.state.search = e.target.value.trim(); this._load(); }, 300);
		});
		this.$body.find('[data-filter="regime_inss"]').on("change", (e) => {
			this.state.regime_inss = e.target.value;
			this._load();
		});
		this.$body.find("[data-act-salario]").on("click", () => this._dialog_salario());
		this.$body.find("[data-act-inss]").on("click", () => this._dialog_inss());
		this.$body.find("[data-nova-falta]").on("click", () => frappe.new_doc("Ausencia Administrativa"));
	}

	_load() {
		this.$table.html(`<div class="sa-msg">${__("A carregar…")}</div>`);
		frappe.xcall("sigos.administrativos.get_salarios_administrativos", { filters: this.state }).then((r) => {
			this.rows = (r && r.rows) || [];
			this.stats = (r && r.stats) || {};
			const nomes = new Set(this.rows.map((x) => x.name));
			[...this.selected].forEach((n) => { if (!nomes.has(n)) this.selected.delete(n); });
			this._render_kpis();
			this._render_table();
			this._render_actionbar();
		});
	}

	_render_kpis() {
		const s = this.stats;
		const tile = (label, value, tone, toggle) => `
			<div class="sa-kpi tone-${tone} ${toggle && this.state.so_sem_salario ? "is-active" : ""}" ${toggle ? "data-toggle" : ""}>
				<div class="sa-kpi-lbl">${label}</div><div class="sa-kpi-val">${value}</div>
			</div>`;
		this.$kpis.html([
			tile(__("Administrativos"), s.total ?? 0, "neu"),
			tile(__("Sem Salário Definido"), s.sem_salario ?? 0, "bad", true),
			tile(__("Isentos de INSS"), s.isentos ?? 0, "amber"),
			tile(__("Pensionistas"), s.pensionistas ?? 0, "info"),
			tile(__("Massa Salarial (base + subsídios)"), format_currency(s.massa_salarial || 0), "sal"),
		].join(""));
		this.$body.find("[data-count]").text(__("{0} funcionário(s)", [s.total ?? 0]));
		this.$kpis.find("[data-toggle]").on("click", () => {
			this.state.so_sem_salario = this.state.so_sem_salario ? 0 : 1;
			this._load();
		});
	}

	_render_table() {
		if (!this.rows.length) {
			this.$table.html(`<div class="sa-msg">${__("Nenhum administrativo encontrado.")}</div>`);
			return;
		}
		const esc = frappe.utils.escape_html;
		this.$table.html(`
			<table class="sa-table">
				<thead><tr>
					<th class="sa-chk"><input type="checkbox" data-select-all /></th>
					<th>${__("Nome")}</th>
					<th>${__("Cargo")}</th>
					<th>${__("Departamento")}</th>
					<th>${__("Regime INSS")}</th>
					<th>${__("Estrutura Salarial")}</th>
					<th>${__("Desde")}</th>
					<th class="sa-num">${__("Subsídios Fixos")}</th>
					<th class="sa-num">${__("Salário Base")}</th>
					<th></th>
				</tr></thead>
				<tbody>${this.rows.map((r) => `
					<tr>
						<td class="sa-chk"><input type="checkbox" data-row-chk="${esc(r.name)}" ${this.selected.has(r.name) ? "checked" : ""} /></td>
						<td><a href="/app/employee/${encodeURIComponent(r.name)}" target="_blank">${esc(r.employee_name || r.name)}</a>
							<span class="sa-mono">${esc(r.name)}</span></td>
						<td>${esc(r.designation || "—")}</td>
						<td>${esc(r.department || "—")}</td>
						<td><span class="sa-pill sa-inss-${esc((r.custom_regime_inss || "Normal").toLowerCase())}">${esc(r.custom_regime_inss || "Normal")}</span></td>
						<td>${esc(r.custom_estrutura_salarial_actual || "—")}</td>
						<td>${r.custom_salario_desde ? frappe.datetime.str_to_user(r.custom_salario_desde) : "—"}</td>
						<td class="sa-num">${r.subsidios_n ? `${format_currency(r.subsidios_total)} <span class="sa-mono">(${r.subsidios_n})</span>` : "—"}</td>
						<td class="sa-num ${r.custom_salario_base_actual ? "" : "sa-tone-bad"}">${r.custom_salario_base_actual ? format_currency(r.custom_salario_base_actual) : __("sem salário")}</td>
						<td><button type="button" class="sa-link-btn" data-edit="${esc(r.name)}">${__("Alterar")}</button></td>
					</tr>`).join("")}
				</tbody>
			</table>`);

		this.$table.find("[data-select-all]").on("change", (e) => {
			this.rows.forEach((r) => (e.target.checked ? this.selected.add(r.name) : this.selected.delete(r.name)));
			this.$table.find("[data-row-chk]").prop("checked", e.target.checked);
			this._render_actionbar();
		});
		this.$table.find("[data-row-chk]").on("change", (ev) => {
			const n = $(ev.currentTarget).attr("data-row-chk");
			if (ev.currentTarget.checked) this.selected.add(n); else this.selected.delete(n);
			this._render_actionbar();
		});
		this.$table.find("[data-edit]").on("click", (ev) => {
			const r = this.rows.find((x) => x.name === $(ev.currentTarget).attr("data-edit"));
			if (!r) return;
			sigos.quick_docs.definir_salario_administrativo(r.name, r.custom_salario_base_actual || 0,
				() => this._load(), r.custom_estrutura_salarial_actual);
		});
	}

	_render_actionbar() {
		const n = this.selected.size;
		this.$actionbar.toggleClass("is-open", n > 0);
		this.$actionbar.find("[data-actionbar-txt]").text(__("{0} seleccionado(s)", [n]));
	}

	_dialog_salario() {
		const nomes = [...this.selected];
		if (!nomes.length) return;
		const d = new frappe.ui.Dialog({
			title: __("Salário / Estrutura — {0} funcionário(s)", [nomes.length]),
			fields: [
				{ fieldtype: "HTML", options: `<p class="text-muted">${__(
					"Deixe o salário vazio para manter o salário de cada um e mudar só a estrutura. Deixe a estrutura vazia para manter a de cada um.")}</p>` },
				{ fieldname: "valor", fieldtype: "Currency", label: __("Novo Salário Base (igual para todos)") },
				{ fieldname: "estrutura", fieldtype: "Link", options: "Salary Structure", label: __("Estrutura Salarial"),
					get_query: () => ({ filters: { docstatus: 1, is_active: "Yes" } }) },
				{ fieldname: "data_efectiva", fieldtype: "Date", label: __("Efectivo a partir de"),
					description: __("Vazio = hoje, ou a data de admissão de quem ainda não tem salário.") },
			],
			primary_action_label: __("Aplicar"),
			primary_action: (v) => {
				if (!v.valor && !v.estrutura) {
					frappe.msgprint(__("Indique o novo salário e/ou a estrutura salarial."));
					return;
				}
				d.hide();
				this._run_salario(nomes, v, 0);
			},
		});
		d.show();
	}

	_run_salario(nomes, v, confirmar_reducao) {
		frappe.xcall("sigos.administrativos.definir_salario_bulk", {
			employees: nomes, valor: v.valor || null, estrutura: v.estrutura || null,
			data_efectiva: v.data_efectiva || null, confirmar_reducao,
		}).then((r) => {
			if (r && r.requires_confirm) {
				frappe.confirm(
					__("<b>{0}</b> dos funcionários seleccionados vão sofrer uma <b>redução</b> de salário base para <b>{1}</b>. Confirmar?",
						[r.reducoes.length, format_currency(r.novo)]),
					() => this._run_salario(nomes, v, 1),
				);
				return;
			}
			frappe.show_alert({ message: __("Aplicado a {0} funcionário(s) ({1} sem alteração).", [r.n, r.sem_alteracao]), indicator: "green" }, 6);
			this.refresh();
		});
	}

	_dialog_inss() {
		const nomes = [...this.selected];
		if (!nomes.length) return;
		frappe.prompt(
			[{ fieldname: "regime", fieldtype: "Select", label: __("Regime INSS"), options: "Normal\nIsento\nPensionista", reqd: 1, default: "Normal" }],
			(v) => frappe.xcall("sigos.administrativos.definir_regime_inss_bulk", { employees: nomes, regime: v.regime })
				.then((r) => {
					frappe.show_alert({ message: __("Regime INSS actualizado em {0} funcionário(s).", [r.n]), indicator: "green" }, 6);
					this.refresh();
				}),
			__("Regime INSS — {0} funcionário(s)", [nomes.length]),
			__("Aplicar"),
		);
	}

	_inject_css() {
		if (document.getElementById("sa-css")) return;
		const css = `
/* SIGOS Salarios Administrativos - Operations Daylight. ASCII-only. */
.sigos-sa { background:#F4F6FA; }
.layout-main-section-wrapper:has(.sigos-sa), .page-body:has(.sigos-sa) { background:#F4F6FA; }
.sa-root {
  --ink:#0E1726; --ink2:#5B6B82; --ink3:#93A1B5; --line:#E6EAF2; --line2:#D5DCE8; --paper2:#FFFFFF; --paper3:#EEF1F6;
  --accent:#4F46E5; --accentInk:#4338CA; --wash:rgba(79,70,229,.07); --bad:#E5484D; --amber:#F59E0B; --info:#2F6FED;
  --shadow:0 1px 2px rgba(16,23,38,.04), 0 14px 34px -20px rgba(16,23,38,.22);
  max-width:1360px; margin:0 auto; padding:8px 14px 100px; color:var(--ink); font-size:13px; font-feature-settings:"tnum" 1;
}
.sa-root * { box-sizing:border-box; }
.sa-mast { display:flex; justify-content:space-between; align-items:center; padding:18px 4px 16px; gap:16px; flex-wrap:wrap; }
.sa-mast-r { display:flex; align-items:center; gap:12px; }
.sa-up { text-transform:uppercase; letter-spacing:.12em; font-size:10px; color:var(--ink3); font-weight:600; }
.sa-h1 { font-weight:600; font-size:24px; letter-spacing:-.02em; margin:0; }
.sa-count { font-size:12px; color:var(--ink3); font-weight:600; }
.sa-kpis { display:grid; grid-template-columns:repeat(5,1fr); gap:12px; margin-bottom:16px; }
.sa-kpi { background:var(--paper2); border:1px solid var(--line); border-radius:12px; padding:12px 14px; box-shadow:var(--shadow); min-width:0; }
.sa-kpi[data-toggle] { cursor:pointer; }
.sa-kpi.is-active { border-color:var(--accent); background:var(--wash); }
.sa-kpi-lbl { font-size:9.5px; text-transform:uppercase; letter-spacing:.08em; color:var(--ink3); font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.sa-kpi-val { font-weight:600; font-size:22px; line-height:1.2; }
.sa-kpi.tone-bad .sa-kpi-val { color:var(--bad); }
.sa-kpi.tone-amber .sa-kpi-val { color:var(--amber); }
.sa-kpi.tone-info .sa-kpi-val { color:var(--info); }
.sa-kpi.tone-sal .sa-kpi-val { color:var(--accentInk); font-size:18px; }
.sa-toolbar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; background:var(--paper2); border:1px solid var(--line); border-radius:14px; padding:10px 12px; margin-bottom:16px; box-shadow:var(--shadow); }
.sa-search { flex:1 1 240px; height:34px; border:1px solid var(--line2); border-radius:10px; background:var(--paper3); padding:0 12px; outline:0; }
.sa-select { height:34px; border:1px solid var(--line2); border-radius:9px; background:var(--paper2); padding:0 8px; font-size:12px; }
.sa-toolbar .frappe-control { margin:0 !important; min-width:170px; }
.sa-toolbar .control-label, .sa-toolbar .help-box { display:none !important; }
.sa-toolbar .control-input input { height:34px !important; border-radius:9px !important; }
.sa-table-wrap { background:var(--paper2); border:1px solid var(--line); border-radius:14px; box-shadow:var(--shadow); overflow-x:auto; }
.sa-msg { padding:40px 12px; text-align:center; color:var(--ink3); font-style:italic; }
.sa-table { width:100%; border-collapse:collapse; min-width:1000px; }
.sa-table th { text-align:left; font-size:9.5px; text-transform:uppercase; letter-spacing:.06em; color:var(--ink3); font-weight:700; padding:10px; border-bottom:1px solid var(--line); white-space:nowrap; }
.sa-table td { padding:9px 10px; border-bottom:1px solid var(--line); white-space:nowrap; }
.sa-table tr:hover td { background:var(--paper3); }
.sa-table a { color:var(--accent); font-weight:600; }
.sa-chk { width:30px; }
.sa-num { text-align:right; font-feature-settings:"tnum" 1; }
.sa-table th.sa-num { text-align:right; }
.sa-mono { font-family:ui-monospace,Menlo,Consolas,monospace; font-size:11px; color:var(--ink3); margin-left:4px; }
.sa-tone-bad { color:var(--bad); font-style:italic; }
.sa-pill { font-size:10px; font-weight:700; text-transform:uppercase; letter-spacing:.04em; border-radius:6px; padding:2px 7px; background:var(--paper3); color:var(--ink2); }
.sa-inss-isento { background:rgba(245,158,11,.14); color:#B45309; }
.sa-inss-pensionista { background:rgba(47,111,237,.12); color:var(--info); }
.sa-link-btn { border:1px solid var(--line2); background:var(--paper2); color:var(--accent); border-radius:8px; padding:4px 10px; font-size:11.5px; font-weight:600; cursor:pointer; }
.sa-link-btn:hover { border-color:var(--accent); }
.sa-actionbar { position:sticky; bottom:12px; margin-top:16px; display:none; align-items:center; justify-content:space-between; gap:16px;
  background:var(--ink); color:#fff; border-radius:12px; padding:12px 18px; box-shadow:0 14px 34px -12px rgba(16,23,38,.5); font-weight:600; }
.sa-actionbar.is-open { display:flex; }
.sa-actionbar-btns { display:flex; gap:8px; }
.sa-btn { font-size:12px; font-weight:600; border:1px solid var(--accent); background:var(--accent); color:#fff; padding:9px 16px; border-radius:9px; cursor:pointer; }
.sa-btn:hover { background:var(--accentInk); }
.sa-btn-ghost { background:transparent; border-color:rgba(255,255,255,.35); }
.sa-btn-light { background:var(--paper2); color:var(--accent); border-color:var(--line2); }
.sa-btn-light:hover { background:var(--wash); }
@media (max-width: 1100px) { .sa-kpis { grid-template-columns:repeat(2,1fr); } }
`;
		const s = document.createElement("style");
		s.id = "sa-css";
		s.textContent = css;
		document.head.appendChild(s);
	}
};
