// AUSENCIA ADMINISTRATIVA — the administrativos' sheet of absences, same flow as the
// Ausências board: pick the Data, tap the search to see every active administrativo
// (grouped by departamento), click to ADD them. Each person is one entry (Nome, ID,
// Nº Mecanográfico, Dias stepper, status pill), shown as a LIST (default) or as
// CARDS — switchable, remembered per browser. Clicking an entry opens its detail
// modal, where the justificação (estado + motivo) is set. Each entry = one
// Ausencia Administrativa Linha row, written live; native fields/grid stay the
// source of truth (hidden).
// Light surface on Frappe's own theme vars (works in dark mode); navy/gold kept as
// accents only. CSS self-injected, scoped to #sigos-fad-deck / .fad-dlg, ASCII only.

const FAD_NATIVOS = ["sec_dados", "naming_series", "data", "col_break_1", "n_funcionarios",
	"total_faltas", "sec_tabela", "faltas"];
const FAD_LINHA = "Ausencia Administrativa Linha";
const FAD_VISTA_KEY = "sigos_fad_vista";
const _fad = { rosterKey: null, roster: null, rosterReq: null, valKey: null, val: null };

frappe.ui.form.on("Ausencia Administrativa", {
	onload(frm) {
		_fad_limpar_vazias(frm);
		// Opened from the Employee RH 360 "Registar Falta" action: pre-add that person.
		if (frm.is_new() && frappe._fad_preadd) {
			const emp = frappe._fad_preadd;
			frappe._fad_preadd = null;
			_fad_add(frm, emp);
		}
	},
	refresh(frm) {
		FAD_NATIVOS.forEach((f) => frm.set_df_property(f, "hidden", 1));
		_fad_limpar_vazias(frm);
		_fad_render(frm);
	},
	data(frm) {
		_fad_recalc(frm);
		_fad_render(frm);
		_fad_refresh_results(frm);
	},
	after_save() { _fad.rosterKey = null; _fad.valKey = null; },
	after_cancel() { _fad.rosterKey = null; _fad.valKey = null; },
});

frappe.ui.form.on(FAD_LINHA, {
	dias(frm) { _fad_recalc(frm); _fad_render(frm); },
	justificada(frm) { _fad_render(frm); },
	motivo(frm) { _fad_render(frm); },
	faltas_remove(frm) { _fad_recalc(frm); _fad_render(frm); _fad_refresh_results(frm); },
});

// Frappe can seed an empty child row on new docs — the deck only shows real people.
function _fad_limpar_vazias(frm) {
	if (frm.doc.docstatus !== 0) return;
	const vazias = (frm.doc.faltas || []).filter((r) => !r.funcionario);
	if (!vazias.length) return;
	vazias.forEach((r) => frappe.model.clear_doc(r.doctype, r.name));
	frm.refresh_field("faltas");
}

// Client mirror of the server's validate (dates/n_de_faltas/totals) — display only.
function _fad_recalc(frm) {
	if (frm.doc.docstatus !== 0) return;
	const rows = frm.doc.faltas || [];
	rows.forEach((r) => {
		r.dias = Math.max(cint(r.dias) || 1, 1);
		r.n_de_faltas = r.dias;
		r.data_inicio = frm.doc.data || null;
		r.data_fim = frm.doc.data ? frappe.datetime.add_days(frm.doc.data, r.dias - 1) : null;
	});
	frm.doc.n_funcionarios = rows.length;
	frm.doc.total_faltas = rows.reduce((s, r) => s + flt(r.n_de_faltas), 0);
}

function _fad_add(frm, emp) {
	if ((frm.doc.faltas || []).some((r) => r.funcionario === emp.name)) return;
	const row = frappe.model.add_child(frm.doc, FAD_LINHA, "faltas");
	row.funcionario = emp.name;
	row.nome_do_funcionario = emp.employee_name;
	row.numero_mecanografico = emp.employee_number || null;
	row.departamento = emp.department || null;
	row.dias = 1;
	row.justificada = 0;
	_fad_recalc(frm);
	frm.dirty();
	frm.refresh_field("faltas");
	_fad_render(frm);
}

function _fad_remove(frm, row) {
	frappe.model.clear_doc(row.doctype, row.name);
	_fad_recalc(frm);
	frm.dirty();
	frm.refresh_field("faltas");
	_fad_render(frm);
	_fad_refresh_results(frm);
}

function _fad_row(frm, nome) {
	return (frm.doc.faltas || []).find((x) => x.name === nome);
}

function _fad_pode_justif(frm, r) {
	return frm.doc.docstatus === 0 || (frm.doc.docstatus === 1 && !r.processado_em_folha);
}

function _fad_valor(r) {
	const v = _fad.val && _fad.val.por_funcionario && _fad.val.por_funcionario[r.funcionario];
	return v || null;
}

function _fad_mec(r) {
	if (r.numero_mecanografico) return r.numero_mecanografico;
	const e = (_fad.roster || []).find((x) => x.name === r.funcionario);
	return (e && e.employee_number) || "";
}

function _fad_vista() {
	try { return localStorage.getItem(FAD_VISTA_KEY) === "cards" ? "cards" : "list"; } catch (e) { return "list"; }
}

function _fad_periodo_txt(frm, r) {
	const dias = Math.max(cint(r.dias) || 1, 1);
	const de = r.data_inicio || frm.doc.data;
	if (!de) return "";
	const ate = r.data_fim || frappe.datetime.add_days(de, dias - 1);
	return dias > 1
		? `${frappe.datetime.str_to_user(de)} → ${frappe.datetime.str_to_user(ate)}`
		: frappe.datetime.str_to_user(de);
}

// ─── Deck ───────────────────────────────────────────────────────────────────────
function _fad_render(frm) {
	const f = frm.fields_dict.deck_falta;
	if (!f) return;
	_fad_inject_css();
	const w = f.$wrapper;
	const sig = `${frm.doc.name || "new"}|${frm.doc.docstatus}`;
	if (w.find("#sigos-fad-deck").attr("data-sig") !== sig) _fad_build_shell(frm, w, sig);
	const c = frm._fad_data;
	if (c && (c.get_value() || "") !== (frm.doc.data || "")) c.set_value(frm.doc.data || "");
	_fad_chip(frm, w);
	_fad_items(frm, w);
	_fad_resumo(frm, w);
	_fad_footer(frm, w);
	_fad_load_roster(frm).then((ok) => { if (ok) _fad_items(frm, w); });
	_fad_load_valores(frm, w);
}

function _fad_build_shell(frm, w, sig) {
	const ed = frm.doc.docstatus === 0;
	const vista = _fad_vista();
	w.html(`
		<div id="sigos-fad-deck" data-sig="${sig}">
			<div class="fad-head">
				<div class="fad-head-txt">
					<div class="fad-title">${__("Ausências Administrativas")}</div>
					<div class="fad-sub">${__("Cada dia conta 1 falta · as não justificadas descontam no salário do período")}</div>
				</div>
				<div class="fad-head-side">
					<div class="fad-date"><span>${__("Data")}</span><div data-ctrl="data"></div></div>
					<span data-fad-chip></span>
				</div>
			</div>
			<div class="fad-bar">
				${ed ? `
				<div class="fad-search">
					<span class="fad-search-ico">&#9906;</span>
					<input type="text" class="fad-search-input" data-search
						placeholder="${__("Adicionar funcionário — tocar para ver todos, ou escrever nome / ID / nº mecanográfico…")}" />
					<div class="fad-results" data-results></div>
				</div>` : `<div class="fad-bar-fill"></div>`}
				<div class="fad-switch" role="group" aria-label="${__("Vista")}">
					<button type="button" data-vista="list" class="${vista === "list" ? "is-on" : ""}" title="${__("Lista")}">&#9776; ${__("Lista")}</button>
					<button type="button" data-vista="cards" class="${vista === "cards" ? "is-on" : ""}" title="${__("Cartões")}">&#9638; ${__("Cartões")}</button>
				</div>
			</div>
			<div class="fad-items fad-view-${vista}" data-fad-items>
				<div class="fad-thead">
					<span>${__("Funcionário")}</span><span>${__("Dias")}</span><span>${__("Período")}</span><span>${__("Situação")}</span><span></span>
				</div>
			</div>
			<div class="fad-empty" data-fad-empty></div>
			<div data-fad-resumo></div>
			<div data-fad-footer></div>
		</div>`);

	w.find("[data-vista]").on("click", function () {
		const v = this.getAttribute("data-vista");
		try { localStorage.setItem(FAD_VISTA_KEY, v); } catch (e) { /* private mode */ }
		w.find("[data-vista]").removeClass("is-on");
		$(this).addClass("is-on");
		w.find("[data-fad-items]").removeClass("fad-view-list fad-view-cards").addClass(`fad-view-${v}`);
	});

	const cd = frappe.ui.form.make_control({
		df: {
			fieldtype: "Date", fieldname: "data", read_only: ed ? 0 : 1,
			onchange: () => {
				const v = cd.get_value() || null;
				if ((v || "") !== (frm.doc.data || "")) frm.set_value("data", v);
			},
		},
		parent: w.find('[data-ctrl="data"]'),
		render_input: true,
	});
	cd.set_value(frm.doc.data || frappe.datetime.get_today());
	frm._fad_data = cd;

	if (!ed) return;
	const $inp = w.find("[data-search]");
	$inp.on("input focus", () => _fad_results(frm, w, $inp.val() || ""));
	const mover = (dir) => {
		const $todos = w.find("[data-results] .fad-res");
		const $sel = $todos.filter(":not(.is-off)");
		if (!$sel.length) return;
		let i = $sel.index($todos.filter(".is-active"));
		i = i < 0 ? (dir > 0 ? 0 : $sel.length - 1) : Math.min(Math.max(i + dir, 0), $sel.length - 1);
		$todos.removeClass("is-active");
		const alvo = $sel.eq(i).addClass("is-active")[0];
		if (alvo && alvo.scrollIntoView) alvo.scrollIntoView({ block: "nearest" });
	};
	$inp.on("keydown", (e) => {
		if (e.key === "ArrowDown") { e.preventDefault(); mover(1); }
		if (e.key === "ArrowUp") { e.preventDefault(); mover(-1); }
		if (e.key === "Enter") {
			e.preventDefault();
			const $a = w.find("[data-results] .fad-res.is-active:not(.is-off)");
			($a.length ? $a : w.find("[data-results] .fad-res:not(.is-off)").first()).first().trigger("click");
		}
		if (e.key === "Escape") { $inp.val(""); w.find("[data-results]").empty(); $inp.blur(); }
	});
	$(document).off("mousedown.fadroster").on("mousedown.fadroster", (e) => {
		if (!$(e.target).closest(".fad-search").length) w.find("[data-results]").empty();
	});
}

function _fad_chip(frm, w) {
	const d = frm.doc;
	const rows = (d.faltas || []).filter((r) => r.funcionario);
	const proc = rows.filter((r) => r.processado_em_folha).length;
	let chip;
	if (d.docstatus === 2) chip = ["off", __("Cancelada")];
	else if (d.docstatus === 1 && proc && proc === rows.length) chip = ["lock", __("Processada")];
	else if (d.docstatus === 1) chip = ["ok", __("Submetida")];
	else chip = ["wait", __("Rascunho")];
	w.find("[data-fad-chip]").html(`<span class="fad-chip fad-chip-${chip[0]}">${chip[1]}</span>`);
}

// ─── Roster (search → add) ──────────────────────────────────────────────────────
function _fad_load_roster(frm) {
	if (!frm.doc.data) return Promise.resolve(false);
	const key = `${frm.doc.data}|${frm.is_new() ? "" : frm.doc.name}`;
	if (_fad.rosterKey === key) return _fad.rosterReq || Promise.resolve(false);
	_fad.rosterKey = key;
	_fad.roster = null;
	_fad.rosterReq = frappe.xcall(
		"sigos.payroll_ext.doctype.ausencia_administrativa.ausencia_administrativa.get_administrativos",
		{ data: frm.doc.data, excluir: frm.is_new() ? null : frm.doc.name },
	).then((r) => {
		if (_fad.rosterKey !== key) return false;
		_fad.roster = r || [];
		return true;
	});
	return _fad.rosterReq;
}

function _fad_norm(s) {
	return (s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
}

function _fad_refresh_results(frm) {
	const w = frm.fields_dict.deck_falta && frm.fields_dict.deck_falta.$wrapper;
	if (!w) return;
	const $inp = w.find("[data-search]");
	if ($inp.length && w.find("[data-results]").children().length) _fad_results(frm, w, $inp.val() || "");
}

function _fad_results(frm, w, q) {
	const $r = w.find("[data-results]");
	const esc = frappe.utils.escape_html;
	if (!frm.doc.data) {
		$r.html(`<div class="fad-res-hint">${__("Defina a data primeiro.")}</div>`);
		return;
	}
	if (!_fad.roster) $r.html(`<div class="fad-res-hint">${__("A carregar…")}</div>`);
	_fad_load_roster(frm).then(() => {
		const rows = _fad.roster;
		if (!rows) return;
		const naFolha = new Set((frm.doc.faltas || []).map((r) => r.funcionario));
		const termo = _fad_norm(q.trim());
		const lista = rows.filter((r) => !termo
			|| _fad_norm(`${r.employee_name} ${r.name} ${r.employee_number || ""} ${r.department || ""}`).includes(termo));
		if (!lista.length) {
			$r.html(`<div class="fad-res-hint">${__("Nenhum administrativo encontrado.")}</div>`);
			return;
		}
		const grupos = {};
		lista.forEach((r) => {
			const g = r.department || __("Sem departamento");
			(grupos[g] = grupos[g] || []).push(r);
		});
		let html = "";
		Object.keys(grupos).forEach((g) => {
			html += `<div class="fad-grp"><div class="fad-grp-head"><span>${esc(g)}</span><span>${grupos[g].length}</span></div>`;
			grupos[g].forEach((r) => {
				let tag = "";
				if (naFolha.has(r.name)) tag = `<span class="fad-tag">${__("Adicionado")}</span>`;
				else if (r.ja_registado) tag = `<span class="fad-tag fad-tag-warn">${__("Já em {0}", [esc(r.ja_registado)])}</span>`;
				else if (r.licenca) tag = `<span class="fad-tag fad-tag-info">${esc(r.licenca)}</span>`;
				const ids = [r.name, r.employee_number ? `${__("Nº")} ${r.employee_number}` : ""].filter(Boolean).map(esc).join(" · ");
				html += `<div class="fad-res ${tag ? "is-off" : ""}" data-emp="${esc(r.name)}">
					<div class="fad-res-info"><b>${esc(r.employee_name || r.name)}</b><span>${ids}</span></div>
					${tag || `<span class="fad-res-add">+</span>`}
				</div>`;
			});
			html += `</div>`;
		});
		$r.html(html);
		$r.find(".fad-res:not(.is-off)").on("click", function () {
			const emp = rows.find((x) => x.name === this.getAttribute("data-emp"));
			if (!emp) return;
			_fad_add(frm, emp);
			_fad_results(frm, w, w.find("[data-search]").val() || "");
		});
	});
}

// ─── Entries (same markup; list vs cards is pure CSS on the container) ───────────
function _fad_items(frm, w) {
	const $c = w.find("[data-fad-items]");
	if (!$c.length) return;
	const rows = (frm.doc.faltas || []).filter((r) => r.funcionario);
	const ed = frm.doc.docstatus === 0;
	$c.toggleClass("is-empty", !rows.length);
	w.find("[data-fad-empty]").toggle(!rows.length).html(ed
		? `<b>${__("Ninguém marcado ainda.")}</b><span>${__("Use a pesquisa acima para adicionar quem faltou.")}</span>`
		: `<span>${__("Sem funcionários nesta folha.")}</span>`);
	const vivos = new Set(rows.map((r) => r.name));
	$c.children("[data-row]").each(function () {
		if (!vivos.has(this.getAttribute("data-row"))) $(this).remove();
	});
	rows.forEach((r) => {
		let $k = $c.children().filter(function () { return this.getAttribute("data-row") === r.name; });
		if (!$k.length) $k = _fad_item_new(frm, r).appendTo($c);
		_fad_item_update(frm, $k, r);
	});
}

function _fad_item_new(frm, r) {
	const nome = r.name;
	const $k = $(`
		<div class="fad-item" data-row="${frappe.utils.escape_html(nome)}" tabindex="0">
			<div class="fad-who">
				<div class="fad-name" data-nome></div>
				<div class="fad-ids" data-ids></div>
			</div>
			<div class="fad-c-dias">
				<div class="fad-step" data-step>
					<button type="button" data-menos aria-label="-">&minus;</button>
					<span><b data-dias></b> <i data-dias-lbl></i></span>
					<button type="button" data-mais aria-label="+">+</button>
				</div>
			</div>
			<div class="fad-c-per">
				<div data-per></div>
				<div class="fad-per-extra" data-per-extra></div>
			</div>
			<div class="fad-c-status"><span class="fad-pill" data-status></span></div>
			<button type="button" class="fad-x" data-remove title="${__("Remover")}">&times;</button>
		</div>`);
	const passo = (delta) => {
		const row = _fad_row(frm, nome);
		if (!row || frm.doc.docstatus !== 0) return;
		const v = Math.min(Math.max((cint(row.dias) || 1) + delta, 1), 31);
		if (v !== cint(row.dias)) frappe.model.set_value(row.doctype, row.name, "dias", v);
	};
	$k.find("[data-menos]").on("click", (e) => { e.stopPropagation(); passo(-1); });
	$k.find("[data-mais]").on("click", (e) => { e.stopPropagation(); passo(1); });
	$k.find("[data-remove]").on("click", (e) => {
		e.stopPropagation();
		const row = _fad_row(frm, nome);
		if (row && frm.doc.docstatus === 0) _fad_remove(frm, row);
	});
	// The whole entry opens the detail / justificação modal.
	const abrir = () => { const row = _fad_row(frm, nome); if (row) _fad_modal(frm, row); };
	$k.on("click", abrir);
	$k.on("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); abrir(); } });
	return $k;
}

function _fad_item_update(frm, $k, r) {
	const esc = frappe.utils.escape_html;
	const ed = frm.doc.docstatus === 0;
	const dias = Math.max(cint(r.dias) || 1, 1);
	const v = _fad_valor(r);
	const mec = _fad_mec(r);

	$k.find("[data-nome]").text(r.nome_do_funcionario || r.funcionario).attr("title", r.nome_do_funcionario || "");
	$k.find("[data-ids]").html(
		`<span>${esc(r.funcionario)}</span>${mec ? `<span>${__("Nº Mec.")} <b>${esc(mec)}</b></span>` : ""}`);

	$k.find("[data-dias]").text(dias);
	$k.find("[data-dias-lbl]").text(dias === 1 ? __("dia") : __("dias"));
	$k.find("[data-step]").toggleClass("is-ro", !ed);
	$k.find("[data-menos]").prop("disabled", !ed || dias <= 1);
	$k.find("[data-mais]").prop("disabled", !ed || dias >= 31);

	$k.find("[data-per]").text(_fad_periodo_txt(frm, r));
	$k.find("[data-per-extra]").text(v && flt(v.faltas_periodo)
		? __("+{0} já neste período", [flt(v.faltas_periodo)]) : "");

	const nota = r.motivo ? `<span class="fad-pill-nota" title="${esc(r.motivo)}">&#9998;</span>` : "";
	let pill;
	if (r.processado_em_folha) {
		pill = `<span class="fad-dot"></span>${__("Processada")}${nota}`;
	} else if (r.justificada) {
		pill = `<span class="fad-dot"></span>${__("Justificada")}${nota}`;
	} else {
		const valor = v && flt(v.valor_por_falta) ? ` · &asymp; ${format_currency(dias * flt(v.valor_por_falta))}` : "";
		pill = `<span class="fad-dot"></span>${__("Desconta")}${valor}${nota}`;
	}
	$k.find("[data-status]")
		.toggleClass("is-just", !!r.justificada && !r.processado_em_folha)
		.toggleClass("is-proc", !!r.processado_em_folha)
		.html(pill);
	$k.attr("title", _fad_pode_justif(frm, r) ? __("Clique para ver detalhes e justificar") : __("Clique para ver detalhes"));
	$k.find("[data-remove]").toggle(ed);
}

// ─── Detail / justificação modal ──────────────────────────────────────────────────
function _fad_modal(frm, r) {
	const esc = frappe.utils.escape_html;
	const pode = _fad_pode_justif(frm, r);
	const nome = r.nome_do_funcionario || r.funcionario;
	const dias = Math.max(cint(r.dias) || 1, 1);
	const v = _fad_valor(r);
	const mec = _fad_mec(r);
	const vpf = v ? flt(v.valor_por_falta) : 0;
	let just = !!r.justificada;

	const d = new frappe.ui.Dialog({
		title: esc(nome),
		size: "small",
		fields: [
			{ fieldtype: "HTML", fieldname: "topo" },
			{
				fieldtype: "Small Text", fieldname: "motivo", label: __("Motivo / Observações"),
				default: r.motivo || "", read_only: pode ? 0 : 1,
				description: pode ? __("Opcional. Fica registado na ficha do funcionário.") : "",
			},
		],
		primary_action_label: pode ? __("Aplicar") : __("Fechar"),
		primary_action(vals) {
			if (pode) {
				const row = _fad_row(frm, r.name);
				if (row) {
					if (cint(row.justificada) !== (just ? 1 : 0)) frappe.model.set_value(row.doctype, row.name, "justificada", just ? 1 : 0);
					if ((vals.motivo || "") !== (row.motivo || "")) frappe.model.set_value(row.doctype, row.name, "motivo", vals.motivo || "");
				}
			}
			d.hide();
		},
	});
	d.$wrapper.addClass("fad-dlg");

	const linha = (k, val) => val ? `<div class="fad-kv"><span>${k}</span><b>${val}</b></div>` : "";
	const $topo = d.fields_dict.topo.$wrapper;
	$topo.html(`
		<div class="fad-kvs">
			${linha(__("ID"), esc(r.funcionario))}
			${linha(__("Nº Mecanográfico"), mec ? esc(mec) : "—")}
			${linha(__("Período"), esc(_fad_periodo_txt(frm, r)))}
			${linha(__("Dias"), `${dias} ${dias === 1 ? __("falta") : __("faltas")}`)}
			${v ? linha(__("Já neste período"), `${flt(v.faltas_periodo)}`) : ""}
			${vpf ? linha(__("Valor por falta"), format_currency(vpf)) : ""}
		</div>
		<div class="fad-seg-lbl">${__("Justificação")}</div>
		<div class="fad-seg ${pode ? "" : "is-ro"}">
			<button type="button" data-v="0">
				<b>${__("Não justificada")}</b><span>${vpf ? __("Desconta ≈ {0}", [format_currency(dias * vpf)]) : __("Desconta no salário")}</span>
			</button>
			<button type="button" data-v="1">
				<b>${__("Justificada")}</b><span>${__("Conta, mas não desconta")}</span>
			</button>
		</div>
		${r.processado_em_folha ? `<div class="fad-dlg-note">${__("Já processada na folha {0} — cancele a folha para alterar.", [esc(r.processado_em_folha)])}</div>` : ""}`);
	const pintar = () => $topo.find(".fad-seg button").each(function () {
		$(this).toggleClass("is-on", (this.getAttribute("data-v") === "1") === just);
	});
	pintar();
	if (pode) $topo.find(".fad-seg button").on("click", function () { just = this.getAttribute("data-v") === "1"; pintar(); });
	d.show();
}

// ─── Valores (faltas already in the period + price of one falta) ──────────────────
function _fad_load_valores(frm, w) {
	const funcs = (frm.doc.faltas || []).map((r) => r.funcionario).filter(Boolean).sort();
	if (!frm.doc.data || !funcs.length) { _fad.val = null; _fad.valKey = null; return; }
	const key = `${frm.doc.data}|${frm.doc.name || ""}|${funcs.join(",")}`;
	if (_fad.valKey === key) return;
	_fad.valKey = key;
	frappe.xcall("sigos.payroll_ext.doctype.ausencia_administrativa.ausencia_administrativa.get_valores", {
		funcionarios: funcs, data: frm.doc.data, excluir: frm.is_new() ? null : frm.doc.name,
	}).then((r) => {
		if (_fad.valKey !== key) return;
		_fad.val = r || null;
		_fad_items(frm, w);
		_fad_resumo(frm, w);
	});
}

// ─── Summary strip ────────────────────────────────────────────────────────────────
function _fad_resumo(frm, w) {
	const $t = w.find("[data-fad-resumo]");
	const rows = (frm.doc.faltas || []).filter((r) => r.funcionario);
	if (!rows.length) { $t.empty(); return; }
	let total = 0, justif = 0, desconto = 0;
	rows.forEach((r) => {
		const d = Math.max(cint(r.dias) || 1, 1);
		total += d;
		if (r.justificada) justif += d;
		else desconto += d * flt((_fad_valor(r) || {}).valor_por_falta);
	});
	const item = (n, lbl, cls) => `<div class="fad-stat ${cls || ""}"><b>${n}</b><span>${lbl}</span></div>`;
	const p = _fad.val && _fad.val.periodo;
	$t.html(`<div class="fad-resumo">
		${item(rows.length, rows.length === 1 ? __("funcionário") : __("funcionários"))}
		${item(total, total === 1 ? __("falta") : __("faltas"))}
		${item(justif, __("justificadas"), "is-ok")}
		${item(_fad.val ? format_currency(desconto) : "…", __("desconto estimado"), "is-warn")}
		${p ? `<div class="fad-periodo">${__("Folha de {0} a {1}", [frappe.datetime.str_to_user(p.inicio), frappe.datetime.str_to_user(p.fim)])}</div>` : ""}
	</div>`);
}

// ─── Footer: finish-in-deck CTA ───────────────────────────────────────────────────
function _fad_footer(frm, w) {
	const $f = w.find("[data-fad-footer]");
	if (!$f.length) return;
	const d = frm.doc;
	const rows = (d.faltas || []).filter((r) => r.funcionario);
	const proc = [...new Set(rows.map((r) => r.processado_em_folha).filter(Boolean))];
	const podeSubmeter = !!(frm.perm && frm.perm[0] && frm.perm[0].submit);
	let html = "";
	if (proc.length) {
		html += `<div class="fad-note">${__("Processadas na(s) folha(s) {0} — para alterar, cancele primeiro a folha de salário.",
			[proc.map((s) => `<a href="/app/salary-slip/${encodeURIComponent(s)}">${frappe.utils.escape_html(s)}</a>`).join(", ")])}</div>`;
	}
	let cta = null;
	if (d.docstatus === 0 && rows.length) {
		if (frm.is_new() || frm.is_dirty()) cta = __("Guardar");
		else if (podeSubmeter) cta = __("Submeter");
		else html += `<div class="fad-note">${__("Guardada — aguarda submissão pelo RH.")}</div>`;
	} else if (d.docstatus === 1 && frm.is_dirty()) {
		cta = __("Actualizar Justificações");
	}
	if (cta) html += `<div class="fad-cta-row"><button type="button" class="fad-cta" data-fad-cta>${cta}</button></div>`;
	$f.html(html);
	$f.find("[data-fad-cta]").on("click", () => {
		if (d.docstatus === 1) return frm.save("Update");
		if (frm.is_new() || frm.is_dirty()) return frm.save();
		return frm.savesubmit();
	});
}

// ─── Self-injected CSS (ASCII only). Frappe theme vars => light + dark mode ───────
function _fad_inject_css() {
	if (document.getElementById("sigos-fad-deck-css")) return;
	const css = `
#sigos-fad-deck, .fad-dlg {
	--fad-navy: #1a3a5c; --fad-blue: #2c5d8f; --fad-gold: #e8a020;
	--fad-bg: var(--card-bg, #fff); --fad-soft: var(--subtle-fg, #f4f6f9);
	--fad-bd: var(--border-color, #e3e8ef); --fad-tx: var(--text-color, #1f2a37); --fad-mu: var(--text-muted, #6b7685);
	--fad-red: #c2412d; --fad-red-bg: rgba(224,92,92,.10); --fad-red-bd: rgba(224,92,92,.28);
	--fad-grn: #1f8a55; --fad-grn-bg: rgba(47,165,106,.11); --fad-grn-bd: rgba(47,165,106,.30);
}
#sigos-fad-deck {
	position: relative; margin: 0 0 14px; padding: 20px 20px 16px; border-radius: 14px;
	background: var(--fad-bg); color: var(--fad-tx); border: 1px solid var(--fad-bd);
	box-shadow: 0 1px 2px rgba(16,24,40,.04), 0 6px 18px rgba(16,24,40,.05);
}
#sigos-fad-deck::before {
	content: ""; position: absolute; left: 0; right: 0; top: 0; height: 4px; border-radius: 14px 14px 0 0;
	background: linear-gradient(90deg, #1a3a5c 0%, #2c5d8f 55%, #e8a020 100%);
}
.fad-head { display: flex; justify-content: space-between; align-items: flex-end; gap: 16px; flex-wrap: wrap; }
.fad-title { font-family: var(--sigos-display, system-ui); font-weight: 700; font-size: 1.12em; letter-spacing: .03em; text-transform: uppercase; color: var(--fad-navy); line-height: 1.1; }
.fad-sub { margin-top: 4px; font-size: .8em; color: var(--fad-mu); }
.fad-head-side { display: flex; align-items: center; gap: 10px; }
.fad-date { display: flex; align-items: center; gap: 8px; }
.fad-date > span { font-size: .68em; font-weight: 700; text-transform: uppercase; letter-spacing: .06em; color: var(--fad-mu); }
.fad-date .frappe-control { margin: 0 !important; width: 140px; }
#sigos-fad-deck .control-label, #sigos-fad-deck .help-box { display: none !important; }
#sigos-fad-deck .control-input input { height: 32px; border-radius: 8px; font-weight: 600; }
#sigos-fad-deck .control-value, #sigos-fad-deck .like-disabled-input { min-height: 32px; padding: 5px 10px; border-radius: 8px; font-weight: 600; display: flex; align-items: center; }
.fad-chip { padding: 4px 10px; border-radius: 999px; font-size: .68em; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; white-space: nowrap; border: 1px solid transparent; }
.fad-chip-wait { background: var(--fad-soft); color: var(--fad-mu); border-color: var(--fad-bd); }
.fad-chip-ok   { background: var(--fad-grn-bg); color: var(--fad-grn); border-color: var(--fad-grn-bd); }
.fad-chip-lock { background: rgba(232,160,32,.12); color: #a86a06; border-color: rgba(232,160,32,.35); }
.fad-chip-off  { background: var(--fad-red-bg); color: var(--fad-red); border-color: var(--fad-red-bd); }

/* Search + view switcher bar */
.fad-bar { display: flex; align-items: center; gap: 10px; margin-top: 16px; }
.fad-bar-fill { flex: 1; }
.fad-search { position: relative; flex: 1; min-width: 0; }
.fad-search-ico { position: absolute; left: 13px; top: 9px; color: var(--fad-mu); pointer-events: none; transform: rotate(-45deg); }
.fad-search-input { width: 100%; height: 40px; padding: 0 14px 0 36px; border-radius: 10px; border: 1px solid var(--fad-bd); background: var(--fad-soft); color: var(--fad-tx); font-weight: 500; transition: border-color .15s, box-shadow .15s, background .15s; }
.fad-search-input:focus { outline: none; background: var(--fad-bg); border-color: var(--fad-blue); box-shadow: 0 0 0 3px rgba(44,93,143,.15); }
.fad-search-input::placeholder { color: var(--fad-mu); }
.fad-results:not(:empty) { position: absolute; z-index: 20; left: 0; right: 0; top: 46px; max-height: 360px; overflow-y: auto; padding: 6px; border-radius: 12px; background: var(--fad-bg); border: 1px solid var(--fad-bd); box-shadow: 0 12px 32px rgba(16,24,40,.16); }
.fad-res-hint { padding: 12px; color: var(--fad-mu); font-size: .85em; }
.fad-grp + .fad-grp { margin-top: 4px; border-top: 1px solid var(--fad-bd); padding-top: 4px; }
.fad-grp-head { display: flex; justify-content: space-between; padding: 8px 10px 4px; font-size: .66em; font-weight: 700; text-transform: uppercase; letter-spacing: .07em; color: var(--fad-mu); }
.fad-res { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border-radius: 8px; cursor: pointer; }
.fad-res:hover, .fad-res.is-active { background: var(--fad-soft); }
.fad-res.is-off { cursor: default; opacity: .6; }
.fad-res.is-off:hover { background: transparent; }
.fad-res-info { flex: 1; min-width: 0; display: flex; flex-direction: column; font-size: .88em; }
.fad-res-info span { font-size: .84em; color: var(--fad-mu); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fad-res-add { width: 24px; height: 24px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; font-weight: 700; color: var(--fad-blue); border: 1px solid rgba(44,93,143,.35); flex: none; transition: all .12s; }
.fad-res:hover .fad-res-add, .fad-res.is-active .fad-res-add { background: var(--fad-blue); color: #fff; border-color: var(--fad-blue); }
.fad-tag { flex: none; font-size: .64em; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; padding: 2px 8px; border-radius: 999px; background: var(--fad-soft); color: var(--fad-mu); border: 1px solid var(--fad-bd); }
.fad-tag-warn { background: rgba(232,160,32,.12); color: #a86a06; border-color: rgba(232,160,32,.35); }
.fad-tag-info { background: rgba(44,93,143,.10); color: var(--fad-blue); border-color: rgba(44,93,143,.3); }
.fad-switch { flex: none; display: inline-flex; padding: 3px; border-radius: 10px; background: var(--fad-soft); border: 1px solid var(--fad-bd); }
.fad-switch button { border: none; background: transparent; color: var(--fad-mu); font-size: .8em; font-weight: 600; padding: 6px 12px; border-radius: 7px; cursor: pointer; white-space: nowrap; transition: all .12s; }
.fad-switch button.is-on { background: var(--fad-bg); color: var(--fad-navy); box-shadow: 0 1px 3px rgba(16,24,40,.12); }

/* Entries: shared pieces */
.fad-items { margin-top: 14px; }
.fad-items.is-empty { display: none; }
.fad-item { position: relative; cursor: pointer; outline: none; }
.fad-who { grid-area: who; min-width: 0; }
.fad-name { font-weight: 650; font-size: .94em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fad-ids { display: flex; flex-wrap: wrap; gap: 2px 12px; font-size: .76em; color: var(--fad-mu); margin-top: 1px; }
.fad-ids b { color: var(--fad-tx); font-weight: 600; font-variant-numeric: tabular-nums; }
.fad-c-dias { grid-area: dias; }
.fad-c-per { grid-area: per; font-size: .84em; min-width: 0; }
.fad-per-extra { font-size: .86em; color: var(--fad-mu); }
.fad-per-extra:empty { display: none; }
.fad-c-status { grid-area: status; min-width: 0; }
.fad-step { display: inline-flex; align-items: center; height: 30px; border-radius: 999px; background: var(--fad-soft); border: 1px solid var(--fad-bd); }
.fad-step button { width: 28px; height: 28px; border: none; background: transparent; border-radius: 50%; color: var(--fad-tx); font-weight: 700; cursor: pointer; }
.fad-step button:hover:not([disabled]) { background: var(--fad-bd); }
.fad-step button[disabled] { opacity: .3; cursor: default; }
.fad-step > span { min-width: 52px; text-align: center; font-size: .82em; }
.fad-step b { font-variant-numeric: tabular-nums; }
.fad-step i { font-style: normal; color: var(--fad-mu); }
.fad-step.is-ro { background: transparent; border-color: transparent; }
.fad-step.is-ro button { display: none; }
.fad-step.is-ro > span { min-width: 0; text-align: left; }
.fad-pill { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; height: 28px; padding: 0 12px; border-radius: 999px; font-size: .76em; font-weight: 650; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; background: var(--fad-red-bg); color: var(--fad-red); border: 1px solid var(--fad-red-bd); }
.fad-pill.is-just { background: var(--fad-grn-bg); color: var(--fad-grn); border-color: var(--fad-grn-bd); }
.fad-pill.is-proc { background: rgba(232,160,32,.12); color: #a86a06; border-color: rgba(232,160,32,.35); }
.fad-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex: none; }
.fad-pill-nota { margin-left: 2px; opacity: .75; }
.fad-x { grid-area: x; width: 26px; height: 26px; border: none; border-radius: 6px; background: transparent; color: var(--fad-mu); font-size: 1.15em; line-height: 1; cursor: pointer; opacity: 0; transition: opacity .12s, background .12s, color .12s; }
.fad-item:hover .fad-x, .fad-item:focus-within .fad-x { opacity: 1; }
.fad-x:hover { background: var(--fad-red-bg); color: var(--fad-red); }

/* LIST view (default) */
.fad-view-list { border: 1px solid var(--fad-bd); border-radius: 12px; overflow: hidden; }
.fad-view-list .fad-thead, .fad-view-list .fad-item {
	display: grid; align-items: center; column-gap: 16px; padding: 0 14px;
	grid-template-columns: minmax(0, 1fr) 130px 170px minmax(0, 250px) 26px;
	grid-template-areas: "who dias per status x";
}
.fad-view-list .fad-thead { height: 34px; background: var(--fad-soft); border-bottom: 1px solid var(--fad-bd); font-size: .66em; font-weight: 700; text-transform: uppercase; letter-spacing: .07em; color: var(--fad-mu); }
.fad-view-list .fad-item { min-height: 56px; padding-top: 8px; padding-bottom: 8px; transition: background .12s; }
.fad-view-list .fad-item + .fad-item { border-top: 1px solid var(--fad-bd); }
.fad-view-list .fad-item:hover, .fad-view-list .fad-item:focus-visible { background: var(--fad-soft); }
.fad-view-list .fad-item:hover .fad-name { color: var(--fad-blue); }
.fad-view-list .fad-c-status { text-align: right; }

/* CARDS view */
.fad-view-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 12px; }
.fad-view-cards .fad-thead { display: none; }
.fad-view-cards .fad-item {
	display: grid; align-items: center; gap: 10px 8px; padding: 14px;
	grid-template-columns: auto minmax(0, 1fr) auto;
	grid-template-areas: "who who x" "per per per" "dias status status";
	border-radius: 12px; background: var(--fad-bg); border: 1px solid var(--fad-bd);
	transition: box-shadow .15s, transform .15s, border-color .15s;
}
.fad-view-cards .fad-item:hover, .fad-view-cards .fad-item:focus-visible { border-color: rgba(44,93,143,.4); box-shadow: 0 6px 16px rgba(16,24,40,.08); transform: translateY(-1px); }
.fad-view-cards .fad-x { align-self: start; margin: -6px -6px 0 0; }
.fad-view-cards .fad-c-per { color: var(--fad-mu); font-size: .78em; display: flex; gap: 8px; flex-wrap: wrap; }
.fad-view-cards .fad-c-status { justify-self: end; }

.fad-empty { margin-top: 14px; padding: 22px; border-radius: 12px; border: 1px dashed var(--fad-bd); text-align: center; display: flex; flex-direction: column; gap: 4px; color: var(--fad-mu); font-size: .86em; }
.fad-empty b { color: var(--fad-tx); font-weight: 600; }

.fad-resumo { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 22px; margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--fad-bd); }
.fad-stat { display: flex; align-items: baseline; gap: 6px; }
.fad-stat b { font-family: var(--sigos-display, system-ui); font-size: 1.25em; font-variant-numeric: tabular-nums; color: var(--fad-navy); }
.fad-stat span { font-size: .78em; color: var(--fad-mu); }
.fad-stat.is-ok b { color: var(--fad-grn); }
.fad-stat.is-warn b { color: var(--fad-red); }
.fad-periodo { margin-left: auto; font-size: .74em; color: var(--fad-mu); }

[data-fad-footer]:not(:empty) { margin-top: 14px; display: flex; flex-direction: column; gap: 10px; }
.fad-cta-row { display: flex; justify-content: flex-end; }
.fad-cta { background: var(--fad-gold); color: #14304c; border: none; border-radius: 9px; padding: 9px 26px; font-weight: 800; font-size: .92em; cursor: pointer; box-shadow: 0 2px 6px rgba(232,160,32,.35); transition: background .12s; }
.fad-cta:hover { background: #f2b542; }
.fad-note { font-size: .82em; color: #8a5a06; background: rgba(232,160,32,.10); border: 1px solid rgba(232,160,32,.3); border-radius: 9px; padding: 8px 12px; }
.fad-note a { color: inherit; text-decoration: underline; font-weight: 600; }

/* Detail modal */
.fad-kvs { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 16px; padding: 12px 14px; border-radius: 10px; background: var(--fad-soft); border: 1px solid var(--fad-bd); margin-bottom: 16px; }
.fad-kv { display: flex; flex-direction: column; min-width: 0; }
.fad-kv span { font-size: .68em; font-weight: 700; text-transform: uppercase; letter-spacing: .06em; color: var(--fad-mu); }
.fad-kv b { font-size: .9em; font-weight: 600; font-variant-numeric: tabular-nums; }
.fad-seg-lbl { font-size: .72em; font-weight: 700; text-transform: uppercase; letter-spacing: .06em; color: var(--fad-mu); margin-bottom: 6px; }
.fad-seg { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 6px; }
.fad-seg button { text-align: left; padding: 12px 14px; border-radius: 10px; border: 1.5px solid var(--fad-bd); background: var(--fad-bg); color: var(--fad-tx); cursor: pointer; display: flex; flex-direction: column; gap: 3px; transition: all .12s; }
.fad-seg button span { font-size: .78em; color: var(--fad-mu); }
.fad-seg button[data-v="0"].is-on { border-color: var(--fad-red); background: var(--fad-red-bg); }
.fad-seg button[data-v="0"].is-on b { color: var(--fad-red); }
.fad-seg button[data-v="1"].is-on { border-color: var(--fad-grn); background: var(--fad-grn-bg); }
.fad-seg button[data-v="1"].is-on b { color: var(--fad-grn); }
.fad-seg.is-ro button { cursor: default; }
.fad-seg.is-ro button:not(.is-on) { opacity: .45; }
.fad-dlg-note { margin-top: 8px; font-size: .8em; color: #8a5a06; background: rgba(232,160,32,.10); border-radius: 8px; padding: 7px 10px; }

@media (max-width: 760px) {
	#sigos-fad-deck { padding: 16px 13px 13px; }
	.fad-head-side { width: 100%; justify-content: space-between; }
	.fad-bar { flex-wrap: wrap; }
	.fad-search { flex-basis: 100%; }
	.fad-view-list .fad-thead { display: none; }
	.fad-view-list .fad-item {
		grid-template-columns: minmax(0, 1fr) auto auto;
		grid-template-areas: "who status x" "dias per per"; row-gap: 8px;
	}
	.fad-view-cards { grid-template-columns: 1fr; }
	.fad-x { opacity: 1; }
	.fad-periodo { margin-left: 0; width: 100%; }
	.fad-cta { width: 100%; padding: 12px; }
	.fad-seg, .fad-kvs { grid-template-columns: 1fr; }
}
`;
	const s = document.createElement("style");
	s.id = "sigos-fad-deck-css";
	s.textContent = css;
	document.head.appendChild(s);
}
