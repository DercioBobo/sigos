// FALTA ADMINISTRATIVA — the administrativos' "Folha de Faltas", built like the
// Ausências board: pick the Data, tap the search to see every active administrativo
// (grouped by departamento), click to ADD them as an absent card, then set Dias /
// Justificada / Motivo inline. Each card = one Ausencia Administrativa Linha row, written
// live; the native fields/grid stay the source of truth (hidden). Same dark deck
// tokens as Ausências; CSS self-injected, scoped to #sigos-fad-deck, ASCII only.

const FAD_NATIVOS = ["sec_dados", "naming_series", "data", "col_break_1", "n_funcionarios",
	"total_faltas", "sec_tabela", "faltas"];
const FAD_LINHA = "Ausencia Administrativa Linha";
const _fad = { rosterKey: null, roster: null, rosterReq: null, valKey: null, val: null };

frappe.ui.form.on("Ausencia Administrativa", {
	onload(frm) {
		// Opened from the Employee RH 360 "Registar Falta" action: pre-add that person.
		if (frm.is_new() && frappe._fad_preadd) {
			const emp = frappe._fad_preadd;
			frappe._fad_preadd = null;
			if (!(frm.doc.faltas || []).some((r) => r.funcionario === emp.name)) _fad_add(frm, emp);
		}
	},
	refresh(frm) {
		FAD_NATIVOS.forEach((f) => frm.set_df_property(f, "hidden", 1));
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
	faltas_remove(frm) { _fad_recalc(frm); _fad_render(frm); _fad_refresh_results(frm); },
});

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
	_fad_cards(frm, w);
	_fad_tiles(frm, w);
	_fad_footer(frm, w);
	_fad_load_roster(frm).then((ok) => { if (ok) _fad_cards(frm, w); });
	_fad_load_valores(frm, w);
}

function _fad_build_shell(frm, w, sig) {
	const ed = frm.doc.docstatus === 0;
	w.html(`
		<div id="sigos-fad-deck" data-sig="${sig}">
			<div class="fad-top">
				<div class="fad-title">${__("Ausências Administrativas")}</div>
				<span data-fad-chip></span>
			</div>
			<div class="fad-controls">
				<div class="fad-field"><label>${__("Data")}</label><div data-ctrl="data"></div></div>
				<div class="fad-field fad-field-wide fad-lead">${__("Cada dia = 1 falta. As não justificadas são descontadas no salário do período.")}</div>
			</div>
			${ed ? `
			<div class="fad-search">
				<input type="text" class="fad-search-input" data-search
					placeholder="${__("Tocar para ver os administrativos, ou pesquisar…")}" />
				<div class="fad-results" data-results></div>
			</div>` : ""}
			<div class="fad-cards" data-fad-cards></div>
			<div class="fad-empty" data-fad-empty></div>
			<div data-fad-tiles></div>
			<div data-fad-footer></div>
		</div>`);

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
	const rows = d.faltas || [];
	const proc = rows.filter((r) => r.processado_em_folha).length;
	let chip;
	if (d.docstatus === 2) chip = ["off", __("Cancelada")];
	else if (d.docstatus === 1 && proc && proc === rows.length) chip = ["lock", __("Processada na folha")];
	else if (d.docstatus === 1) chip = ["ok", proc ? __("Submetida · {0} processada(s)", [proc]) : __("Submetida")];
	else if (!d.data) chip = ["wait", __("Defina a data")];
	else if (!rows.length) chip = ["wait", __("Sem funcionários")];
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
			|| _fad_norm(`${r.employee_name} ${r.name} ${r.department || ""} ${r.designation || ""}`).includes(termo));
		if (!lista.length) {
			$r.html(`<div class="fad-res-hint">${__("Nenhum administrativo encontrado.")}</div>`);
			return;
		}
		const grupos = {};
		lista.forEach((r) => {
			const g = r.department || __("Sem departamento");
			(grupos[g] = grupos[g] || []).push(r);
		});
		const livres = lista.filter((r) => !naFolha.has(r.name) && !r.ja_registado && !r.licenca).length;
		let html = `<div class="fad-res-head">${__("{0} administrativo(s) · {1} disponível(eis) — clique para marcar a falta",
			[lista.length, livres])}</div>`;
		Object.keys(grupos).forEach((g) => {
			html += `<div class="fad-grp"><div class="fad-grp-head"><span>${esc(g)}</span><span class="fad-grp-n">${grupos[g].length}</span></div>`;
			grupos[g].forEach((r) => {
				let tag = "";
				if (naFolha.has(r.name)) tag = `<span class="fad-res-tag tag-neste">${__("Nesta folha")}</span>`;
				else if (r.ja_registado) tag = `<span class="fad-res-tag tag-outro">${__("Já em {0}", [esc(r.ja_registado)])}</span>`;
				else if (r.licenca) tag = `<span class="fad-res-tag tag-licenca">${esc(r.licenca)}</span>`;
				const off = !!tag;
				html += `<div class="fad-res ${off ? "is-off" : ""}" data-emp="${esc(r.name)}">
					${off ? "" : `<span class="fad-res-plus">+</span>`}
					${_fad_avatar(r.employee_name)}
					<div class="fad-res-info"><b>${esc(r.employee_name || r.name)}</b>
						<span class="fad-res-meta">${[r.name, r.designation].filter(Boolean).map(esc).join(" · ")}</span></div>
					${tag}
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

// ─── Absent cards (one per row) ───────────────────────────────────────────────────
function _fad_cards(frm, w) {
	const $c = w.find("[data-fad-cards]");
	if (!$c.length) return;
	const rows = frm.doc.faltas || [];
	const ed = frm.doc.docstatus === 0;
	w.find("[data-fad-empty]").toggle(!rows.length).text(ed
		? __("Toque na pesquisa para ver os administrativos e marcar quem faltou.")
		: __("Sem funcionários nesta folha."));
	const vivos = new Set(rows.map((r) => r.name));
	$c.children("[data-row]").each(function () {
		if (!vivos.has(this.getAttribute("data-row"))) $(this).remove();
	});
	rows.forEach((r) => {
		let $k = $c.children().filter(function () { return this.getAttribute("data-row") === r.name; });
		if (!$k.length) $k = _fad_card_new(frm, r).appendTo($c);
		_fad_card_update(frm, $k, r);
	});
}

function _fad_pode_justif(frm, r) {
	return frm.doc.docstatus === 0 || (frm.doc.docstatus === 1 && !r.processado_em_folha);
}

function _fad_card_new(frm, r) {
	const $k = $(`
		<div class="fad-card" data-row="${frappe.utils.escape_html(r.name)}">
			<div class="fad-card-top">
				<span data-ava></span>
				<div class="fad-who">
					<div class="fad-name" data-nome></div>
					<span class="fad-meta" data-meta></span>
					<div class="fad-badges" data-badges></div>
				</div>
				<div class="fad-inline">
					<label class="fad-f"><span>${__("Dias")}</span>
						<input type="number" min="1" max="31" step="1" class="fad-num" data-dias /></label>
					<button type="button" class="fad-toggle" data-justif></button>
				</div>
				<button type="button" class="fad-remove" data-remove title="${__("Remover")}">&times;</button>
			</div>
			<input type="text" class="fad-motivo" data-motivo placeholder="${__("Motivo / observações (opcional)")}" />
		</div>`);
	// Always act on the LIVE row: a save/update reloads frm.doc with fresh objects.
	const nome = r.name;
	const cur = () => (frm.doc.faltas || []).find((x) => x.name === nome);
	$k.find("[data-dias]").on("change", function () {
		const row = cur();
		if (!row || frm.doc.docstatus !== 0) return;
		const v = Math.min(Math.max(cint(this.value) || 1, 1), 31);
		this.value = v;
		if (v !== cint(row.dias)) frappe.model.set_value(row.doctype, row.name, "dias", v);
	});
	$k.find("[data-justif]").on("click", () => {
		const row = cur();
		if (!row || !_fad_pode_justif(frm, row)) return;
		frappe.model.set_value(row.doctype, row.name, "justificada", row.justificada ? 0 : 1);
	});
	$k.find("[data-motivo]").on("change", function () {
		const row = cur();
		if (!row || !_fad_pode_justif(frm, row)) return;
		if ((this.value || "") !== (row.motivo || "")) frappe.model.set_value(row.doctype, row.name, "motivo", this.value || "");
	});
	$k.find("[data-remove]").on("click", () => {
		const row = cur();
		if (row && frm.doc.docstatus === 0) _fad_remove(frm, row);
	});
	return $k;
}

function _fad_card_update(frm, $k, r) {
	const esc = frappe.utils.escape_html;
	const ed = frm.doc.docstatus === 0;
	const just = _fad_pode_justif(frm, r);
	const emp = (_fad.roster || []).find((x) => x.name === r.funcionario) || {};
	const nome = r.nome_do_funcionario || emp.employee_name || r.funcionario;
	const dias = Math.max(cint(r.dias) || 1, 1);

	const $ava = $k.find("[data-ava]");
	if ($ava.attr("data-n") !== nome) $ava.attr("data-n", nome).html(_fad_avatar(nome));
	$k.find("[data-nome]").text(nome);
	$k.find("[data-meta]").html([r.funcionario, r.departamento || emp.department, emp.designation]
		.filter(Boolean).map(esc).join(" · "));

	const de = r.data_inicio || frm.doc.data;
	const ate = r.data_fim || (de ? frappe.datetime.add_days(de, dias - 1) : null);
	const datas = de ? frappe.datetime.str_to_user(de) + (dias > 1 && ate ? ` – ${frappe.datetime.str_to_user(ate)}` : "") : "";
	const v = _fad.val && _fad.val.por_funcionario && _fad.val.por_funcionario[r.funcionario];
	const conta = frm.doc.docstatus === 2 ? 0 : dias;
	let b = `<span class="fad-bdg bdg-peso">${__("Faltas")}: <b>${dias}</b></span>`;
	if (datas) b += `<span class="fad-bdg bdg-mes">${datas}</span>`;
	if (v) b += `<span class="fad-bdg bdg-mes">${__("No período")}: <b>${flt(v.faltas_periodo) + conta}</b></span>`;
	if (r.justificada) b += `<span class="fad-bdg bdg-ok">${__("Justificada — não desconta")}</span>`;
	else if (v && flt(v.valor_por_falta)) b += `<span class="fad-bdg bdg-peso">&asymp; ${format_currency(dias * flt(v.valor_por_falta))} ${__("de desconto")}</span>`;
	else b += `<span class="fad-bdg bdg-peso">${__("Desconta no salário")}</span>`;
	if (r.processado_em_folha) b += `<span class="fad-bdg bdg-lock">${__("Processada")}: ${esc(r.processado_em_folha)}</span>`;
	$k.find("[data-badges]").html(b);

	$k.toggleClass("is-just", !!r.justificada);
	const $d = $k.find("[data-dias]").prop("disabled", !ed);
	if (!$d.is(":focus")) $d.val(dias);
	$k.find("[data-justif]").prop("disabled", !just).toggleClass("is-on", !!r.justificada)
		.html(r.justificada ? `&#10003; ${__("Justificada")}` : __("Justificar"));
	const $m = $k.find("[data-motivo]").prop("disabled", !just).toggle(just || !!r.motivo);
	if (!$m.is(":focus")) $m.val(r.motivo || "");
	$k.find("[data-remove]").toggle(ed);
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
		_fad_cards(frm, w);
		_fad_tiles(frm, w);
	});
}

function _fad_tiles(frm, w) {
	const $t = w.find("[data-fad-tiles]");
	const rows = frm.doc.faltas || [];
	if (!rows.length) { $t.empty(); return; }
	const pf = (_fad.val && _fad.val.por_funcionario) || {};
	let total = 0, justif = 0, desconto = 0;
	rows.forEach((r) => {
		const d = Math.max(cint(r.dias) || 1, 1);
		total += d;
		if (r.justificada) justif += d;
		else desconto += d * flt((pf[r.funcionario] || {}).valor_por_falta);
	});
	const tile = (cls, n, lbl) => `<div class="fad-tile ${cls}"><div class="n">${n}</div><div class="lbl">${lbl}</div></div>`;
	const p = _fad.val && _fad.val.periodo;
	$t.html(`<div class="fad-tiles">
		${tile("t-sub", rows.length, __("Funcionários"))}
		${tile("t-aus", total, __("Faltas"))}
		${tile("t-mdb", justif, __("Justificadas"))}
		${tile("t-he", _fad.val ? format_currency(desconto) : "…", __("Desconto estimado"))}
	</div>${p ? `<div class="fad-periodo">${__("Período de folha")}: ${frappe.datetime.str_to_user(p.inicio)} – ${frappe.datetime.str_to_user(p.fim)}</div>` : ""}`);
}

// ─── Footer: finish-in-deck CTA (same amber CTA as Ausências) ─────────────────────
function _fad_footer(frm, w) {
	const $f = w.find("[data-fad-footer]");
	if (!$f.length) return;
	const d = frm.doc;
	const rows = d.faltas || [];
	const proc = [...new Set(rows.map((r) => r.processado_em_folha).filter(Boolean))];
	const podeSubmeter = !!(frm.perm && frm.perm[0] && frm.perm[0].submit);
	let html = "";
	if (proc.length) {
		html += `<div class="fad-note">${__("Faltas já processadas na(s) folha(s) {0} — para as alterar, cancele primeiro a folha de salário.",
			[proc.map((s) => `<a href="/app/salary-slip/${encodeURIComponent(s)}">${frappe.utils.escape_html(s)}</a>`).join(", ")])}</div>`;
	}
	let cta = null;
	if (d.docstatus === 0 && rows.length) {
		if (frm.is_new() || frm.is_dirty()) cta = __("Guardar");
		else if (podeSubmeter) cta = __("Submeter Faltas");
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

function _fad_avatar(nome) {
	const limpo = (nome || "").trim();
	const partes = limpo.split(/\s+/).filter(Boolean);
	const ini = partes.length
		? ((partes[0][0] || "") + (partes.length > 1 ? partes[partes.length - 1][0] : "")).toUpperCase()
		: "?";
	let h = 0;
	for (let i = 0; i < limpo.length; i++) h = (h * 31 + limpo.charCodeAt(i)) % 360;
	return `<span class="fad-ava" style="background:hsl(${h},42%,38%)">${frappe.utils.escape_html(ini)}</span>`;
}

// ─── Self-injected CSS (ASCII only) — Ausências deck tokens, own scope ─────────────
function _fad_inject_css() {
	if (document.getElementById("sigos-fad-deck-css")) return;
	const css = `
#sigos-fad-deck {
	margin: 0 0 14px; padding: 16px 18px; border-radius: 14px; color: #fff;
	background: linear-gradient(135deg, #234a73 0%, #1a3a5c 60%, #14304c 100%);
	box-shadow: 0 8px 24px rgba(20,48,76,.28), inset 0 1px 0 rgba(255,255,255,.08);
	border: 1px solid rgba(255,255,255,.06);
}
.fad-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.fad-title { font-family: var(--sigos-display, system-ui); font-weight: 700; font-size: 1.18em; letter-spacing: .03em; text-transform: uppercase; line-height: 1; }
.fad-chip { flex: none; padding: 5px 11px; border-radius: 999px; white-space: nowrap; font-size: .72em; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; border: 1px solid transparent; }
.fad-chip-ok   { background: rgba(47,165,106,.18); color: #8fe6b8; border-color: rgba(47,165,106,.4); }
.fad-chip-wait { background: rgba(255,255,255,.1); color: rgba(255,255,255,.75); }
.fad-chip-lock { background: rgba(232,160,32,.2); color: #f4cd84; border-color: rgba(232,160,32,.45); }
.fad-chip-off  { background: rgba(224,92,92,.2); color: #ffb4b4; border-color: rgba(224,92,92,.5); }
.fad-controls { display: flex; gap: 12px; margin-top: 14px; flex-wrap: wrap; align-items: flex-end; }
.fad-field { display: flex; flex-direction: column; gap: 4px; flex: 1; min-width: 150px; max-width: 220px; }
.fad-field-wide { flex: 3; max-width: none; }
.fad-field > label { font-size: .7em; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; color: rgba(255,255,255,.65); margin: 0; }
.fad-lead { font-size: .8em; color: rgba(255,255,255,.6); padding-bottom: 7px; }
#sigos-fad-deck .frappe-control { margin: 0 !important; }
#sigos-fad-deck .control-label, #sigos-fad-deck .help-box { display: none !important; }
#sigos-fad-deck .control-input input {
	background: rgba(255,255,255,.96); border: 1px solid rgba(255,255,255,.25); border-radius: 8px; color: #1a3a5c; font-weight: 600; height: 32px;
}
#sigos-fad-deck .control-value, #sigos-fad-deck .like-disabled-input {
	color: #fff !important; background: rgba(255,255,255,.08); border-radius: 8px; border-color: rgba(255,255,255,.15);
	padding: 5px 10px; min-height: 32px; box-sizing: border-box; display: flex; align-items: center;
}
.fad-search { margin-top: 16px; position: relative; }
.fad-search-input { width: 100%; height: 36px; border-radius: 9px; border: 1px solid rgba(255,255,255,.25); background: rgba(255,255,255,.96); color: #1a3a5c; font-weight: 600; padding: 0 12px; }
.fad-search-input::placeholder { color: #97a3b0; font-weight: 500; }
.fad-results:not(:empty) { margin-top: 8px; background: rgba(255,255,255,.06); border: 1px solid rgba(255,255,255,.12); border-radius: 10px; padding: 6px; max-height: 340px; overflow-y: auto; }
.fad-res-head { padding: 4px 8px 8px; font-size: .76em; color: rgba(255,255,255,.65); }
.fad-res-hint { padding: 10px 8px; color: rgba(255,255,255,.6); font-size: .84em; font-style: italic; }
.fad-grp { margin: 2px 0 6px; }
.fad-grp + .fad-grp { border-top: 1px solid rgba(255,255,255,.08); padding-top: 4px; }
.fad-grp-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 6px 8px 4px; font-size: .72em; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; color: #8fd0ff; }
.fad-grp-n { color: rgba(255,255,255,.55); font-weight: 600; }
.fad-res { display: flex; align-items: center; gap: 9px; padding: 7px 9px; border-radius: 8px; cursor: pointer; }
.fad-res:hover { background: rgba(255,255,255,.1); }
.fad-res.is-active { background: rgba(255,255,255,.14); outline: 1px solid rgba(255,255,255,.3); }
.fad-res.is-off { opacity: .55; cursor: default; padding-left: 40px; }
.fad-res.is-off:hover { background: transparent; }
.fad-res-plus { width: 22px; height: 22px; border-radius: 50%; background: rgba(47,165,106,.85); color: #fff; display: inline-flex; align-items: center; justify-content: center; font-weight: 700; flex: none; }
.fad-res-info { display: flex; flex-direction: column; min-width: 0; font-size: .9em; flex: 1; }
.fad-res-meta { font-size: .82em; color: rgba(255,255,255,.6); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fad-res-tag { flex: none; margin-left: auto; font-size: .66em; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }
.tag-neste { background: rgba(255,255,255,.12); color: rgba(255,255,255,.7); }
.tag-outro { background: rgba(232,160,32,.2); color: #f4cd84; border: 1px solid rgba(232,160,32,.4); }
.tag-licenca { background: rgba(90,140,220,.2); color: #a8c8f0; border: 1px solid rgba(90,140,220,.4); }
.fad-ava { width: 30px; height: 30px; border-radius: 50%; flex: none; display: inline-flex; align-items: center; justify-content: center; font-weight: 700; font-size: .76em; color: #fff; letter-spacing: .02em; box-shadow: inset 0 -2px 4px rgba(0,0,0,.22), 0 1px 2px rgba(0,0,0,.2); }
.fad-res .fad-ava { width: 28px; height: 28px; }
.fad-cards { margin-top: 14px; display: flex; flex-direction: column; gap: 10px; }
.fad-cards:empty { display: none; }
.fad-empty { margin-top: 14px; color: rgba(255,255,255,.6); font-style: italic; font-size: .86em; }
.fad-card { background: rgba(255,255,255,.09); border: 1px solid rgba(255,255,255,.12); border-left: 3px solid #e05c5c; border-radius: 10px; padding: 10px 12px; animation: fad-in .18s ease-out; }
.fad-card.is-just { border-left-color: #2fa56a; }
@keyframes fad-in { from { opacity: 0; transform: translateY(-5px); } to { opacity: 1; transform: none; } }
.fad-card-top { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.fad-who { flex: 1 1 220px; min-width: 0; }
.fad-name { font-weight: 700; font-size: 1em; }
.fad-meta { display: block; font-size: .78em; color: rgba(255,255,255,.6); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fad-badges { display: flex; gap: 6px; margin-top: 6px; flex-wrap: wrap; }
.fad-bdg { font-size: .68em; font-weight: 700; padding: 2px 8px; border-radius: 999px; letter-spacing: .03em; white-space: nowrap; }
.fad-bdg b { font-variant-numeric: tabular-nums; }
.bdg-peso { background: rgba(224,92,92,.18); color: #ffb4b4; border: 1px solid rgba(224,92,92,.4); }
.bdg-ok   { background: rgba(47,165,106,.16); color: #8fe6b8; border: 1px solid rgba(47,165,106,.4); }
.bdg-mes  { background: rgba(255,255,255,.1); color: rgba(255,255,255,.78); border: 1px solid rgba(255,255,255,.16); }
.bdg-lock { background: rgba(232,160,32,.16); color: #f4cd84; border: 1px solid rgba(232,160,32,.4); }
.fad-inline { display: flex; align-items: flex-end; gap: 8px; flex: none; }
.fad-f { display: flex; flex-direction: column; gap: 3px; margin: 0; }
.fad-f > span { font-size: .68em; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; color: rgba(255,255,255,.6); }
.fad-num { width: 64px; height: 32px; border-radius: 8px; border: 1px solid rgba(255,255,255,.25); background: rgba(255,255,255,.96); color: #1a3a5c; font-weight: 700; padding: 0 8px; text-align: center; }
.fad-num:disabled { background: rgba(255,255,255,.08); color: #fff; border-color: rgba(255,255,255,.15); }
.fad-toggle { height: 32px; background: rgba(255,255,255,.1); border: 1px solid rgba(255,255,255,.25); color: #fff; border-radius: 999px; padding: 0 14px; font-weight: 700; font-size: .8em; cursor: pointer; white-space: nowrap; }
.fad-toggle:hover:not([disabled]) { background: rgba(255,255,255,.18); }
.fad-toggle.is-on { background: rgba(47,165,106,.85); border-color: rgba(47,165,106,.9); }
.fad-toggle[disabled] { opacity: .6; cursor: default; }
.fad-remove { background: rgba(255,255,255,.1); border: none; color: #ffb4b4; width: 26px; height: 26px; border-radius: 7px; font-size: 1.1em; line-height: 1; cursor: pointer; flex: none; }
.fad-remove:hover { background: rgba(224,92,92,.3); }
.fad-motivo { display: block; width: 100%; margin-top: 9px; height: 30px; border-radius: 8px; border: 1px solid rgba(255,255,255,.2); background: rgba(255,255,255,.92); color: #1a3a5c; font-weight: 600; font-size: .86em; padding: 0 10px; }
.fad-motivo::placeholder { color: #97a3b0; font-weight: 500; }
.fad-motivo:disabled { background: rgba(255,255,255,.06); color: rgba(255,255,255,.8); border-color: rgba(255,255,255,.1); }
.fad-tiles { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 16px; }
.fad-tile { min-width: 100px; flex: 1; padding: 10px 14px; border-radius: 10px; background: rgba(255,255,255,.08); border: 1px solid rgba(255,255,255,.1); display: flex; flex-direction: column; gap: 2px; }
.fad-tile .n { font-family: var(--sigos-display, system-ui); font-weight: 700; font-size: 1.5em; line-height: 1.1; font-variant-numeric: tabular-nums; }
.fad-tile .lbl { font-size: .68em; text-transform: uppercase; letter-spacing: .05em; color: rgba(255,255,255,.65); }
.fad-tile.t-aus .n { color: #ff9d9d; }
.fad-tile.t-sub .n { color: #8fd0ff; }
.fad-tile.t-mdb .n { color: #8fe6b8; }
.fad-tile.t-he .n { color: #ffb27a; }
.fad-periodo { margin-top: 8px; font-size: .74em; color: rgba(255,255,255,.55); }
[data-fad-footer]:not(:empty) { margin-top: 14px; border-top: 1px solid rgba(255,255,255,.12); padding-top: 12px; display: flex; flex-direction: column; gap: 10px; }
.fad-cta-row { display: flex; justify-content: flex-end; }
.fad-cta { background: #e8a020; color: #14304c; border: none; border-radius: 9px; padding: 9px 24px; font-weight: 800; font-size: .95em; letter-spacing: .02em; cursor: pointer; box-shadow: 0 3px 10px rgba(0,0,0,.25); }
.fad-cta:hover { background: #f2b542; }
.fad-note { font-size: .84em; font-weight: 600; color: #f4cd84; background: rgba(232,160,32,.12); border: 1px solid rgba(232,160,32,.3); border-radius: 9px; padding: 8px 12px; }
.fad-note a { color: #fff; text-decoration: underline; }
@media (max-width: 640px) {
	#sigos-fad-deck { padding: 12px 13px; }
	.fad-field { max-width: none; min-width: 100%; }
	.fad-results:not(:empty) { max-height: 55vh; }
	.fad-res { padding: 11px 9px; }
	.fad-inline { width: 100%; }
	.fad-toggle { flex: 1; }
	.fad-tile { min-width: calc(50% - 8px); }
	.fad-cta { width: 100%; padding: 12px; }
}
`;
	const s = document.createElement("style");
	s.id = "sigos-fad-deck-css";
	s.textContent = css;
	document.head.appendChild(s);
}
