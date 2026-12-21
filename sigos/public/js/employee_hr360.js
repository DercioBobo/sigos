// EMPLOYEE — "Painel RH 360". Default-on for every customer (SIGOS Settings.
// painel_rh_360_activo, default 1 — still a real toggle, e.g. for a customer who
// prefers to only use the Diretório de Colaboradores). Single-pane HR view:
// faltas, saldo de férias, salário/SSA e folhas recentes, e deduções/empréstimos/
// proventos/reclamações — com atalhos para criar esses documentos e para "Definir
// Salário", tudo sem sair do Employee. Reuses the existing sigos.api endpoints
// (get_employee_hr360, resolver_salario_base, definir_salario_base) and the
// sigos.quick_docs dialogs (sigos_quick_docs.js) — no duplicate calculation or
// dialog logic here.

let _rh360_activo = null;   // null = not fetched yet this session, else bool
let _rh360_data = {};       // employee name -> last fetched payload
let _rh360_tab = {};        // employee name -> active tab key

frappe.ui.form.on("Employee", {
	setup(frm) {
		// Tab "Salário & INSS": fixed subsídios are earnings only.
		frm.set_query("salary_component", "custom_subsidios_fixos", () => ({ filters: { type: "Earning" } }));
	},
	refresh(frm) {
		_mecanografico_automatico_emp(frm);
		_rh360_setup(frm);
		if (!frm.is_new() && frm.doc.custom_vigilante) {
			frm.add_custom_button(__("Ver Histórico"), () => sigos.historico.abrir(frm.doc.custom_vigilante));
		}
		_previsao_setup(frm);
		if (frm.fields_dict.custom_salario_base_actual && frm.doc.custom_vigilante) {
			frm.set_df_property("custom_salario_base_actual", "description",
				__("Vigilante: o salário é gerido no Vigilante (contrato/regime). O botão abre o mesmo diálogo."));
		}
	},
	// Tab "Salário & INSS" (permlevel 2 — HR only)
	custom_btn_alterar_salario(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("Grave o funcionário antes de alterar o salário."));
			return;
		}
		const recarregar = () => frm.reload_doc();
		if (frm.doc.custom_vigilante) {
			sigos.quick_docs.definir_salario(frm.doc.custom_vigilante, recarregar);
			return;
		}
		sigos.quick_docs.definir_salario_administrativo(
			frm.doc.name, frm.doc.custom_salario_base_actual || 0, recarregar,
			frm.doc.custom_estrutura_salarial_actual);
	},
});

// ─── Número mecanográfico automático (SIGOS Settings.mecanografico_automatico) ─
// Given by the server when the Employee is created. One created before without a
// number stays editable.
let _emp_mec_auto = null;
function _mecanografico_automatico_emp(frm) {
	if (!frm.fields_dict.custom_mecanografico) return;
	if (_emp_mec_auto === null) {
		frappe.xcall("sigos.mecanografico.automatico").then((v) => {
			_emp_mec_auto = !!v;
			if (_emp_mec_auto) _mecanografico_automatico_emp(frm);
		});
		return;
	}
	if (!_emp_mec_auto) return;
	const novo = frm.is_new();
	if (novo) frm.doc.custom_mecanografico = null;  // e.g. a duplicated form
	frm.set_df_property("custom_mecanografico", "read_only", novo || frm.doc.custom_mecanografico ? 1 : 0);
	frm.set_df_property("custom_mecanografico", "description", novo ? __("Gerado automaticamente ao gravar.") : "");
}

// ─── Tab "Salário & INSS" → Rendimentos e Descontos (HR only, permlevel 2) ─────
// Preview of the current payroll period built by the real payroll code
// (sigos.payroll_ext.previsao_salario). Loaded lazily the first time the block
// scrolls into view (i.e. the tab is opened), never on every save.
function _previsao_setup(frm) {
	const f = frm.fields_dict.custom_previsao_salario;
	if (!f || frm.is_new()) return;
	if (!(frm.perm && frm.perm[2] && frm.perm[2].read)) return;
	const w = f.$wrapper;
	w.html(`<div class="sigos-prev"><div class="prev-msg">${__("A calcular quando abrir este separador…")}</div></div>`);
	_previsao_inject_css();
	if (frm._previsao_obs) frm._previsao_obs.disconnect();
	const carregar = () => _previsao_load(frm, w);
	if (!("IntersectionObserver" in window)) return carregar();
	frm._previsao_obs = new IntersectionObserver((entries) => {
		if (entries.some((e) => e.isIntersecting)) {
			frm._previsao_obs.disconnect();
			carregar();
		}
	});
	frm._previsao_obs.observe(w.get(0));
}

function _previsao_load(frm, w) {
	w.html(`<div class="sigos-prev"><div class="prev-msg">${__("A calcular…")}</div></div>`);
	frappe.xcall("sigos.payroll_ext.previsao_salario.get_previsao_salario", { employee: frm.doc.name })
		.then((r) => {
			w.html(_previsao_html(r || {}));
			w.find("[data-prev-simular]").on("click", () => {
				frappe.route_options = { funcionario: frm.doc.name };
				frappe.set_route("simulacao-de-salarios");
			});
			w.find("[data-prev-refresh]").on("click", () => _previsao_load(frm, w));
		})
		.catch(() => w.html(`<div class="sigos-prev"><div class="prev-msg">${__("Não foi possível carregar.")}</div></div>`));
}

function _previsao_html(r) {
	const esc = frappe.utils.escape_html;
	const fmt = (v) => format_currency(v || 0);
	const dt = (d) => (d ? frappe.datetime.str_to_user(d) : "");
	const periodo = r.periodo ? `${dt(r.periodo.inicio)} – ${dt(r.periodo.fim)}` : "";

	const tabela = (titulo, linhas, total, comOrigem) => `
		<div class="prev-col">
			<div class="prev-col-title">${titulo}</div>
			${linhas && linhas.length ? `<table class="prev-table">
				<tbody>${linhas.map((l) => `<tr class="${l.informativo ? "is-info" : ""}">
					<td>${esc(l.componente)}${comOrigem && l.origem ? `<div class="prev-origem">${esc(l.origem)}${l.variavel ? ` · ${__("até à data")}` : ""}</div>` : ""}${l.informativo ? `<div class="prev-origem">${__("informativo — não soma")}</div>` : ""}</td>
					<td class="prev-num">${fmt(l.valor)}</td></tr>`).join("")}</tbody>
				<tfoot><tr><td>${__("Total")}</td><td class="prev-num">${fmt(total)}</td></tr></tfoot>
			</table>` : `<div class="prev-msg">${__("Nenhum.")}</div>`}
		</div>`;

	const bloco = (titulo, sub, d, comOrigem, extra) => `
		<div class="prev-block">
			<div class="prev-head">
				<div><div class="prev-title">${titulo}</div><div class="prev-sub">${sub}</div></div>
				${extra || ""}
			</div>
			<div class="prev-cols">
				${tabela(__("Rendimentos"), d.rendimentos, d.bruto, comOrigem)}
				${tabela(__("Descontos"), d.descontos, d.total_descontos, comOrigem)}
			</div>
			<div class="prev-net"><span>${__("Líquido a receber")}</span><b>${fmt(d.liquido)}</b></div>
		</div>`;

	const btn = `<div><button type="button" class="btn btn-xs btn-default" data-prev-simular>${__("Simular / Imprimir")}</button>
		<button type="button" class="btn btn-xs btn-default" data-prev-refresh>${__("Actualizar")}</button></div>`;
	let html = "";

	if (r.processada) {
		const p = r.processada;
		html += bloco(__("Folha deste período (já processada)"),
			`<a href="/app/salary-slip/${encodeURIComponent(p.name)}">${esc(p.name)}</a> · ${dt(p.start_date)} – ${dt(p.end_date)}`,
			{ rendimentos: p.rendimentos, descontos: p.descontos, bruto: p.gross_pay, total_descontos: p.total_deduction, liquido: p.net_pay },
			false, btn);
	} else if (r.previsao) {
		const p = r.previsao, i = p.info || {};
		const chips = [
			[__("Dias trabalhados"), `${i.dias_trabalhados ?? "—"} / ${i.dias_de_trabalho ?? "—"}`],
			[__("Faltas"), `${i.faltas} (${i.faltas_justificadas} ${__("justif.")})`],
			i.dobras ? [__("Dobras"), i.dobras] : null,
			i.meias_dobras ? [__("Meias dobras"), i.meias_dobras] : null,
			i.horas_extras ? [__("Horas extras"), i.horas_extras] : null,
		].filter(Boolean);
		html += bloco(__("Previsão — período actual"),
			`${periodo} · ${esc(p.estrutura)} · ${__("calculado como a folha real, com os dados até hoje")}`,
			p, true, btn);
		html += `<div class="prev-chips">${chips.map(([k, v]) => `<span class="prev-chip">${k}: <b>${v}</b></span>`).join("")}</div>`;
	} else {
		html += `<div class="prev-block"><div class="prev-head"><div><div class="prev-title">${__("Previsão — período actual")}</div>
			<div class="prev-sub">${periodo}</div></div>${btn}</div>
			<div class="prev-aviso">${r.aviso || __("Sem dados.")}</div></div>`;
	}
	if (r.ultima) {
		const u = r.ultima;
		html += `<details class="prev-ultima"><summary>${__("Última folha submetida")}: ${esc(u.name)} (${dt(u.start_date)} – ${dt(u.end_date)}) — ${__("líquido")} <b>${fmt(u.net_pay)}</b></summary>
			${bloco(__("Última folha submetida"), `<a href="/app/salary-slip/${encodeURIComponent(u.name)}">${esc(u.name)}</a>`,
				{ rendimentos: u.rendimentos, descontos: u.descontos, bruto: u.gross_pay, total_descontos: u.total_deduction, liquido: u.net_pay }, false)}
		</details>`;
	}
	return `<div class="sigos-prev">${html}</div>`;
}

function _previsao_inject_css() {
	if (document.getElementById("sigos-prev-css")) return;
	const css = `
.sigos-prev { font-size: 13px; }
.sigos-prev .prev-msg { color: var(--text-muted); font-style: italic; padding: 8px 0; }
.sigos-prev .prev-block { border: 1px solid var(--border-color); border-radius: 10px; padding: 14px 16px; margin-bottom: 12px; background: var(--card-bg); }
.sigos-prev .prev-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 10px; }
.sigos-prev .prev-title { font-weight: 700; font-size: 14px; }
.sigos-prev .prev-sub { color: var(--text-muted); font-size: 12px; margin-top: 2px; }
.sigos-prev .prev-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }
.sigos-prev .prev-col-title { font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; color: var(--text-muted); margin-bottom: 4px; }
.sigos-prev .prev-table { width: 100%; border-collapse: collapse; }
.sigos-prev .prev-table td { padding: 6px 4px; border-bottom: 1px solid var(--border-color); vertical-align: top; }
.sigos-prev .prev-table tfoot td { font-weight: 700; border-bottom: 0; border-top: 2px solid var(--border-color); }
.sigos-prev .prev-table tr.is-info td { color: var(--text-muted); }
.sigos-prev .prev-num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
.sigos-prev .prev-origem { font-size: 11px; color: var(--text-muted); }
.sigos-prev .prev-net { display: flex; justify-content: space-between; align-items: center; margin-top: 12px; padding: 10px 12px; border-radius: 8px; background: var(--bg-green, #e4f5e9); font-size: 14px; }
.sigos-prev .prev-net b { font-size: 16px; font-variant-numeric: tabular-nums; }
.sigos-prev .prev-chips { display: flex; flex-wrap: wrap; gap: 6px; margin: -4px 0 12px; }
.sigos-prev .prev-chip { background: var(--bg-gray, #f3f3f3); border-radius: 999px; padding: 3px 10px; font-size: 12px; }
.sigos-prev .prev-aviso { padding: 10px 12px; border-radius: 8px; background: var(--bg-yellow, #fff6dd); margin-bottom: 12px; }
.sigos-prev .prev-ultima summary { cursor: pointer; color: var(--text-muted); padding: 6px 0; }
.sigos-prev .prev-ultima .prev-block { margin-top: 8px; }
@media (max-width: 768px) { .sigos-prev .prev-cols { grid-template-columns: 1fr; } }
`;
	const s = document.createElement("style");
	s.id = "sigos-prev-css";
	s.textContent = css;
	document.head.appendChild(s);
}

// ─── Gate: default-on, still togglable per SIGOS Settings (fetched once per session) ──
function _rh360_setup(frm) {
	if (frm.is_new()) return;
	if (_rh360_activo === null) {
		frappe.db.get_single_value("SIGOS Settings", "painel_rh_360_activo").then((v) => {
			_rh360_activo = !!v;
			_rh360_toggle(frm);
		});
	} else {
		_rh360_toggle(frm);
	}
}

function _rh360_toggle(frm) {
	frm.set_df_property("custom_rh360_tab", "hidden", _rh360_activo ? 0 : 1);
	frm.set_df_property("custom_rh360_panel", "hidden", _rh360_activo ? 0 : 1);
	if (_rh360_activo) _rh360_render(frm);
}

// ─── Fetch + build ──────────────────────────────────────────────────────────────
function _rh360_render(frm) {
	_rh360_inject_css();
	const w = frm.fields_dict.custom_rh360_panel?.$wrapper;
	if (!w) return;
	w.html(`<div id="sigos-emp360" class="emp360-loading">${__("A carregar…")}</div>`);
	frappe.xcall("sigos.api.get_employee_hr360", { employee: frm.doc.name }).then((data) => {
		_rh360_data[frm.doc.name] = data;
		if (!_rh360_tab[frm.doc.name]) _rh360_tab[frm.doc.name] = "faltas";
		_rh360_build(frm, w, data);
	});
}

function _rh360_build(frm, w, data) {
	const tabs = [
		["faltas", __("Faltas")],
		["ferias", __("Férias")],
		["salario", __("Salário")],
		["deducoes", __("Deduções & Proventos")],
		["acoes", __("Ações Rápidas")],
	];
	const activeTab = _rh360_tab[frm.doc.name] || "faltas";

	w.html(`
		<div id="sigos-emp360" data-doc="${frm.doc.name}">
			<div class="emp360-head">
				<div class="emp360-title">${__("Painel RH 360")}</div>
				${!data.vigilante ? `<span class="emp360-note">${__("Administrativo — faltas registadas em Ausências Administrativas.")}</span>` : ""}
			</div>
			<div class="emp360-tiles">
				${_rh360_tile("t-aus", data.faltas.mes_atual, __("Faltas Este Mês"))}
				${_rh360_tile("t-fer", _rh360_ferias_resumo(data.ferias), __("Saldo de Férias"))}
				${_rh360_tile("t-sal", format_currency(data.salario.base_resolvida), __("Salário Base"))}
				${_rh360_tile("t-ded", _rh360_deducoes_resumo(data), __("Deduções/Empréstimos Activos"))}
			</div>
			<div class="emp360-tabs" data-tabs>
				${tabs.map(([k, l]) => `<button type="button" class="emp360-tab ${k === activeTab ? "is-active" : ""}" data-tab="${k}">${l}</button>`).join("")}
			</div>
			<div class="emp360-body" data-body></div>
		</div>`);

	w.find("[data-tab]").on("click", function () {
		const k = $(this).attr("data-tab");
		_rh360_tab[frm.doc.name] = k;
		w.find("[data-tab]").removeClass("is-active");
		$(this).addClass("is-active");
		_rh360_render_body(frm, w, data, k);
	});

	_rh360_render_body(frm, w, data, activeTab);
}

function _rh360_tile(cls, value, label) {
	return `<div class="emp360-tile ${cls}"><div class="n">${value}</div><div class="lbl">${label}</div></div>`;
}

function _rh360_ferias_resumo(ferias) {
	if (!ferias || !ferias.length) return "—";
	if (ferias.length === 1) return flt(ferias[0].saldo, 1);
	return `${ferias.length} ${__("tipos")}`;
}

function _rh360_deducoes_resumo(data) {
	const linhas = (data.deducoes || []).concat(data.emprestimos || []);
	if (!linhas.length) return "0";
	const valor = linhas.reduce((s, d) => s + flt(d.valor_mensal), 0);
	return `${linhas.length} · ${format_currency(valor)}/${__("mês")}`;
}

function _rh360_render_body(frm, w, data, tab) {
	const $b = w.find("[data-body]");
	if (tab === "faltas") return $b.html(_rh360_tab_faltas(data));
	if (tab === "ferias") return $b.html(_rh360_tab_ferias(data));
	if (tab === "salario") return $b.html(_rh360_tab_salario(data));
	if (tab === "deducoes") return $b.html(_rh360_tab_deducoes(data));
	if (tab === "acoes") return _rh360_tab_acoes(frm, w, data, $b);
}

// ─── Tab content builders (read-only display) ──────────────────────────────────
function _rh360_tab_faltas(data) {
	const rows = data.faltas.recentes || [];
	if (!rows.length) return `<p class="emp360-empty">${__("Sem faltas registadas nos últimos 3 meses.")}</p>`;
	return `<table class="emp360-table">
		<thead><tr>
			<th>${__("Data")}</th><th>${__("Turno")}</th><th>${__("Tipo")}</th>
			<th>${__("Peso")}</th><th>${__("Justificação")}</th>
		</tr></thead>
		<tbody>${rows.map((r) => `
			<tr>
				<td>${frappe.datetime.str_to_user(r.data)}</td>
				<td>${frappe.utils.escape_html(r.turno || "—")}</td>
				<td>${frappe.utils.escape_html(r.subtipo_falta || r.tipo_de_ausencia || "—")}</td>
				<td>${r.n_de_faltas}</td>
				<td>${frappe.utils.escape_html(r.tipo_justificacao || "—")}</td>
			</tr>`).join("")}
		</tbody>
	</table>`;
}

function _rh360_tab_ferias(data) {
	const rows = data.ferias || [];
	if (!rows.length) return `<p class="emp360-empty">${__("Sem alocação de férias activa.")}</p>`;
	return `<table class="emp360-table">
		<thead><tr><th>${__("Tipo de Licença")}</th><th>${__("Saldo (dias)")}</th></tr></thead>
		<tbody>${rows.map((r) => `<tr><td>${frappe.utils.escape_html(r.leave_type)}</td><td>${flt(r.saldo, 1)}</td></tr>`).join("")}</tbody>
	</table>`;
}

function _rh360_tab_salario(data) {
	const ssa = data.salario.ssa_atual;
	const slips = data.salario.slips_recentes || [];
	let html = `<div class="emp360-block">
		<div class="emp360-block-title">${__("Estrutura Salarial Actual")}</div>
		${ssa
			? `<p>${_rh360_link("Salary Structure Assignment", ssa.name, ssa.salary_structure)} — <b>${format_currency(ssa.base)}</b> <span class="emp360-muted">(${__("desde")} ${frappe.datetime.str_to_user(ssa.from_date)})</span></p>`
			: `<p class="emp360-empty">${__("Sem Salary Structure Assignment submetida.")}</p>`}
	</div>`;
	html += `<div class="emp360-block">
		<div class="emp360-block-title">${__("Folhas de Salário Recentes")}</div>
		${slips.length
			? `<table class="emp360-table">
				<thead><tr><th>${__("Período")}</th><th>${__("Bruto")}</th><th>${__("Deduções")}</th><th>${__("Líquido")}</th></tr></thead>
				<tbody>${slips.map((s) => `<tr>
					<td>${_rh360_link("Salary Slip", s.name, `${frappe.datetime.str_to_user(s.start_date)} – ${frappe.datetime.str_to_user(s.end_date)}`)}</td>
					<td>${format_currency(s.gross_pay)}</td>
					<td>${format_currency(s.total_deduction)}</td>
					<td>${format_currency(s.net_pay)}</td>
				</tr>`).join("")}</tbody>
			</table>`
			: `<p class="emp360-empty">${__("Sem folhas de salário submetidas.")}</p>`}
	</div>`;
	return html;
}

function _rh360_tab_deducoes(data) {
	const secao = (titulo, rows, cols) => `
		<div class="emp360-block">
			<div class="emp360-block-title">${titulo}</div>
			${rows.length
				? `<table class="emp360-table">
					<thead><tr>${cols.map((c) => `<th>${c.label}</th>`).join("")}</tr></thead>
					<tbody>${rows.map((r) => `<tr>${cols.map((c) => `<td>${c.render ? c.render(r) : frappe.utils.escape_html(r[c.field] ?? "—")}</td>`).join("")}</tr>`).join("")}</tbody>
				</table>`
				: `<p class="emp360-empty">${__("Nenhum(a).")}</p>`}
		</div>`;

	return secao(__("Deduções Activas"), data.deducoes || [], [
		{ label: __("Nome"), render: (r) => _rh360_link("Outras Deducoes", r.name, r.name) },
		{ label: __("Tipo"), field: "tipo" },
		{ label: __("Valor Mensal"), render: (r) => format_currency(r.valor_mensal) },
		{ label: __("Até"), render: (r) => (r.data_de_fim ? frappe.datetime.str_to_user(r.data_de_fim) : "—") },
	]) + secao(__("Empréstimos Activos"), data.emprestimos || [], [
		{ label: __("Nome"), render: (r) => _rh360_link("Emprestimo", r.name, r.name) },
		{ label: __("Prestação Mensal"), render: (r) => format_currency(r.valor_mensal) },
		{ label: __("Até"), render: (r) => (r.data_de_fim ? frappe.datetime.str_to_user(r.data_de_fim) : "—") },
	]) + secao(__("Proventos (recentes)"), data.remuneracoes || [], [
		{ label: __("Nome"), render: (r) => _rh360_link("Outras Remuneracoes", r.name, r.name) },
		{ label: __("Tipo"), field: "tipo_de_subsidios" },
		{ label: __("Valor"), render: (r) => format_currency(r.valor_a_pagar) },
		{ label: __("Estado"), field: "workflow_state" },
	]) + secao(__("Reclamações de Salário (recentes)"), data.reclamacoes || [], [
		{ label: __("Nome"), render: (r) => _rh360_link("Reclamacao De Salario", r.name, r.name) },
		{ label: __("Mês a Pagar"), field: "mes_a_ser_pago" },
		{ label: __("Valor"), render: (r) => format_currency(r.valor_a_reclamar) },
		{ label: __("Estado"), field: "workflow_state" },
	]);
}

function _rh360_link(doctype, name, texto) {
	return `<a href="${frappe.utils.get_form_link(doctype, name)}" target="_blank">${frappe.utils.escape_html(texto || name)}</a>`;
}

// ─── Ações Rápidas: quick-create dialogs (insert as Rascunho, no auto-submit) ──
function _rh360_tab_acoes(frm, w, data, $b) {
	$b.html(`
		<div class="emp360-actions">
			<button type="button" class="emp360-action-btn" data-act="salario">${__("Definir Salário")}</button>
			<button type="button" class="emp360-action-btn" data-act="deducao">${__("Nova Dedução")}</button>
			<button type="button" class="emp360-action-btn" data-act="emprestimo">${__("Novo Empréstimo")}</button>
			<button type="button" class="emp360-action-btn" data-act="remuneracao">${__("Novo Provento")}</button>
			<button type="button" class="emp360-action-btn" data-act="reclamacao">${__("Nova Reclamação de Salário")}</button>
			${!data.vigilante ? `<button type="button" class="emp360-action-btn" data-act="falta">${__("Registar Falta")}</button>` : ""}
		</div>
		<p class="emp360-muted" style="margin-top:10px">${__("As deduções, empréstimos, proventos e reclamações são criados como Rascunho — seguem o fluxo de aprovação normal (Pendente → Aprovado).")}</p>`);

	$b.find("[data-act]").on("click", function () {
		const act = $(this).attr("data-act");
		if (act === "salario") return _rh360_definir_salario(frm);
		if (act === "deducao") return _rh360_novo_deducao(frm);
		if (act === "emprestimo") return _rh360_novo_emprestimo(frm);
		if (act === "remuneracao") return _rh360_novo_remuneracao(frm);
		if (act === "reclamacao") return _rh360_novo_reclamacao(frm);
		if (act === "falta") {
			// The Ausencia Administrativa form pre-adds this person to a new sheet (onload).
			frappe._fad_preadd = { name: frm.doc.name, employee_name: frm.doc.employee_name,
				employee_number: frm.doc.employee_number,
				department: frm.doc.department, designation: frm.doc.designation };
			return frappe.new_doc("Ausencia Administrativa");
		}
	});
}

// Thin wrappers: the actual dialogs live in sigos.quick_docs (sigos_quick_docs.js),
// shared with Vigilante's "Definir Salário" and the Diretório de Colaboradores page.
function _rh360_novo_deducao(frm) {
	sigos.quick_docs.novo_deducao(frm.doc.name, frm.doc.employee_name, () => _rh360_render(frm));
}

function _rh360_novo_emprestimo(frm) {
	sigos.quick_docs.novo_emprestimo(frm.doc.name, frm.doc.employee_name, () => _rh360_render(frm));
}

function _rh360_novo_remuneracao(frm) {
	sigos.quick_docs.novo_remuneracao(frm.doc.name, frm.doc.employee_name, () => _rh360_render(frm));
}

function _rh360_novo_reclamacao(frm) {
	sigos.quick_docs.nova_reclamacao(frm.doc.name, frm.doc.employee_name, () => _rh360_render(frm));
}

// ─── Definir Salário — Vigilante-linked Employees go through the Vigilante's
// contract/regime resolver (custom_vigilante); an administrativo (no Vigilante)
// gets the simpler straight-value dialog instead. ─────────────────────────────
function _rh360_definir_salario(frm) {
	const vigilante = frm.doc.custom_vigilante;
	if (vigilante) {
		sigos.quick_docs.definir_salario(vigilante, () => _rh360_render(frm));
		return;
	}
	const sal = (_rh360_data[frm.doc.name] && _rh360_data[frm.doc.name].salario) || {};
	sigos.quick_docs.definir_salario_administrativo(frm.doc.name, sal.base_resolvida || 0,
		() => frm.reload_doc(), sal.ssa_atual && sal.ssa_atual.salary_structure);
}

// ─── Self-injected CSS (ASCII only) — same dark-deck language as the Ausências
// board, for visual consistency across SIGOS form decks. ───────────────────────
function _rh360_inject_css() {
	if (document.getElementById("sigos-emp360-css")) return;
	const css = `
#sigos-emp360 {
	margin: 0 0 14px; padding: 16px 18px; border-radius: 14px; color: #fff;
	background: linear-gradient(135deg, #234a73 0%, #1a3a5c 60%, #14304c 100%);
	box-shadow: 0 8px 24px rgba(20,48,76,.28), inset 0 1px 0 rgba(255,255,255,.08);
	border: 1px solid rgba(255,255,255,.06);
}
#sigos-emp360.emp360-loading { padding: 24px; text-align: center; color: rgba(255,255,255,.75); font-style: italic; }
.emp360-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.emp360-title { font-family: var(--sigos-display, system-ui); font-weight: 700; font-size: 1.18em; letter-spacing: .03em; text-transform: uppercase; line-height: 1; }
.emp360-note { font-size: .78em; font-weight: 600; color: #f4cd84; }
.emp360-tiles { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 14px; }
.emp360-tile { min-width: 130px; flex: 1; padding: 10px 14px; border-radius: 10px; background: rgba(255,255,255,.08); border: 1px solid rgba(255,255,255,.1); display: flex; flex-direction: column; gap: 2px; }
.emp360-tile .n { font-family: var(--sigos-display, system-ui); font-weight: 700; font-size: 1.5em; line-height: 1.1; font-variant-numeric: tabular-nums; }
.emp360-tile .lbl { font-size: .68em; text-transform: uppercase; letter-spacing: .05em; color: rgba(255,255,255,.65); }
.emp360-tile.t-aus .n { color: #ff9d9d; }
.emp360-tile.t-fer .n { color: #8fe6b8; }
.emp360-tile.t-sal .n { color: #8fd0ff; }
.emp360-tile.t-ded .n { color: #f4cd84; }
.emp360-tabs { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 16px; border-bottom: 1px solid rgba(255,255,255,.14); padding-bottom: 8px; }
.emp360-tab { background: rgba(255,255,255,.08); border: 1px solid rgba(255,255,255,.12); color: rgba(255,255,255,.78); border-radius: 999px; padding: 6px 14px; font-size: .82em; font-weight: 600; cursor: pointer; }
.emp360-tab:hover { background: rgba(255,255,255,.14); }
.emp360-tab.is-active { background: #e8a020; border-color: #e8a020; color: #14304c; font-weight: 700; }
.emp360-body { margin-top: 14px; }
.emp360-block + .emp360-block { margin-top: 16px; }
.emp360-block-title { font-size: .78em; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; color: #8fd0ff; margin-bottom: 6px; }
.emp360-empty { color: rgba(255,255,255,.6); font-style: italic; font-size: .86em; margin: 4px 0; }
.emp360-muted { color: rgba(255,255,255,.6); font-size: .88em; }
.emp360-table { width: 100%; border-collapse: collapse; font-size: .86em; }
.emp360-table th { text-align: left; font-size: .7em; text-transform: uppercase; letter-spacing: .04em; color: rgba(255,255,255,.6); padding: 6px 8px; border-bottom: 1px solid rgba(255,255,255,.14); }
.emp360-table td { padding: 7px 8px; border-bottom: 1px solid rgba(255,255,255,.08); }
.emp360-table tr:hover td { background: rgba(255,255,255,.05); }
.emp360-table a { color: #8fd0ff; }
.emp360-actions { display: flex; flex-wrap: wrap; gap: 10px; }
.emp360-action-btn { background: #e8a020; color: #14304c; border: none; border-radius: 9px; padding: 10px 18px; font-weight: 700; font-size: .9em; letter-spacing: .01em; cursor: pointer; box-shadow: 0 3px 10px rgba(0,0,0,.25); }
.emp360-action-btn:hover { background: #f2b542; }
@media (max-width: 640px) {
	#sigos-emp360 { padding: 12px 13px; }
	.emp360-tile { min-width: calc(50% - 8px); }
	.emp360-action-btn { flex: 1 1 calc(50% - 10px); }
}
`;
	const s = document.createElement("style");
	s.id = "sigos-emp360-css";
	s.textContent = css;
	document.head.appendChild(s);
}
