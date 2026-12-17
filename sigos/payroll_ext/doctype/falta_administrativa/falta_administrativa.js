// FALTA ADMINISTRATIVA — same "deck" language as the Ausências board (dark gradient
// panel, uppercase title + status chip, header fields mounted inside, the absent
// person as a card with initials avatar + badges, stat tiles and an amber CTA), so
// recording a falta looks and feels the same for vigilantes and administrativos.
// The native fields stay the source of truth (bound two-way); they're just hidden.
// CSS is scoped to #sigos-fad-deck and self-injected (ASCII only), so it never
// depends on the Ausências form having been opened first.

const FAD_NATIVOS = [
	"sec_dados", "naming_series", "funcionario", "nome_do_funcionario", "departamento",
	"col_break_1", "data_inicio", "data_fim", "n_de_faltas", "sec_justificacao",
	"justificada", "motivo", "col_break_2", "processado_em_folha",
];
let _fad_ctx = { key: null, data: null, pedido: null };

frappe.ui.form.on("Falta Administrativa", {
	setup(frm) {
		// Only administrativos (no Vigilante) — vigilantes' faltas go through Ausencias.
		frm.set_query("funcionario", () => ({
			filters: { custom_vigilante: ["is", "not set"], status: "Active" },
		}));
	},
	refresh(frm) {
		FAD_NATIVOS.forEach((f) => frm.set_df_property(f, "hidden", 1));
		_fad_render(frm);
	},
	funcionario(frm) { _fad_render(frm); },
	data_inicio(frm) { _fa_contar(frm); _fad_render(frm); },
	data_fim(frm) { _fa_contar(frm); _fad_render(frm); },
	justificada(frm) { _fad_render(frm); },
	motivo(frm) { _fad_update_footer(frm, frm.fields_dict.deck_falta.$wrapper); },
});

function _fa_contar(frm) {
	const ini = frm.doc.data_inicio;
	const fim = frm.doc.data_fim || ini;
	if (!ini) return;
	const n = frappe.datetime.get_diff(fim, ini) + 1;
	frm.set_value("n_de_faltas", n > 0 ? n : 0);
}

// ─── Deck: build the shell once per (doc, state), then refresh its parts ───────
function _fad_estado(frm) {
	const d = frm.doc;
	return {
		cabecalho: d.docstatus === 0,                                       // funcionario / datas
		justif: d.docstatus === 0 || (d.docstatus === 1 && !d.processado_em_folha), // allow_on_submit
	};
}

function _fad_render(frm) {
	const f = frm.fields_dict.deck_falta;
	if (!f) return;
	_fad_inject_css();
	const w = f.$wrapper;
	const est = _fad_estado(frm);
	const sig = `${frm.doc.name || "new"}|${frm.doc.docstatus}|${est.cabecalho}|${est.justif}`;
	if (w.find("#sigos-fad-deck").attr("data-sig") !== sig) _fad_build_shell(frm, w, sig, est);
	_fad_sync_controls(frm);
	_fad_update_chip(frm, w);
	_fad_update_card(frm, w, est);
	_fad_load_ctx(frm, w);
	_fad_update_footer(frm, w);
}

function _fad_build_shell(frm, w, sig, est) {
	w.html(`
		<div id="sigos-fad-deck" data-sig="${sig}">
			<div class="fad-top">
				<div class="fad-title">${__("Falta Administrativa")}</div>
				<span data-fad-chip></span>
			</div>
			<div class="fad-controls">
				<div class="fad-field fad-field-wide"><label>${__("Funcionário")}</label><div data-ctrl="funcionario"></div></div>
				<div class="fad-field"><label>${__("Data")}</label><div data-ctrl="data_inicio"></div></div>
				<div class="fad-field"><label>${__("Até (inclusive)")}</label><div data-ctrl="data_fim"></div></div>
			</div>
			<div data-fad-card></div>
			<div class="fad-tiles" data-fad-tiles></div>
			<div data-fad-footer></div>
		</div>`);

	const ro = est.cabecalho ? 0 : 1;
	const mk = (fieldname, df) => {
		const c = frappe.ui.form.make_control({
			df: Object.assign({ fieldname, read_only: ro }, df, {
				onchange: () => {
					const v = c.get_value() || null;
					if ((v || "") !== (frm.doc[fieldname] || "")) frm.set_value(fieldname, v);
				},
			}),
			parent: w.find(`[data-ctrl="${fieldname}"]`),
			render_input: true,
		});
		return c;
	};
	frm._fad_ctrls = {
		funcionario: mk("funcionario", {
			fieldtype: "Link", options: "Employee", placeholder: __("Escolher administrativo…"),
			get_query: () => ({ filters: { custom_vigilante: ["is", "not set"], status: "Active" } }),
		}),
		data_inicio: mk("data_inicio", { fieldtype: "Date" }),
		data_fim: mk("data_fim", { fieldtype: "Date", placeholder: __("Só um dia") }),
	};
}

function _fad_sync_controls(frm) {
	const c = frm._fad_ctrls || {};
	Object.keys(c).forEach((k) => {
		if ((c[k].get_value() || "") !== (frm.doc[k] || "")) c[k].set_value(frm.doc[k] || "");
	});
}

function _fad_update_chip(frm, w) {
	const d = frm.doc;
	let chip;
	if (d.docstatus === 2) chip = `<span class="fad-chip fad-chip-off">${__("Cancelada")}</span>`;
	else if (d.processado_em_folha) chip = `<span class="fad-chip fad-chip-lock">${__("Processada na folha")}</span>`;
	else if (d.docstatus === 1) chip = `<span class="fad-chip fad-chip-ok">${__("Submetida")}</span>`;
	else if (!d.funcionario || !d.data_inicio) chip = `<span class="fad-chip fad-chip-wait">${__("Escolha funcionário e data")}</span>`;
	else chip = `<span class="fad-chip fad-chip-wait">${__("Rascunho")}</span>`;
	w.find("[data-fad-chip]").html(chip);
}

// ─── The absent employee card (same anatomy as an Ausências card) ────────────────
function _fad_update_card(frm, w, est) {
	const $c = w.find("[data-fad-card]");
	const d = frm.doc;
	if (!d.funcionario) {
		$c.html(`<div class="fad-empty">${__("Escolha o funcionário administrativo e a data da falta.")}</div>`);
		frm._fad_motivo = null;
		return;
	}
	const esc = frappe.utils.escape_html;
	const ctx = _fad_ctx.data || {};
	const nome = d.nome_do_funcionario || ctx.employee_name || d.funcionario;
	const meta = [d.funcionario, ctx.department || d.departamento, ctx.designation].filter(Boolean).map(esc).join(" · ");
	const n = flt(d.n_de_faltas) || 0;
	const datas = d.data_inicio
		? frappe.datetime.str_to_user(d.data_inicio) + (d.data_fim && d.data_fim !== d.data_inicio ? ` – ${frappe.datetime.str_to_user(d.data_fim)}` : "")
		: "";

	const sigCard = `${d.funcionario}|${est.justif}`;
	if ($c.attr("data-sig") !== sigCard) {
		$c.attr("data-sig", sigCard).html(`
			<div class="fad-card">
				<div class="fad-card-top">
					${_fad_avatar(nome)}
					<div class="fad-who">
						<div class="fad-name" data-fad-nome></div>
						<span class="fad-meta" data-fad-meta></span>
						<div class="fad-badges" data-fad-badges></div>
					</div>
					<button type="button" class="fad-toggle" data-fad-justif ${est.justif ? "" : "disabled"}></button>
				</div>
				<div class="fad-motivo"><span>${__("Motivo / Observações")}</span><div data-ctrl="motivo"></div></div>
			</div>`);
		const cm = frappe.ui.form.make_control({
			df: {
				fieldtype: "Small Text", fieldname: "motivo", read_only: est.justif ? 0 : 1,
				placeholder: __("Ex.: doença sem atestado, assunto pessoal…"),
				onchange: () => {
					const v = cm.get_value() || "";
					if (v !== (frm.doc.motivo || "")) frm.set_value("motivo", v);
				},
			},
			parent: $c.find('[data-ctrl="motivo"]'),
			render_input: true,
		});
		frm._fad_motivo = cm;
		$c.find("[data-fad-justif]").on("click", () => {
			if (!_fad_estado(frm).justif) return;
			frm.set_value("justificada", frm.doc.justificada ? 0 : 1);
		});
	}
	if (frm._fad_motivo && (frm._fad_motivo.get_value() || "") !== (d.motivo || "")) frm._fad_motivo.set_value(d.motivo || "");

	$c.find("[data-fad-nome]").text(nome);
	$c.find("[data-fad-meta]").html(meta);
	$c.find("[data-fad-badges]").html(`
		<span class="fad-bdg bdg-peso">${__("Faltas")}: <b>${n}</b></span>
		${datas ? `<span class="fad-bdg bdg-mes">${datas}</span>` : ""}
		${d.justificada
			? `<span class="fad-bdg bdg-ok">${__("Justificada — não desconta")}</span>`
			: `<span class="fad-bdg bdg-peso">${__("Desconta no salário")}</span>`}`);
	$c.find("[data-fad-justif]")
		.toggleClass("is-on", !!d.justificada)
		.html(d.justificada ? `&#10003; ${__("Justificada")}` : __("Marcar como justificada"));
}

// ─── Tiles: this record + the payroll period it falls in ─────────────────────────
function _fad_load_ctx(frm, w) {
	const d = frm.doc;
	if (!d.funcionario) { _fad_ctx = { key: null, data: null }; _fad_update_tiles(frm, w); return; }
	const key = `${d.funcionario}|${d.data_inicio || ""}|${d.name || ""}`;
	if (_fad_ctx.key === key) { _fad_update_tiles(frm, w); return; }
	_fad_ctx = { key, data: null };
	_fad_update_tiles(frm, w);
	frappe.xcall("sigos.payroll_ext.doctype.falta_administrativa.falta_administrativa.get_contexto", {
		funcionario: d.funcionario, data: d.data_inicio || null, excluir: frm.is_new() ? null : d.name,
	}).then((r) => {
		if (_fad_ctx.key !== key) return;  // a newer request won
		_fad_ctx.data = r || {};
		_fad_update_card(frm, w, _fad_estado(frm));
		_fad_update_tiles(frm, w);
	});
}

function _fad_update_tiles(frm, w) {
	const $t = w.find("[data-fad-tiles]");
	const d = frm.doc, c = _fad_ctx.data;
	if (!d.funcionario) { $t.empty(); return; }
	const n = flt(d.n_de_faltas) || 0;
	const tile = (cls, val, lbl) => `<div class="fad-tile ${cls}"><div class="n">${val}</div><div class="lbl">${lbl}</div></div>`;
	if (!c) {
		$t.html(tile("t-aus", n, __("Faltas neste registo")) + tile("", "…", __("A carregar período")));
		return;
	}
	const periodo = c.periodo
		? `${frappe.datetime.str_to_user(c.periodo.inicio)} – ${frappe.datetime.str_to_user(c.periodo.fim)}` : "";
	const conta = d.docstatus === 2 ? 0 : n;
	const naoJust = flt(c.nao_justificadas_periodo) + (d.justificada ? 0 : conta);
	const desconto = d.justificada ? 0 : conta * flt(c.valor_por_falta);
	$t.html(
		tile("t-aus", n, __("Faltas neste registo"))
		+ tile("t-sub", flt(c.faltas_periodo) + conta, __("No período {0}", [periodo]))
		+ tile("t-dob", naoJust, __("Não justificadas no período"))
		+ tile("t-he", format_currency(desconto), __("Desconto estimado deste registo"))
	);
}

// ─── Footer: processed note / finish-in-deck CTA (same amber CTA as Ausências) ──
function _fad_update_footer(frm, w) {
	const $f = w.find("[data-fad-footer]");
	if (!$f.length) return;
	const d = frm.doc;
	let html = "";
	if (d.processado_em_folha) {
		html = `<div class="fad-note">${__("Já processada na folha {0} — para alterar, cancele primeiro a folha.",
			[`<a href="/app/salary-slip/${encodeURIComponent(d.processado_em_folha)}">${frappe.utils.escape_html(d.processado_em_folha)}</a>`])}</div>`;
	} else if (d.docstatus === 0) {
		const guardar = frm.is_new() || frm.is_dirty();
		html = `<div class="fad-cta-row"><button type="button" class="fad-cta" data-fad-cta>${
			guardar ? __("Guardar") : __("Submeter Falta")}</button></div>`;
	} else if (d.docstatus === 1 && frm.is_dirty()) {
		html = `<div class="fad-cta-row"><button type="button" class="fad-cta" data-fad-cta>${__("Actualizar Justificação")}</button></div>`;
	}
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

// ─── Self-injected CSS (ASCII only) — Ausências deck tokens, own scope ───────────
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
.fad-controls { display: flex; gap: 12px; margin-top: 14px; flex-wrap: wrap; }
.fad-field { display: flex; flex-direction: column; gap: 4px; flex: 1; min-width: 150px; }
.fad-field-wide { flex: 2; min-width: 220px; }
.fad-field > label { font-size: .7em; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; color: rgba(255,255,255,.65); margin: 0; }
#sigos-fad-deck .frappe-control { margin: 0 !important; }
#sigos-fad-deck .control-label, #sigos-fad-deck .help-box { display: none !important; }
#sigos-fad-deck .control-input input, #sigos-fad-deck .control-input select, #sigos-fad-deck .control-input textarea {
	background: rgba(255,255,255,.96); border: 1px solid rgba(255,255,255,.25); border-radius: 8px; color: #1a3a5c; font-weight: 600;
}
#sigos-fad-deck .control-input input { height: 32px; }
#sigos-fad-deck .control-input textarea { min-height: 56px; }
#sigos-fad-deck .control-value, #sigos-fad-deck .like-disabled-input {
	color: #fff !important; background: rgba(255,255,255,.08); border-radius: 8px; border-color: rgba(255,255,255,.15);
	padding: 5px 10px; min-height: 32px; box-sizing: border-box; display: flex; align-items: center;
}
#sigos-fad-deck .control-value a, #sigos-fad-deck .like-disabled-input a { color: #fff !important; text-decoration: none; }
.fad-empty { margin-top: 14px; color: rgba(255,255,255,.6); font-style: italic; font-size: .86em; }
.fad-card { margin-top: 14px; background: rgba(255,255,255,.13); border: 1px solid rgba(255,255,255,.12); border-left: 3px solid #e05c5c; border-radius: 10px; padding: 11px 13px; box-shadow: 0 8px 22px rgba(0,0,0,.3); animation: fad-in .18s ease-out; }
@keyframes fad-in { from { opacity: 0; transform: translateY(-5px); } to { opacity: 1; transform: none; } }
.fad-card-top { display: flex; align-items: flex-start; gap: 10px; flex-wrap: wrap; }
.fad-ava { width: 34px; height: 34px; border-radius: 50%; flex: none; display: inline-flex; align-items: center; justify-content: center; font-weight: 700; font-size: .8em; color: #fff; box-shadow: inset 0 -2px 4px rgba(0,0,0,.22), 0 1px 2px rgba(0,0,0,.2); }
.fad-who { flex: 1 1 220px; min-width: 0; }
.fad-name { font-weight: 700; font-size: 1.02em; }
.fad-meta { display: block; font-size: .78em; color: rgba(255,255,255,.6); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fad-badges { display: flex; gap: 6px; margin-top: 6px; flex-wrap: wrap; }
.fad-bdg { font-size: .68em; font-weight: 700; padding: 2px 8px; border-radius: 999px; letter-spacing: .03em; white-space: nowrap; }
.fad-bdg b { font-variant-numeric: tabular-nums; }
.bdg-peso { background: rgba(224,92,92,.18); color: #ffb4b4; border: 1px solid rgba(224,92,92,.4); }
.bdg-ok   { background: rgba(47,165,106,.16); color: #8fe6b8; border: 1px solid rgba(47,165,106,.4); }
.bdg-mes  { background: rgba(255,255,255,.1); color: rgba(255,255,255,.78); border: 1px solid rgba(255,255,255,.16); }
.fad-toggle { flex: none; align-self: center; background: rgba(255,255,255,.1); border: 1px solid rgba(255,255,255,.25); color: #fff; border-radius: 999px; padding: 6px 14px; font-weight: 700; font-size: .8em; cursor: pointer; }
.fad-toggle:hover:not([disabled]) { background: rgba(255,255,255,.18); }
.fad-toggle.is-on { background: rgba(47,165,106,.85); border-color: rgba(47,165,106,.9); }
.fad-toggle[disabled] { opacity: .6; cursor: default; }
.fad-motivo { margin-top: 10px; max-width: 520px; display: flex; flex-direction: column; gap: 3px; }
.fad-motivo > span { font-size: .68em; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; color: rgba(255,255,255,.6); }
.fad-tiles { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 16px; }
.fad-tiles:empty { display: none; }
.fad-tile { min-width: 110px; flex: 1; padding: 10px 14px; border-radius: 10px; background: rgba(255,255,255,.08); border: 1px solid rgba(255,255,255,.1); display: flex; flex-direction: column; gap: 2px; }
.fad-tile .n { font-family: var(--sigos-display, system-ui); font-weight: 700; font-size: 1.5em; line-height: 1.1; font-variant-numeric: tabular-nums; }
.fad-tile .lbl { font-size: .68em; text-transform: uppercase; letter-spacing: .05em; color: rgba(255,255,255,.65); }
.fad-tile.t-aus .n { color: #ff9d9d; }
.fad-tile.t-sub .n { color: #8fd0ff; }
.fad-tile.t-dob .n { color: #f4cd84; }
.fad-tile.t-he .n { color: #ffb27a; }
[data-fad-footer]:not(:empty) { margin-top: 14px; border-top: 1px solid rgba(255,255,255,.12); padding-top: 12px; }
.fad-cta-row { display: flex; justify-content: flex-end; }
.fad-cta { background: #e8a020; color: #14304c; border: none; border-radius: 9px; padding: 9px 24px; font-weight: 800; font-size: .95em; letter-spacing: .02em; cursor: pointer; box-shadow: 0 3px 10px rgba(0,0,0,.25); }
.fad-cta:hover { background: #f2b542; }
.fad-note { font-size: .84em; font-weight: 600; color: #f4cd84; background: rgba(232,160,32,.12); border: 1px solid rgba(232,160,32,.3); border-radius: 9px; padding: 8px 12px; }
.fad-note a { color: #fff; text-decoration: underline; }
@media (max-width: 640px) {
	#sigos-fad-deck { padding: 12px 13px; }
	.fad-field { min-width: calc(50% - 8px); }
	.fad-field-wide { min-width: 100%; }
	.fad-toggle { width: 100%; }
	.fad-tile { min-width: calc(50% - 8px); }
	.fad-cta { width: 100%; padding: 12px; }
}
`;
	const s = document.createElement("style");
	s.id = "sigos-fad-deck-css";
	s.textContent = css;
	document.head.appendChild(s);
}
