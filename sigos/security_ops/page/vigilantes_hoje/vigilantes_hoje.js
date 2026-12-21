// SIGOS - Vigilantes de Hoje. All-in-one CCO roster board: everyone scheduled for a
// date+periodo (working AND on folga), contact-to-call, categoria, quick profile —
// marking an absence is just one action here, not the page's only purpose. Writes go
// through the same Ausencias/Tabela Ausencia model the classic quick-add dialog uses
// (sigos.api.marcar_ausencia_rapida finds-or-creates the day's sheet and upserts one
// row, then a plain doc.save() reuses ALL of Ausencias.validate() for free).
// Operations Daylight chrome (indigo interaction, Space Grotesk/Inter/IBM Plex Mono)
// + Ausencias/Rotatividade's amber "a marcar" / green "guardado" accents. Defaults
// LIGHT regardless of OS theme (own localStorage toggle, same idiom as Painel CCO).
frappe.provide("sigos");

frappe.pages["vigilantes-hoje"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Vigilantes de Hoje"), single_column: true });
	wrapper.vigilantes_hoje = new sigos.VigilantesHoje(page, wrapper);
};
frappe.pages["vigilantes-hoje"].on_page_show = function (wrapper) {
	if (wrapper.vigilantes_hoje) wrapper.vigilantes_hoje.refresh();
};

const VH_TIPOS = ["Falta", "Atraso", "Saída Antecipada", "Suspensão", "Licença", "Outro"];
const VH_ACCOES = ["Sem Ação", "Substituto", "Dobra de Turno", "Meia Dobra", "Adiantamento de Turno", "Horas Extras"];
const VH_ACCAO_CAMPO = {
	"Substituto": "vigilante_substituto",
	"Dobra de Turno": "vigilante_a_dobrar",
	"Meia Dobra": "vigilante_a_meia_dobra",
	"Adiantamento de Turno": "vigilante_a_adiantar",
	"Horas Extras": "vigilante_a_horas_extras",
};
const VH_SEVERIDADE = { "Desfalcado": -1, "Falta": 0, "Suspensão": 0, "Atraso": 1, "Saída Antecipada": 1, "Outro": 1, "Licença": 2, "Folga": 3, "Presente": 4 };
// Same palette + assignment order as Escala Do Vigilante's Equipas & Turnos modal —
// Equipa A/B/C.. always gets the same colour on both boards, and across every posto.
const VH_EQUIPA_CORES = ["#7a5ee0", "#1f9d7c", "#d6336c", "#c9821a", "#3a7ec5", "#5a3fc0"];
const VH_PROBLEMA = new Set(["Desfalcado", "Falta", "Suspensão", "Atraso", "Saída Antecipada"]);

// Table view columns — label + a value-extractor used both to render the cell
// and to sort by that column (click header to sort, click again to reverse).
const VH_TBL_COLS = [
	{ key: "nome", label: "Vigilante", val: (r) => (r.nome_completo || r.vigilante || "").toLowerCase() },
	{ key: "posto", label: "Posto", val: (r) => (r.indicativo ? `${r.indicativo} - ` : "") + (r.nome_do_posto || r.posto || "").toLowerCase() },
	{ key: "turno", label: "Turno", val: (r) => (r.turno || "").toLowerCase() },
	{ key: "regime", label: "Regime", val: (r) => (r.regime || "").toLowerCase() },
	{ key: "estado", label: "Estado", val: (r) => VH_SEVERIDADE[r._status] ?? 4 },
	{ key: "accao", label: "Acção", val: (r) => (r.ja_proxima_accao || "").toLowerCase() },
	{ key: "contacto", label: "Contacto", val: (r) => r.contacto || "" },
];

sigos.VigilantesHoje = class VigilantesHoje {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = wrapper;
		this.state = {
			data: frappe.datetime.get_today(),
			periodo: "",   // "Todos" — every período at once, the default view
			grupo_delegados: null,
			busca: "",
			statusFiltro: null,
			postoFiltro: null,
			equipaFiltro: null,   // Turno da Equipa name, or "__sem__" for guards without one
		};
		this.expandedRowKey = null;
		this.userToggledPostos = new Map();
		this.rows = [];
		this.settingsFlags = {};
		this.equipaLabel = {};   // Turno Da Equipa name -> short display label (codigo or derived)
		this.equipaColor = {};  // Turno Da Equipa name -> dot colour, shared across every posto (A is always the same colour everywhere)
		this._dialogOpen = false;

		// Same roster as Ausencias.json's own submit:1 permissions — mirrored here
		// so the board's bulk-submit button only ever appears for someone who
		// could already submit from the classic form (server re-checks anyway,
		// this is just so the button isn't a dead end for everyone else).
		this._podeSubmeter = frappe.user.has_role("Aprovador Operações")
			|| frappe.user.has_role("SIGOS Manager")
			|| frappe.user.has_role("System Manager");

		this.THEME_KEY = "sigos_vhoje_theme";
		this.theme = localStorage.getItem(this.THEME_KEY) || "light";
		this.VIEW_KEY = "sigos_vhoje_view";
		this.viewMode = localStorage.getItem(this.VIEW_KEY) || "table";
		this.tableSort = { campo: null, dir: "asc" };

		this._inject_fonts();
		this._inject_css();
		this._build();
		this._wire();
		this._apply_theme();

		frappe.call({
			method: "sigos.api.get_sigos_settings_flags",
			callback: (r) => {
				this.settingsFlags = r.message || {};
			},
		});
		frappe.call({
			method: "frappe.client.get_list",
			args: { doctype: "Turno Da Equipa", fields: ["name", "codigo"], order_by: "name asc", limit_page_length: 0 },
			callback: (r) => {
				this.equipaLabel = {};
				this.equipaColor = {};
				(r.message || []).forEach((e, i) => {
					this.equipaLabel[e.name] = e.codigo || (e.name.match(/\S+$/) || [e.name])[0];
					// Same palette + same "name asc" order as Escala Do Vigilante's
					// Equipas & Turnos modal, so A/B/C.. share one colour everywhere —
					// same team looks the same whether you're on this board or that one.
					this.equipaColor[e.name] = VH_EQUIPA_CORES[i % VH_EQUIPA_CORES.length];
				});
				this._render();   // refresh already-rendered rows with the resolved labels
			},
		});
		this.refresh();
		this._start_polling();
	}

	// A board meant to stay open all day should actually stay live. Skips a tick
	// while a mark/details dialog is open (don't yank focus mid-edit), while the
	// tab is backgrounded, or if the user has since navigated to a different page
	// (the class instance is kept alive across nav per on_page_show, so the timer
	// would otherwise keep polling forever in the background).
	_start_polling() {
		if (this._pollTimer) clearInterval(this._pollTimer);
		this._pollTimer = setInterval(() => {
			if (this._dialogOpen) return;
			if (document.visibilityState !== "visible") return;
			if (frappe.get_route()[0] !== "vigilantes-hoje") return;
			this.refresh();
		}, 75000);
	}

	// ============================================================ DATA
	refresh() {
		if (this._loading) return;
		this._loading = true;
		this.$root.find(".vh-stamp").text(__("A actualizar…"));
		this._carregar_calendario();

		const escalaCall = new Promise((resolve) => {
			frappe.call({
				method: "sigos.api.get_vigilantes_da_escala",
				args: {
					data: this.state.data,
					periodo: this.state.periodo,
					grupo_delegados: this.state.grupo_delegados,
					incluir_folga: 1,
				},
				callback: (r) => resolve(r.message || []),
				error: () => resolve(null),
			});
		});
		// Best-effort: a failure here shouldn't take down the rest of the board.
		const vagasCall = new Promise((resolve) => {
			frappe.call({
				method: "sigos.api.get_vagas_desfalcadas",
				args: { periodo: this.state.periodo, grupo_delegados: this.state.grupo_delegados },
				callback: (r) => resolve(r.message || []),
				error: () => resolve([]),
			});
		});

		Promise.all([escalaCall, vagasCall]).then(([escala, vagas]) => {
			this._loading = false;
			if (escala === null) {
				this.$root.find(".vh-stamp").text(__("Erro ao actualizar"));
				return;
			}
			const vagaRows = (vagas || []).map((v) => ({
				escala_row: `vaga:${v.name}`,
				vaga_name: v.name,
				posto: v.posto,
				nome_do_posto: v.nome_do_posto,
				indicativo: v.indicativo,
				turno: v.turno,
				turno_equipa: v.turno_equipa,   // team vaga (Calendário de Equipas): "Falta 1 — Equipa 2"
				regime: v.regime,
				delegacao: v.delegacao,
				vigilante_anterior: v.vigilante_anterior,
				vigilante_anterior_nome: v.vigilante_anterior_nome,
				origem_rotatividade: v.origem_rotatividade,
				rotatividade_motivo: v.rotatividade_motivo,
				rotatividade_operacao: v.rotatividade_operacao,
				_isVaga: true,
			}));
			this.rows = [...escala, ...vagaRows];
			this._populate_posto_filter();
			this._populate_equipa_filter();
			this._render();
			const agora = new Date().toLocaleTimeString("pt-PT", { hour: "2-digit", minute: "2-digit" });
			this.$root.find(".vh-stamp").text(__("Actualizado às {0}", [agora]));
		});
	}

	// Deterministic colour per posto (same hash idea as _avatar_html) — tied to
	// the posto's identity, not its position in the table, so it stays correct
	// even when the table is sorted by a different column and posto rows scatter.
	_posto_color(nome) {
		const s = (nome || "").trim();
		if (!s) return "transparent";
		let h = 0;
		for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
		return `hsl(${h}, 62%, 52%)`;
	}

	_status_de(row) {
		if (row._isVaga) return "Desfalcado";
		if (row.e_folga) return "Folga";
		if (row.ja_ausencia_row) return row.ja_tipo_de_ausencia || "Outro";
		return "Presente";
	}

	// ============================================================ RENDER
	_render() {
		this._close_menu(); // an open row menu would otherwise float orphaned over stale DOM
		const q = (this.state.busca || "").trim().toLowerCase();
		this.rows.forEach((r) => { r._status = this._status_de(r); });
		const filtradas = this.rows.filter((r) => {
			if (this.state.statusFiltro && r._status !== this.state.statusFiltro) return false;
			if (this.state.postoFiltro && this._posto_label(r) !== this.state.postoFiltro) return false;
			if (this.state.equipaFiltro) {
				if (this.state.equipaFiltro === "__sem__" ? !!r.turno_equipa : r.turno_equipa !== this.state.equipaFiltro) return false;
			}
			if (!q) return true;
			return (r.nome_completo || "").toLowerCase().includes(q)
				|| (r.mecanografico || "").toLowerCase().includes(q)
				|| this._posto_label(r).toLowerCase().includes(q)
				|| (r.turno || "").toLowerCase().includes(q)
				|| (r.turno_equipa || "").toLowerCase().includes(q)
				|| (this.equipaLabel[r.turno_equipa] || "").toLowerCase() === q;
		});

		const grupos = new Map();
		filtradas.forEach((r) => {
			const key = r.posto || "sem_posto";
			if (!grupos.has(key)) grupos.set(key, { label: this._posto_label(r) || __("Sem Posto"), rows: [] });
			grupos.get(key).rows.push(r);
		});
		grupos.forEach((g) => {
			g.rows.sort((a, b) => {
				const s = (VH_SEVERIDADE[a._status] ?? 4) - (VH_SEVERIDADE[b._status] ?? 4);
				return s !== 0 ? s : (a.nome_completo || "").localeCompare(b.nome_completo || "");
			});
		});

		const total = filtradas.filter((r) => !r._isVaga).length;
		const registados = filtradas.filter((r) => !!r.ja_ausencia_row).length;
		const faltasHoje = filtradas.filter((r) => r._status === "Falta").length;
		const vagasAbertas = filtradas.filter((r) => r._isVaga).length;
		this.$root.find(".vh-sum-total b").text(total);
		this.$root.find(".vh-sum-done b").text(registados);
		this.$root.find(".vh-sum-faltas b").text(faltasHoje);
		this.$root.find(".vh-sum-vagas b").text(vagasAbertas);
		this._atualizar_submit_btn();

		const $wrap = this.$root.find(".vh-roster").empty();
		const $empty = this.$root.find(".vh-empty");
		$empty.toggleClass("show", grupos.size === 0);
		if (grupos.size === 0) {
			$empty.text(this.rows.length === 0
				? __("Nenhum vigilante escalado para esta data e período.")
				: __("Nenhum vigilante ou posto corresponde à pesquisa."));
		}

		const gruposOrdenados = [...grupos.entries()].sort((a, b) => a[1].label.localeCompare(b[1].label));
		if (this.viewMode === "table") this._render_table($wrap, gruposOrdenados);
		else this._render_cards($wrap, gruposOrdenados);
	}

	_grupo_aberto(key, rows) {
		const temProblema = rows.some((r) => VH_PROBLEMA.has(r._status));
		return this.userToggledPostos.has(key) ? this.userToggledPostos.get(key) : temProblema;
	}

	_grupo_cov_chip(rows) {
		// A faltas count is a fact (someone filed it) — "X presentes" would imply
		// confirmed attendance we don't actually have (no check-in mechanism;
		// "not marked absent" isn't the same as "seen present").
		const nFalta = rows.filter((r) => r._status === "Falta").length;
		const nVaga = rows.filter((r) => r._isVaga).length;
		const partes = [];
		if (nVaga) partes.push(`${nVaga} ${__("desfalque")}${nVaga > 1 ? "s" : ""}`);
		if (nFalta) partes.push(`${nFalta} falta${nFalta > 1 ? "s" : ""}`);
		return partes.length ? `<span class="vh-group-cov critical">${partes.join(", ")}</span>` : "";
	}

	// ---- Cards view ------------------------------------------------------
	_render_cards($wrap, gruposOrdenados) {
		gruposOrdenados.forEach(([key, g]) => {
			const aberto = this._grupo_aberto(key, g.rows);
			const $det = $(`
				<details class="vh-group" ${aberto ? "open" : ""}>
					<summary>
						${this._icon("chev", "vh-chev")}
						<span>${frappe.utils.escape_html(g.label)}</span>
						<span class="vh-group-aside">
							${this._grupo_cov_chip(g.rows)}
							<span class="vh-group-n">${g.rows.length}</span>
						</span>
					</summary>
					<div class="vh-rows"></div>
				</details>
			`).appendTo($wrap);

			$det.on("toggle", () => {
				this.userToggledPostos.set(key, $det.prop("open"));
			});

			const $rows = $det.find(".vh-rows");
			g.rows.forEach((row) => this._render_row($rows, row));
		});
	}

	// "24" + Turno da Equipa "Equipa A" -> "24 - A"; no equipa -> just the turno.
	// Team membership is right there on the roster line — no equipa is a no-op.
	// "H2" + "Hotel Xxxxx" -> "H2 - Hotel Xxxxx"; no indicativo -> just the name.
	_posto_label(row) {
		const nome = row.nome_do_posto || row.posto || "";
		return row.indicativo ? `${row.indicativo} - ${nome}` : nome;
	}

	// Why a Desfalque vaga exists — most are opened by a Rotatividade (guard left
	// via RVP/APV/DEM/... with no substituto), so surface who left and the
	// operation's motivo instead of leaving ops guessing. "" when the vaga was
	// opened some other way (no origem_rotatividade to explain it from).
	_vaga_nota(row) {
		if (!row.origem_rotatividade) return "";
		const nome = row.vigilante_anterior_nome || row.vigilante_anterior || __("vigilante não registado");
		const detalhes = [row.rotatividade_operacao, row.rotatividade_motivo ? `${__("motivo")}: ${row.rotatividade_motivo}` : null]
			.filter(Boolean).join(" · ");
		return `${__("Saiu")}: ${nome} — ${__("Rotatividade")} ${row.origem_rotatividade}${detalhes ? ` (${detalhes})` : ""}`;
	}

	_turno_label(row) {
		if (!row.turno_equipa) return row.turno || "";
		const lbl = this.equipaLabel[row.turno_equipa] || row.turno_equipa;
		return `${row.turno || ""} - ${lbl}`;
	}

	// Small colour dot for a guard's Turno da Equipa — "" when there's no equipa
	// (nothing to show, no wasted space). Colour comes from equipaColor, shared
	// across postos so the same team is always the same colour on this board.
	_equipa_dot(turnoEquipa) {
		if (!turnoEquipa) return "";
		const cor = this.equipaColor[turnoEquipa];
		if (!cor) return "";
		return `<span class="vh-eq-dot" style="--ec:${cor}" title="${frappe.utils.escape_html(this.equipaLabel[turnoEquipa] || turnoEquipa)}"></span>`;
	}

	_render_row($parent, row) {
		if (row._isVaga) return this._render_vaga_row($parent, row);
		const key = row.escala_row;
		const status = row._status;
		const metaLine = status === "Folga"
			? `${this._equipa_dot(row.turno_equipa)}<span class="vh-folga-lbl">${frappe.utils.escape_html(this._turno_label({ turno: __("Folga hoje"), turno_equipa: row.turno_equipa }))}</span><span class="dot">·</span>${frappe.utils.escape_html(row.regime || "")}<span class="dot">·</span>${frappe.utils.escape_html(row.delegacao || "")}`
			: `${this._equipa_dot(row.turno_equipa)}<b>${frappe.utils.escape_html(this._turno_label(row))}</b><span class="dot">·</span>${frappe.utils.escape_html(row.regime || "")}<span class="dot">·</span>${frappe.utils.escape_html(row.delegacao || "")}`;
		const tel = (row.contacto || "").replace(/\s/g, "");
		const aberto = this.expandedRowKey === key;
		const temAccao = row.ja_proxima_accao && row.ja_proxima_accao !== "Sem Ação";
		const accaoLine = temAccao
			? `<div class="vh-accao-chip">↳ ${frappe.utils.escape_html(row.ja_proxima_accao)}${row.ja_actor_nome ? `: <b>${frappe.utils.escape_html(row.ja_actor_nome)}</b>` : ""}</div>`
			: "";

		const $row = $(`
			<div class="vh-row" data-status="${status}" data-saved="${row.ja_ausencia_row ? "true" : "false"}" data-open="${aberto ? "true" : "false"}">
				<div class="vh-rowhead" tabindex="0">
					<span class="vh-ring"></span>
					<div class="vh-info">
						<div class="vh-idline">
							<span class="vh-name">${frappe.utils.escape_html(row.nome_completo || row.vigilante)}</span>
							<span class="vh-mec">${frappe.utils.escape_html(row.mecanografico || "")}</span>
							${row.categoria ? `<span class="vh-cat">${frappe.utils.escape_html(row.categoria)}</span>` : ""}
							${row.em_licenca ? `<span class="vh-flag">${this._icon("flag")} ${__("Licença aprovada")}</span>` : ""}
							${this._cobertura_badge_html(row)}
						</div>
						<div class="vh-meta">${metaLine}</div>
						${accaoLine}
					</div>
					<div class="vh-right">
						${tel ? `<a class="vh-call" href="tel:${tel}" title="${__("Ligar a {0}", [frappe.utils.escape_html(row.nome_completo || "")])}">${this._icon("phone")}${frappe.utils.escape_html(row.contacto)}</a>` : ""}
						<div class="vh-status">
							<span class="vh-status-txt">${status === "Presente" ? __("Presente") : __(status)}</span>
							<span class="vh-check">${row.ja_ausencia_row ? this._icon("check") : ""}</span>
							<span class="vh-rowchev">${this._icon("chev")}</span>
						</div>
					</div>
				</div>
				<div class="vh-panel"></div>
			</div>
		`).appendTo($parent);

		$row.find(".vh-rowhead").on("click", () => this._toggle_row(key));
		$row.find(".vh-rowhead").on("keydown", (e) => {
			if (e.key === "Enter" || e.key === " ") { e.preventDefault(); this._toggle_row(key); }
		});
		$row.find(".vh-call").on("click", (e) => e.stopPropagation());

		if (aberto) this._render_panel($row.find(".vh-panel"), row);
	}

	// A vacated posto+regime+turno slot nobody has filled yet — no vigilante, so
	// no click-to-expand, no call button, no menu: there's nothing to act on here
	// except go find someone to cover it.
	_render_vaga_row($parent, row) {
		const metaLine = `${this._equipa_dot(row.turno_equipa)}<b>${frappe.utils.escape_html(row.turno_equipa || row.turno || "")}</b><span class="dot">·</span>${frappe.utils.escape_html(row.regime || "")}<span class="dot">·</span>${frappe.utils.escape_html(row.delegacao || "")}`;
		const nota = this._vaga_nota(row);
		const $row = $(`
			<div class="vh-row vh-row-vaga" data-status="Desfalcado">
				<div class="vh-rowhead vh-rowhead-vaga">
					<span class="vh-ring"></span>
					<div class="vh-info">
						<div class="vh-idline">
							<span class="vh-name vh-vaga-lbl">${__("Desfalque")}</span>
						</div>
						<div class="vh-meta">${metaLine}</div>
						${nota ? `<span class="vh-vaga-note">${this._icon("info")} ${frappe.utils.escape_html(nota)}</span>` : ""}
					</div>
					<div class="vh-right">
						<button type="button" class="vh-actbtn primary vh-vaga-fill-btn">${__("Preencher")}</button>
					</div>
				</div>
			</div>
		`).appendTo($parent);

		$row.find(".vh-vaga-fill-btn").on("click", (e) => {
			e.stopPropagation();
			this._abrir_preencher_vaga_dialog(row);
		});
	}

	_toggle_row(key) {
		this.expandedRowKey = this.expandedRowKey === key ? null : key;
		this._render();
	}

	// ---- Table view --------------------------------------------------------
	// Real columns (Vigilante / Mecanográfico / Categoria / Posto / Turno / Regime
	// / Estado / Acção), each a separate <td> — nothing stacked inside one cell.
	// Sortable: click a header to sort by that column (asc → desc → back to the
	// default posto/severity order); click a different header to switch column.
	// Every row action (incl. Ligar) lives in the "⋯" menu.
	_render_table($wrap, gruposOrdenados) {
		// Zebra by POSTO group, not by raw row position — every row of the same
		// posto shares a shade, alternating from one posto to the next. Tagged here
		// (independent of any later column sort) so the shading still reflects the
		// posto grouping even when the table is temporarily flattened/re-sorted.
		gruposOrdenados.forEach(([, g], gi) => {
			const alt = gi % 2 === 1;
			g.rows.forEach((r) => { r._grupoAlt = alt; });
		});

		let rows;
		if (this.tableSort.campo) {
			const col = VH_TBL_COLS.find((c) => c.key === this.tableSort.campo);
			const dir = this.tableSort.dir === "desc" ? -1 : 1;
			rows = gruposOrdenados.flatMap(([, g]) => g.rows).sort((a, b) => {
				const va = col.val(a), vb = col.val(b);
				if (va < vb) return -1 * dir;
				if (va > vb) return 1 * dir;
				return (a.nome_completo || "").localeCompare(b.nome_completo || "");
			});
		} else {
			rows = gruposOrdenados.flatMap(([, g]) => g.rows);
		}

		const $scroll = $('<div class="vh-tbl-scroll"></div>').appendTo($wrap);
		const $theadRow = $('<tr></tr>');
		VH_TBL_COLS.forEach((col) => {
			const activo = this.tableSort.campo === col.key;
			const icone = activo ? (this.tableSort.dir === "desc" ? "▼" : "▲") : "⇅";
			const $th = $(`
				<th class="vh-tbl-sortable${activo ? " active" : ""}" data-key="${col.key}">
					<span>${__(col.label)}</span>
					<span class="vh-tbl-sort-ico">${icone}</span>
				</th>
			`);
			$th.on("click", () => this._ordenar_tabela(col.key));
			$theadRow.append($th);
		});
		$theadRow.append("<th></th>");

		const $table = $('<table class="vh-tbl"><thead></thead><tbody></tbody></table>').appendTo($scroll);
		$table.find("thead").append($theadRow);
		const $tbody = $table.find("tbody");
		rows.forEach((row) => this._render_table_row($tbody, row));
	}

	_ordenar_tabela(key) {
		if (this.tableSort.campo !== key) {
			this.tableSort = { campo: key, dir: "asc" };
		} else if (this.tableSort.dir === "asc") {
			this.tableSort.dir = "desc";
		} else {
			this.tableSort = { campo: null, dir: "asc" };
		}
		this._render();
	}

	_render_table_row($tbody, row) {
		if (row._isVaga) return this._render_vaga_table_row($tbody, row);
		const status = row._status;
		const postoNome = this._posto_label(row);
		const temAccao = row.ja_proxima_accao && row.ja_proxima_accao !== "Sem Ação";
		const accaoLine = temAccao
			? `↳ ${frappe.utils.escape_html(row.ja_proxima_accao)}${row.ja_actor_nome ? `: <b>${frappe.utils.escape_html(row.ja_actor_nome)}</b>` : ""}`
			: "—";
		const tel = (row.contacto || "").replace(/\s/g, "");

		const $tr = $(`
			<tr class="vh-tbl-row${row._grupoAlt ? " vh-tbl-alt" : ""}" data-status="${status}" style="--pc:${this._posto_color(postoNome)}">
				<td class="vh-tbl-name vh-tbl-stripe">
					${row.em_licenca ? `<span class="vh-tbl-lic" title="${__("Licença aprovada")}">${this._icon("flag")}</span>` : ""}
					${row.cobertura_papel ? `<span class="vh-tbl-lic" title="${frappe.utils.escape_html(row.cobertura_par || "")}">${this._icon("flag")}</span>` : ""}
					<span class="vh-tbl-name-link" title="${__("Ver perfil")}">${frappe.utils.escape_html(row.nome_completo || row.vigilante)}</span>
					${row.cobertura_papel === "titular_coberto" ? `<span class="vh-tbl-cobertura-tag">${__("Coberto")}</span>` : ""}
					${row.cobertura_papel === "cobridor_provisorio" ? `<span class="vh-tbl-cobertura-tag">${__("A Cobrir")}</span>` : ""}
				</td>
				<td><span class="vh-tbl-posto-dot"></span>${frappe.utils.escape_html(postoNome || "—")}</td>
				<td>${this._equipa_dot(row.turno_equipa)}${status === "Folga"
					? `<span class="vh-folga-lbl">${frappe.utils.escape_html(this._turno_label({ turno: __("Folga"), turno_equipa: row.turno_equipa }))}</span>`
					: frappe.utils.escape_html(this._turno_label(row) || "—")}</td>
				<td>${frappe.utils.escape_html(row.regime || "—")}</td>
				<td>
					<span class="vh-status-txt">${status === "Presente" ? __("Presente") : __(status)}</span>
					<span class="vh-check">${row.ja_ausencia_row ? this._icon("check") : ""}</span>
				</td>
				<td class="vh-tbl-accao">${accaoLine}</td>
				<td class="mono">${tel ? `<a class="vh-tbl-tel" href="tel:${tel}">${frappe.utils.escape_html(row.contacto)}</a>` : "—"}</td>
				<td class="vh-tbl-menu-cell"><button type="button" class="vh-tbl-menu-btn" title="${__("Acções")}">⋯</button></td>
			</tr>
		`).appendTo($tbody);

		$tr.find(".vh-tbl-menu-btn").on("click", (e) => {
			e.stopPropagation();
			this._abrir_row_menu(e.currentTarget, row);
		});
		$tr.find(".vh-tbl-tel").on("click", (e) => e.stopPropagation());
		$tr.find(".vh-tbl-name-link").on("click", (e) => {
			e.stopPropagation();
			this._abrir_perfil_dialog(row);
		});
	}

	// Table-view counterpart of _render_vaga_row — no vigilante, so no name link,
	// no phone, no ⋯ menu: the one available action (Preencher) gets its own button.
	_render_vaga_table_row($tbody, row) {
		const postoNome = this._posto_label(row);
		const nota = this._vaga_nota(row);
		const $tr = $(`
			<tr class="vh-tbl-row vh-tbl-row-vaga${row._grupoAlt ? " vh-tbl-alt" : ""}" data-status="Desfalcado" style="--pc:${this._posto_color(postoNome)}">
				<td class="vh-tbl-name vh-tbl-stripe">
					<span class="vh-vaga-lbl">${__("Desfalque")}</span>
					${nota ? `<span class="vh-tbl-lic" title="${frappe.utils.escape_html(nota)}">${this._icon("info")}</span>` : ""}
				</td>
				<td><span class="vh-tbl-posto-dot"></span>${frappe.utils.escape_html(postoNome || "—")}</td>
				<td>${this._equipa_dot(row.turno_equipa)}${frappe.utils.escape_html(row.turno_equipa || row.turno || "—")}</td>
				<td>${frappe.utils.escape_html(row.regime || "—")}</td>
				<td><span class="vh-status-txt">${__("Desfalque")}</span></td>
				<td class="vh-tbl-accao"><button type="button" class="vh-tbl-fill-btn vh-vaga-fill-btn">${__("Preencher")}</button></td>
				<td class="mono">—</td>
				<td class="vh-tbl-menu-cell"></td>
			</tr>
		`).appendTo($tbody);

		$tr.find(".vh-vaga-fill-btn").on("click", (e) => {
			e.stopPropagation();
			this._abrir_preencher_vaga_dialog(row);
		});
	}

	// ---- Row actions menu (custom — used by table view) --------------------
	// position:fixed + appended to document.body, same reasoning as the fix
	// already applied to the mark dialog's Link dropdown this session: a table
	// cell is an even tighter overflow context than a modal body, so this can't
	// risk being clipped by an ancestor's overflow.
	_close_menu() {
		if (this._menuEl) { this._menuEl.remove(); this._menuEl = null; }
		if (this._menuOutsideHandler) {
			document.removeEventListener("click", this._menuOutsideHandler, true);
			document.removeEventListener("keydown", this._menuEscHandler, true);
			this._menuOutsideHandler = null;
		}
	}

	_abrir_row_menu(btnEl, row) {
		this._close_menu();
		const isFolga = row._status === "Folga";
		const isSubmetida = row.ja_registado_estado === "Submetido";

		const $menu = $(`<div class="vh-menu${this.theme === "dark" ? " theme-dark" : ""}"></div>`);
		if (isFolga) {
			$menu.append(`<span class="vh-menu-item disabled">${__("Em folga — sem acção disponível")}</span>`);
		} else if (row.ja_outro_periodo) {
			$menu.append(`<span class="vh-menu-item disabled">${__("Já tem ausência neste dia ({0})", [frappe.utils.escape_html(row.ja_outro_periodo)])}</span>`);
		} else if (row.faltas_pelo_rh) {
			$menu.append(this._menu_btn(__("Ver Perfil"), () => this._abrir_perfil_dialog(row)));
			$menu.append(`<span class="vh-menu-item disabled">${__("Faltas marcadas pelo RH")}</span>`);
		} else if (isSubmetida) {
			$menu.append(this._menu_btn(__("Ver Perfil"), () => this._abrir_perfil_dialog(row)));
		} else {
			$menu.append(this._menu_btn(row.ja_ausencia_row ? __("Rever Marcação") : __("Marcar Ausência"), () => this._abrir_marcar_dialog(row)));
		}

		// Destacar Cobridor: only once a Licença/Suspensão is actually on record for
		// today AND nobody's covering yet (cobertura_de_posto_activa empty) — a guard
		// marked directly on this board (not via Pedido De Licença/Processo
		// Disciplinar) has no Cobertura at all otherwise.
		if (!isFolga && ["Licença", "Suspensão"].includes(row.ja_tipo_de_ausencia) && !row.cobertura_de_posto_activa) {
			$menu.append(this._menu_btn(__("Destacar Cobridor"), () => this._abrir_destacar_cobridor_dialog(row)));
		}
		// Lançar Rotatividade: available regardless of today's status — a transfer/
		// demotion/etc isn't tied to whether the guard is present today.
		$menu.append(this._menu_btn(__("Lançar Rotatividade"), () => sigos.rotatividade_wizard({ vigilante: row.vigilante })));

		$menu.append(`<span class="vh-menu-item disabled">+ ${__("Ocorrência")} <span class="soon">${__("Em breve")}</span></span>`);
		$menu.append(`<span class="vh-menu-item disabled">${__("Ver Histórico")} <span class="soon">${__("Em breve")}</span></span>`);

		$("body").append($menu);
		const rect = btnEl.getBoundingClientRect();
		const largura = $menu.outerWidth();
		const altura = $menu.outerHeight();
		// Clamp on BOTH edges (the earlier version only floored the left bound,
		// so a button near the left of a scrolled-into-view table could still
		// push the menu to hang off past the viewport) and flip above the
		// button when there's no room below.
		let left = rect.right - largura;
		left = Math.max(8, Math.min(left, window.innerWidth - largura - 8));
		let top = rect.bottom + 4;
		if (top + altura > window.innerHeight - 8) top = rect.top - altura - 4;
		top = Math.max(8, top);
		$menu.css({ position: "fixed", top, left });
		this._menuEl = $menu;
		this._menuOutsideHandler = (e) => { if (!$menu[0].contains(e.target) && e.target !== btnEl) this._close_menu(); };
		this._menuEscHandler = (e) => { if (e.key === "Escape") this._close_menu(); };
		setTimeout(() => {
			document.addEventListener("click", this._menuOutsideHandler, true);
			document.addEventListener("keydown", this._menuEscHandler, true);
		}, 0);
	}

	_menu_btn(label, onClick) {
		const $b = $(`<button type="button" class="vh-menu-item">${label}</button>`);
		$b.on("click", () => { this._close_menu(); onClick(); });
		return $b;
	}

	// ============================================================ RESERVA ACTIONS
	// Shared Reserva-guard picker for both Preencher (fill a vaga) and Destacar
	// Cobridor — fetches every Reserva guard (grupo_delegados is being phased out
	// for this customer, so this deliberately doesn't hard-filter by it) and sorts
	// matches from the target delegação first, rather than excluding everyone else.
	_abrir_reserva_picker(opts) {
		frappe.call({
			method: "sigos.api.get_vigilantes_reserva",
			freeze: true,
			callback: (r) => {
				const candidatos = r.message || [];
				if (!candidatos.length) {
					frappe.msgprint(__("Não há vigilantes em Reserva disponíveis."));
					return;
				}
				candidatos.sort((a, b) => {
					const pa = a.delegacao === opts.delegacao ? 0 : 1;
					const pb = b.delegacao === opts.delegacao ? 0 : 1;
					return pa - pb || (a.nome_completo || "").localeCompare(b.nome_completo || "");
				});

				const d = new frappe.ui.Dialog({
					title: opts.titulo,
					fields: [
						{ fieldtype: "HTML", options: `<p class="text-muted" style="margin-bottom:8px">${opts.aviso}</p>` },
						{
							fieldname: "vigilante", fieldtype: "Autocomplete", label: __("Vigilante em Reserva"), reqd: 1,
							options: candidatos.map((v) => ({
								label: `${v.nome_completo || v.vigilante}${v.delegacao ? ` — ${v.delegacao}` : ""}`,
								value: v.vigilante,
							})),
						},
					],
					primary_action_label: __("Confirmar"),
					primary_action: (vals) => {
						if (!vals.vigilante) { frappe.msgprint(__("Escolha um vigilante.")); return; }
						d.hide();
						opts.onConfirm(vals.vigilante);
					},
				});
				d.show();
			},
		});
	}

	_abrir_preencher_vaga_dialog(row) {
		this._abrir_reserva_picker({
			titulo: __("Preencher Vaga"),
			aviso: __("Escolha um vigilante em Reserva para ocupar {0} — {1} ({2}).", [
				frappe.utils.escape_html(this._posto_label(row)),
				frappe.utils.escape_html(row.turno || ""),
				frappe.utils.escape_html(row.regime || ""),
			]),
			delegacao: row.delegacao,
			onConfirm: (vigilante) => {
				frappe.call({
					method: "sigos.api.preencher_vaga",
					args: { vaga_name: row.vaga_name, vigilante },
					freeze: true,
					freeze_message: __("A preencher vaga..."),
					callback: () => {
						frappe.show_alert({ message: __("Vaga preenchida."), indicator: "green" }, 4);
						this.refresh();
					},
				});
			},
		});
	}

	_abrir_destacar_cobridor_dialog(row) {
		const tipo_cobertura = row.ja_tipo_de_ausencia === "Suspensão" ? "Suspensão/Investigação" : "Licença";
		this._abrir_reserva_picker({
			titulo: __("Destacar Cobridor"),
			aviso: __("Escolha um vigilante em Reserva para cobrir {0} enquanto estiver em {1}.", [
				frappe.utils.escape_html(row.nome_completo || row.vigilante),
				frappe.utils.escape_html(row.ja_tipo_de_ausencia || ""),
			]),
			delegacao: row.delegacao,
			onConfirm: (vigilante) => {
				frappe.call({
					method: "sigos.api.destacar_cobridor",
					args: { vigilante_coberto: row.vigilante, tipo_cobertura, vigilante_cobridor: vigilante },
					freeze: true,
					freeze_message: __("A destacar cobridor..."),
					callback: () => {
						frappe.show_alert({ message: __("Cobridor destacado."), indicator: "green" }, 4);
						this.refresh();
					},
				});
			},
		});
	}

	// ============================================================ EXPANDED PANEL
	_render_panel($panel, row) {
		$panel.empty();
		const isFolga = row._status === "Folga";
		const $in = $(`
			<div class="vh-panel-in">
				<div class="vh-profile">
					<div><span class="vh-pf-lbl">${__("Categoria")}</span><span class="vh-pf-val">${frappe.utils.escape_html(row.categoria || "—")}</span></div>
					<div><span class="vh-pf-lbl">${__("Contacto Alternativo")}</span><span class="vh-pf-val mono">${row.contacto_alternativo ? `<a href="tel:${row.contacto_alternativo.replace(/\s/g, "")}">${frappe.utils.escape_html(row.contacto_alternativo)}</a>` : "—"}</span></div>
					<div><span class="vh-pf-lbl">${__("Residência")}</span><span class="vh-pf-val">${frappe.utils.escape_html(row.residencia || "—")}</span></div>
				</div>
				<div class="vh-actions"></div>
			</div>
		`).appendTo($panel);

		const isSubmetida = row.ja_registado_estado === "Submetido";
		const $actions = $in.find(".vh-actions");
		if (isFolga) {
			$actions.append(`<span class="vh-folga-note">${this._icon("info")} ${__("Em folga hoje — sem escala, por isso não há ausência para marcar.")}</span>`);
		} else if (row.ja_outro_periodo) {
			$actions.append(`<span class="vh-folga-note">${this._icon("info")} ${__("Já tem ausência registada neste dia, no período {0} ({1}).", [frappe.utils.escape_html(row.ja_outro_periodo), frappe.utils.escape_html(row.ja_registado_em)])}</span>`);
		} else if (row.faltas_pelo_rh) {
			$actions.append(`<span class="vh-folga-note">${this._icon("info")} ${__("As faltas desta categoria são marcadas pelo RH.")}</span>`);
		} else if (isSubmetida) {
			$actions.append(`<span class="vh-folga-note">${this._icon("info")} ${__("Folha já submetida — só leitura. Use o formulário Ausencias para alterar.")}</span>`);
			const $detBtn = $(`<button class="vh-actbtn primary">${__("Ver Perfil")}</button>`).appendTo($actions);
			$detBtn.on("click", () => this._abrir_perfil_dialog(row));
		} else {
			const $markBtn = $(`<button class="vh-actbtn primary">${row.ja_ausencia_row ? __("Rever Marcação") : __("Marcar Ausência")}</button>`).appendTo($actions);
			$markBtn.on("click", () => this._abrir_marcar_dialog(row));
		}
		$actions.append(`<button class="vh-actbtn ghost" title="${__("Em breve — abre a Ocorrência já com este vigilante e posto preenchidos")}">+ ${__("Ocorrência")} <span class="soon">${__("Em breve")}</span></button>`);
		$actions.append(`<button class="vh-actbtn ghost" title="${__("Em breve")}">${__("Ver Histórico")} <span class="soon">${__("Em breve")}</span></button>`);
	}

	// ============================================================ MARK DIALOG
	// A modal (not inline) — but dressed in the same premium deck language as the
	// rest of SIGOS (Ausencias/Rotatividade pill controls, guard-identity header),
	// not bare default Dialog fields. Only the chrome (title bar, footer buttons)
	// is native Frappe; the body is fully custom HTML/CSS, scoped to .vh-dialog-body
	// so it carries its own copy of the page's design tokens (a Dialog mounts at
	// document.body, outside .vh-root, so CSS var() inheritance can't reach it).
	_avatar_html(nome) {
		const limpo = (nome || "").trim();
		const partes = limpo.split(/\s+/).filter(Boolean);
		const ini = partes.length
			? ((partes[0][0] || "") + (partes.length > 1 ? partes[partes.length - 1][0] : "")).toUpperCase()
			: "?";
		let h = 0;
		for (let i = 0; i < limpo.length; i++) h = (h * 31 + limpo.charCodeAt(i)) % 360;
		return `<span class="vh-dg-ava" style="background:hsl(${h},42%,38%)">${frappe.utils.escape_html(ini)}</span>`;
	}

	// Cobertura De Posto badge — flags either side of an active provisional
	// coverage (Licença, Suspensão/Investigação, etc.): the titular still shown
	// as scheduled (their own escala row is untouched while covered) gets
	// "Coberto Provisoriamente"; the guard actually standing in gets "A Cobrir".
	_cobertura_badge_html(row) {
		if (row.cobertura_papel === "titular_coberto") {
			return `<span class="vh-flag vh-flag-cobertura" title="${__("A cobrir: {0}", [frappe.utils.escape_html(row.cobertura_par || "")])}">${this._icon("flag")} ${__("Coberto Provisoriamente")}</span>`;
		}
		if (row.cobertura_papel === "cobridor_provisorio") {
			return `<span class="vh-flag vh-flag-cobertura" title="${__("A cobrir: {0}", [frappe.utils.escape_html(row.cobertura_par || "")])}">${this._icon("flag")} ${__("A Cobrir")}</span>`;
		}
		return "";
	}

	// Shared by the mark dialog's "Remover Marcação" secondary action and the
	// profile dialog's own — one confirm+call path, not two copies of it.
	_remover_marcacao(row, onDone) {
		frappe.confirm(
			__("Remover a marcação de {0}?", [frappe.utils.escape_html(row.nome_completo || row.vigilante)]),
			() => {
				frappe.call({
					method: "sigos.api.remover_marca_ausencia",
					args: { ausencia_doc: row.ja_ausencia_doc, ausencia_row: row.ja_ausencia_row },
					freeze: true,
					callback: () => {
						if (onDone) onDone();
						frappe.show_alert({ message: __("Marcação removida."), indicator: "green" }, 4);
						this.refresh();
					},
				});
			}
		);
	}

	// ============================================================ PROFILE DIALOG
	// Click a guard's name — everything we already have on them (identity,
	// contacts, posto/turno/regime/delegação) plus the absence record if one
	// exists, with whichever action fits their current state. Supersedes the
	// old standalone read-only "Ver Detalhes" dialog — that content is now the
	// "Ausência Registada" section here, since it was always about the same
	// guard the profile section already shows.
	_abrir_perfil_dialog(row) {
		const isFolga = row._status === "Folga";
		const isMarcado = !!row.ja_ausencia_row;
		const isSubmetida = row.ja_registado_estado === "Submetido";
		const meta = [row.mecanografico, this._posto_label(row), this._turno_label(row), row.regime, row.delegacao]
			.filter(Boolean).join(" · ");
		const val = (v) => (v || v === 0) ? frappe.utils.escape_html(String(v)) : "—";
		const telLink = (v) => v ? `<a href="tel:${v.replace(/\s/g, "")}">${frappe.utils.escape_html(v)}</a>` : "—";

		const d = new frappe.ui.Dialog({
			title: __("Perfil do Vigilante"), size: "large",
			on_hide: () => { this._dialogOpen = false; },
		});
		this._dialogOpen = true;

		const $body = $(`<div class="vh-dialog-body${this.theme === "dark" ? " theme-dark" : ""}">
			<div class="vh-dg-guard">
				${this._avatar_html(row.nome_completo)}
				<div class="vh-dg-guard-txt">
					<span class="vh-dg-name">${frappe.utils.escape_html(row.nome_completo || row.vigilante)}</span>
					<span class="vh-dg-meta">${frappe.utils.escape_html(meta)}</span>
				</div>
				${isSubmetida ? `<span class="vh-dg-submitted-badge">${this._icon("check")} ${__("Submetida")}</span>` : ""}
			</div>
			${row.em_licenca ? `<span class="vh-flag">${this._icon("flag")} ${__("Licença aprovada hoje")} (${frappe.utils.escape_html(row.em_licenca)})</span>` : ""}
			${this._cobertura_badge_html(row)}
			<div>
				<span class="vh-field-lbl">${__("Perfil")}</span>
				<div class="vh-profile vh-dg-fields">
					<div><span class="vh-pf-lbl">${__("Categoria")}</span><span class="vh-pf-val">${val(row.categoria)}</span></div>
					<div><span class="vh-pf-lbl">${__("Contacto Principal")}</span><span class="vh-pf-val mono">${telLink(row.contacto)}</span></div>
					<div><span class="vh-pf-lbl">${__("Contacto Alternativo")}</span><span class="vh-pf-val mono">${telLink(row.contacto_alternativo)}</span></div>
					<div><span class="vh-pf-lbl">${__("Delegação")}</span><span class="vh-pf-val">${val(row.delegacao)}</span></div>
					<div><span class="vh-pf-lbl">${__("Residência")}</span><span class="vh-pf-val">${val(row.residencia)}</span></div>
					${this.settingsFlags.supervisor_activo ? `<div><span class="vh-pf-lbl">${__("Supervisor")}</span><span class="vh-pf-val">${val(row.supervisor)}</span></div>` : ""}
				</div>
			</div>
			${isMarcado ? `
			<div>
				<span class="vh-field-lbl">${__("Ausência Registada")}</span>
				<div class="vh-profile vh-dg-fields">
					<div><span class="vh-pf-lbl">${__("Tipo")}</span><span class="vh-pf-val">${val(row.ja_tipo_de_ausencia)}</span></div>
					<div><span class="vh-pf-lbl">${__("Subtipo")}</span><span class="vh-pf-val">${val(row.ja_subtipo_falta)}</span></div>
					<div><span class="vh-pf-lbl">${__("Faltas Contadas")}</span><span class="vh-pf-val">${val(row.ja_n_de_faltas)}</span></div>
					<div><span class="vh-pf-lbl">${__("Tipo de Justificação")}</span><span class="vh-pf-val">${val(row.ja_tipo_justificacao)}</span></div>
					<div><span class="vh-pf-lbl">${__("Justificativo")}</span><span class="vh-pf-val">${val(row.ja_jutificativo)}</span></div>
					<div><span class="vh-pf-lbl">${__("Próxima Acção")}</span><span class="vh-pf-val">${val(row.ja_proxima_accao)}</span></div>
					${row.ja_actor_nome ? `<div><span class="vh-pf-lbl">${__("Vigilante Envolvido")}</span><span class="vh-pf-val">${val(row.ja_actor_nome)}</span></div>` : ""}
					<div><span class="vh-pf-lbl">${__("Folha")}</span><span class="vh-pf-val mono">${val(row.ja_ausencia_doc)}</span></div>
				</div>
			</div>` : ""}
			${isFolga ? `<span class="vh-folga-note">${this._icon("info")} ${__("Em folga hoje — sem escala, por isso não há ausência para marcar.")}</span>` : ""}
			${!isFolga && row.faltas_pelo_rh ? `<span class="vh-folga-note">${this._icon("info")} ${__("As faltas desta categoria são marcadas pelo RH.")}</span>` : ""}
		</div>`);
		d.$body.html($body);

		if (!isFolga && !isSubmetida && !row.ja_outro_periodo && !row.faltas_pelo_rh) {
			if (isMarcado) {
				d.set_primary_action(__("Rever Marcação"), () => { d.hide(); this._abrir_marcar_dialog(row); });
				d.set_secondary_action_label(__("Remover Marcação"));
				d.set_secondary_action(() => this._remover_marcacao(row, () => d.hide()));
			} else {
				d.set_primary_action(__("Marcar Ausência"), () => { d.hide(); this._abrir_marcar_dialog(row); });
			}
		}

		d.show();
	}

	_abrir_marcar_dialog(row) {
		const isEdit = !!row.ja_ausencia_row;
		const showSubtipo = !!this.settingsFlags.faltas_normal_vermelha_activo;
		const meta = [row.mecanografico, this._turno_label(row), row.regime, this._posto_label(row)].filter(Boolean).join(" · ");

		const d = new frappe.ui.Dialog({
			title: isEdit ? __("Rever Marcação") : __("Marcar Ausência"),
			size: "large",
			fields: [{ fieldname: "vh_area", fieldtype: "HTML" }],
			primary_action_label: __("Guardar"),
			primary_action: () => this._validar_e_guardar(d, $body, row, state, controls, showSubtipo),
			on_hide: () => { this._dialogOpen = false; },
		});
		this._dialogOpen = true;

		const $body = d.fields_dict.vh_area.$wrapper;
		$body.addClass("vh-dialog-body");
		if (this.theme === "dark") $body.addClass("theme-dark");
		$body.html(`
			<div class="vh-dg-guard">
				${this._avatar_html(row.nome_completo)}
				<div class="vh-dg-guard-txt">
					<span class="vh-dg-name">${frappe.utils.escape_html(row.nome_completo || row.vigilante)}</span>
					<span class="vh-dg-meta">${frappe.utils.escape_html(meta)}</span>
				</div>
			</div>
			<div>
				<span class="vh-field-lbl">${__("Tipo de Ausência")}</span>
				<div class="vh-pillrow" data-role="tipo"></div>
			</div>
			<div class="vh-sub-row" data-role="subtipo-wrap">
				<span class="vh-field-lbl">${__("Subtipo de Falta")}</span>
				<div class="vh-pillrow" data-role="subtipo"></div>
			</div>
			<div class="vh-2col">
				<div id="vh-dg-justif"></div>
				<div id="vh-dg-nota"></div>
			</div>
			<div>
				<span class="vh-field-lbl">${__("Próxima Acção")}</span>
				<div class="vh-pillrow" data-role="accao"></div>
			</div>
			<div class="vh-actor-row" data-role="actor-wrap">
				<span class="vh-field-lbl" data-role="actor-lbl"></span>
				<div id="vh-dg-actor"></div>
			</div>
			<div class="vh-dg-err" data-role="err"></div>
		`);

		const state = { tipo: row.ja_tipo_de_ausencia || "Falta", subtipo: row.ja_subtipo_falta || null, accao: row.ja_proxima_accao || "Sem Ação" };
		const controls = {};

		VH_TIPOS.forEach((t) => {
			const $b = $(`<button type="button" class="vh-optbtn" data-tipo="${t}">${__(t)}</button>`).appendTo($body.find('[data-role="tipo"]'));
			if (t === state.tipo) $b.addClass("on");
			$b.on("click", () => {
				$body.find('[data-role="tipo"] .vh-optbtn').removeClass("on");
				$b.addClass("on");
				state.tipo = t;
				$body.find('[data-role="subtipo-wrap"]').toggleClass("show", t === "Falta" && showSubtipo);
			});
		});
		$body.find('[data-role="subtipo-wrap"]').toggleClass("show", state.tipo === "Falta" && showSubtipo);
		["Normal", "Vermelha"].forEach((s) => {
			const $b = $(`<button type="button" class="vh-optbtn sm" data-sub="${s}">${__(s)}</button>`).appendTo($body.find('[data-role="subtipo"]'));
			if (s === state.subtipo) $b.addClass("on");
			$b.on("click", () => {
				$body.find('[data-role="subtipo"] .vh-optbtn').removeClass("on");
				$b.addClass("on");
				state.subtipo = s;
			});
		});

		controls.justif = frappe.ui.form.make_control({
			df: { fieldtype: "Link", fieldname: "tipo_justificacao", options: "Tipo De Justificacao", label: __("Tipo de Justificação") },
			parent: $body.find("#vh-dg-justif"), render_input: true,
		});
		if (row.ja_tipo_justificacao) controls.justif.set_value(row.ja_tipo_justificacao);

		controls.nota = frappe.ui.form.make_control({
			df: { fieldtype: "Data", fieldname: "jutificativo", label: __("Justificativo (nota)") },
			parent: $body.find("#vh-dg-nota"), render_input: true,
		});
		if (row.ja_jutificativo) controls.nota.set_value(row.ja_jutificativo);

		// Same per-acção eligibility rules as the Ausencias deck's _mount_picker —
		// NOT a uniform "status = Reserva" pool. Substituto draws from the bench;
		// Dobra/Meia Dobra must already be scheduled at THIS posto today; Horas
		// Extras is any folga guard in the same delegação (any posto); Adiantamento
		// is any active guard already at this same posto.
		const renderActor = (accao) => {
			$body.find("#vh-dg-actor").empty();
			controls.actor = null;
			const campo = VH_ACCAO_CAMPO[accao] || null;
			if (!campo) { $body.find('[data-role="actor-wrap"]').removeClass("show"); return; }
			$body.find('[data-role="actor-wrap"]').addClass("show");
			$body.find('[data-role="actor-lbl"]').text(__("Vigilante"));
			controls.actor = frappe.ui.form.make_control({
				df: {
					fieldtype: "Link", fieldname: campo, options: "Vigilante",
					placeholder: __("Escolher vigilante…"),
					get_query: () => {
						if (campo === "vigilante_substituto") {
							return { query: "sigos.api.get_substitutos_disponiveis", filters: {
								excluir: row.vigilante || "",
								excluir_lista: JSON.stringify([]),
								grupo_delegados: this.state.grupo_delegados || "",
								data: this.state.data || "", periodo: this.state.periodo || row.periodo || "",
								excluir_doc: row.ja_ausencia_doc || "",
							} };
						}
						if (campo === "vigilante_a_dobrar" || campo === "vigilante_a_meia_dobra") {
							return { query: "sigos.api.get_escalados_no_posto_dia", filters: {
								posto: row.posto || "", data: this.state.data,
								excluir: row.vigilante || "",
								excluir_lista: JSON.stringify([]),
								excluir_doc: row.ja_ausencia_doc || "",
							} };
						}
						if (campo === "vigilante_a_horas_extras") {
							return { query: "sigos.api.get_vigilantes_de_folga_na_delegacao_dia", filters: {
								delegacao: row.delegacao || "", data: this.state.data,
								excluir: row.vigilante || "",
								excluir_lista: JSON.stringify([]),
								excluir_doc: row.ja_ausencia_doc || "",
							} };
						}
						// vigilante_a_adiantar — a guard of the same posto, currently active
						return { filters: { posto_de_vigilancia: row.posto || "", status: "Activo", name: ["!=", row.vigilante || ""] } };
					},
				},
				parent: $body.find("#vh-dg-actor"), render_input: true,
			});
			if (row[`ja_${campo}`]) controls.actor.set_value(row[`ja_${campo}`]);
		};
		VH_ACCOES.forEach((a) => {
			const $b = $(`<button type="button" class="vh-optbtn sm" data-accao="${a}">${__(a)}</button>`).appendTo($body.find('[data-role="accao"]'));
			if (a === state.accao) $b.addClass("on");
			$b.on("click", () => {
				$body.find('[data-role="accao"] .vh-optbtn').removeClass("on");
				$b.addClass("on");
				state.accao = a;
				renderActor(a);
			});
		});
		renderActor(state.accao);

		if (isEdit) {
			d.set_secondary_action_label(__("Remover Marcação"));
			d.set_secondary_action(() => this._remover_marcacao(row, () => d.hide()));
		}

		d.show();
	}

	// Pre-empt the three server rules that were only being caught AFTER a failed
	// save (subtipo required when Falta+setting on, an actor required once an
	// Acção is chosen, Substituto must actually be Reserva) — same rules, just
	// surfaced inline instead of via a generic error dialog.
	_validar_e_guardar(d, $body, row, state, controls, showSubtipo) {
		const $err = $body.find('[data-role="err"]').text("");
		const campoAccao = VH_ACCAO_CAMPO[state.accao] || null;
		const actorVal = controls.actor ? controls.actor.get_value() : null;

		if (state.tipo === "Falta" && showSubtipo && !state.subtipo) {
			$err.text(__("Seleccione o Subtipo de Falta (Normal ou Vermelha)."));
			return;
		}
		if (campoAccao && !actorVal) {
			$err.text(__("Seleccione o Vigilante para a acção \"{0}\".", [state.accao]));
			return;
		}
		if (campoAccao !== "vigilante_substituto" || !actorVal) {
			this._guardar_marcacao(d, row, state, controls);
			return;
		}
		// Substituto specifically must be a benched Reserva guard — the picker is
		// already scoped to that pool via get_query, but a Link field doesn't
		// refuse a manually-typed valid-but-out-of-pool docname, so double check.
		frappe.db.get_value("Vigilante", actorVal, "status").then((r) => {
			const status = r && r.message && r.message.status;
			if (status !== "Reserva") {
				$err.text(__("O vigilante \"{0}\" não está em Reserva (estado actual: {1}) — só vigilantes em Reserva podem ser Substituto.",
					[actorVal, status || __("desconhecido")]));
				return;
			}
			this._guardar_marcacao(d, row, state, controls);
		});
	}

	_guardar_marcacao(d, row, state, controls, motivo_atraso) {
		const campoAccao = VH_ACCAO_CAMPO[state.accao] || null;
		const actorVal = controls.actor ? controls.actor.get_value() : null;

		const args = {
			vigilante: row.vigilante,
			data: this.state.data,
			// "Todos" view has no single período tab — file under the guard's own
			// actual scheduled período instead (matches Ausencias' identity rule).
			periodo: this.state.periodo || row.periodo,
			regime: row.regime,
			turno: row.turno,
			grupo_delegados: this.state.grupo_delegados || null,
			ausencia_row: row.ja_ausencia_row || null,
			tipo_de_ausencia: state.tipo,
			subtipo_falta: state.subtipo || null,
			tipo_justificacao: controls.justif.get_value() || null,
			jutificativo: controls.nota.get_value() || null,
			proxima_accao: state.accao === "Sem Ação" ? null : state.accao,
		};
		if (campoAccao) args[campoAccao] = actorVal;
		if (motivo_atraso) args.motivo_atraso = motivo_atraso;

		frappe.call({
			method: "sigos.api.marcar_ausencia_rapida",
			args,
			freeze: true,
			freeze_message: __("A guardar…"),
			callback: () => {
				d.hide();
				frappe.show_alert({ message: __("Ausência registada."), indicator: "green" }, 4);
				// Offer the Cobridor follow-up right here instead of making them reopen
				// the row menu — only for the two types Cobertura De Posto actually
				// models (Licença/Suspensão), and only if nobody's covering yet.
				if (["Licença", "Suspensão"].includes(state.tipo) && !row.cobertura_de_posto_activa) {
					frappe.confirm(
						__("Destacar um Cobridor agora para {0}?", [frappe.utils.escape_html(row.nome_completo || row.vigilante)]),
						() => { row.ja_tipo_de_ausencia = state.tipo; this._abrir_destacar_cobridor_dialog(row); },
						() => this.refresh(),
					);
				} else {
					this.refresh();
				}
			},
			error: (r) => {
				const msg = [
					r && r.responseJSON && r.responseJSON.exception,
					r && r.responseJSON && r.responseJSON._server_messages,
					r && r._server_messages,
				].filter(Boolean).join(" | ");
				if (msg.includes("Submissão Tardia") || msg.includes("Motivo do Atraso")) {
					frappe.prompt(
						{ fieldname: "motivo", fieldtype: "Small Text", label: __("Motivo do Atraso"), reqd: 1 },
						(pv) => this._guardar_marcacao(d, row, state, controls, pv.motivo),
						__("Submissão Tardia")
					);
				}
			},
		});
	}

	// ============================================================ CHROME (build/wire/theme)
	_build() {
		this.page.main.addClass("sigos-vhoje");
		this.$root = $(`
			<div class="vh-root">
				<div class="vh-head">
					<div>
						<h1 class="vh-h1">${__("Vigilantes de Hoje")}</h1>
						<p class="vh-sub">${__("Sala de controlo — quem está, quem falta e como contactar, tudo num só lugar. Marcar uma ausência é só mais uma acção aqui.")}</p>
					</div>
					<div class="vh-head-actions">
						<span class="vh-stamp"></span>
						<div class="vh-seg" data-role="view">
							<button data-v="table" class="${this.viewMode === "table" ? "on" : ""}">${__("Tabela")}</button>
							<button data-v="cards" class="${this.viewMode === "cards" ? "on" : ""}">${__("Quadro")}</button>
						</div>
						<button class="vh-theme-btn" title="${__("Alternar tema")}">${this._icon("sun", "i-sun")}${this._icon("moon", "i-moon")}</button>
						<button class="vh-refresh-btn">${__("Actualizar")}</button>
						${this._podeSubmeter ? `<button class="vh-submit-btn" style="display:none">${__("Submeter Folhas")} <span class="vh-submit-count"></span></button>` : ""}
					</div>
				</div>

				<div class="vh-bar">
					<div id="vh-ctrl-data"></div>
					<div class="vh-seg" data-role="periodo">
						<button data-p="Manhã">${__("Manhã")}</button>
						<button data-p="Noite">${__("Noite")}</button>
						<button data-p="Único">${__("Único")}</button>
						<button data-p="" class="on">${__("Todos")}</button>
					</div>
					<div id="vh-ctrl-grupo"></div>
					<select class="vh-select" data-role="estado-filtro">
						<option value="">${__("Todos os Estados")}</option>
						<option value="Desfalcado">${__("Desfalque")}</option>
						<option value="Falta">${__("Falta")}</option>
						<option value="Atraso">${__("Atraso")}</option>
						<option value="Saída Antecipada">${__("Saída Antecipada")}</option>
						<option value="Suspensão">${__("Suspensão")}</option>
						<option value="Licença">${__("Licença")}</option>
						<option value="Outro">${__("Outro")}</option>
						<option value="Folga">${__("Folga")}</option>
						<option value="Presente">${__("Presente")}</option>
					</select>
					<select class="vh-select" data-role="posto-filtro">
						<option value="">${__("Todos os Postos")}</option>
					</select>
					<select class="vh-select" data-role="equipa-filtro" style="display:none">
						<option value="">${__("Todas as Equipas")}</option>
					</select>
					<div class="vh-search">
						${this._icon("search")}
						<input type="text" placeholder="${__("Procurar vigilante, mecanográfico, posto, turno ou equipa…")}" />
					</div>
				</div>

				<div class="vh-cal"></div>
				<div class="vh-sum">
					<div class="vh-pill tot vh-sum-total"><b class="num">0</b><span>${__("Escalados")}</span></div>
					<div class="vh-pill done vh-sum-done"><b class="num">0</b><span>${__("Já Registados")}</span></div>
					<div class="vh-pill bad vh-sum-faltas"><b class="num">0</b><span>${__("Faltas Hoje")}</span></div>
					<div class="vh-pill bad vh-sum-vagas"><b class="num">0</b><span>${__("Desfalque")}</span></div>
				</div>

				<div class="vh-roster"></div>
				<div class="vh-empty">${__("Nenhum vigilante ou posto corresponde à pesquisa.")}</div>
			</div>
		`).appendTo(this.page.main);

		this._c_data = frappe.ui.form.make_control({
			df: { fieldtype: "Date", fieldname: "data", onchange: () => {
				const v = this._c_data.get_value();
				if (v && v !== this.state.data) { this.state.data = v; this.refresh(); }
			} },
			parent: this.$root.find("#vh-ctrl-data"), render_input: true,
		});
		this._c_data.set_value(this.state.data);

		this._c_grupo = frappe.ui.form.make_control({
			df: { fieldtype: "Link", fieldname: "grupo_delegados", options: "Grupo De Delegados",
				placeholder: __("Todos os Grupos"),
				onchange: () => {
					const v = this._c_grupo.get_value() || null;
					if (v !== this.state.grupo_delegados) { this.state.grupo_delegados = v; this.refresh(); }
				} },
			parent: this.$root.find("#vh-ctrl-grupo"), render_input: true,
		});
	}

	_wire() {
		this.$root.find('.vh-seg[data-role="periodo"] button').on("click", (e) => {
			const $b = $(e.currentTarget);
			this.$root.find('.vh-seg[data-role="periodo"] button').removeClass("on");
			$b.addClass("on");
			this.state.periodo = $b.data("p");
			this.refresh();
		});
		this.$root.find('.vh-seg[data-role="view"] button').on("click", (e) => {
			const $b = $(e.currentTarget);
			this.$root.find('.vh-seg[data-role="view"] button').removeClass("on");
			$b.addClass("on");
			this.viewMode = $b.data("v");
			localStorage.setItem(this.VIEW_KEY, this.viewMode);
			this._render();
		});
		this.$root.find('[data-role="estado-filtro"]').on("change", (e) => {
			this.state.statusFiltro = e.target.value || null;
			this._render();
		});
		this.$root.find('[data-role="posto-filtro"]').on("change", (e) => {
			this.state.postoFiltro = e.target.value || null;
			this._render();
		});
		this.$root.find('[data-role="equipa-filtro"]').on("change", (e) => {
			this.state.equipaFiltro = e.target.value || null;
			this.$root.find(".vh-cal-eq").each((_, b) => $(b).toggleClass("on", $(b).attr("data-eq") === this.state.equipaFiltro));
			this._render();
		});
		this.$root.find(".vh-search input").on("input", frappe.utils.debounce((e) => {
			this.state.busca = e.target.value;
			this._render();
		}, 200));
		this.$root.find(".vh-refresh-btn").on("click", () => this.refresh());
		this.$root.find(".vh-theme-btn").on("click", () => this._toggle_theme());
		this.$root.find(".vh-submit-btn").on("click", () => this._submeter_folhas());
	}

	// ============================================================ SUBMIT
	// Distinct draft Ausencias sheets behind what's currently on screen —
	// each roster row already carries ja_ausencia_doc/ja_registado_estado from
	// _marcar_ja_registados (api.py), so no extra round trip is needed just to
	// know what's pending.
	_folhas_pendentes() {
		const nomes = this.rows
			.filter((r) => r.ja_ausencia_doc && r.ja_registado_estado === "Rascunho" && !r.faltas_pelo_rh)
			.map((r) => r.ja_ausencia_doc);
		return [...new Set(nomes)];
	}

	_atualizar_submit_btn() {
		const $btn = this.$root.find(".vh-submit-btn");
		if (!$btn.length) return; // hidden entirely for users without submit rights
		const pendentes = this._folhas_pendentes();
		$btn.toggle(pendentes.length > 0);
		$btn.find(".vh-submit-count").text(pendentes.length ? `(${pendentes.length})` : "");
	}

	_submeter_folhas() {
		const pendentes = this._folhas_pendentes();
		if (!pendentes.length) return;

		frappe.confirm(
			__("Submeter {0} folha(s) de ausências em rascunho ({1})? Isto fecha-as para edição — só o formulário Ausencias poderá alterá-las depois.",
				[pendentes.length, pendentes.join(", ")]),
			() => {
				frappe.call({
					method: "sigos.api.submeter_folhas_ausencias",
					args: { docs: pendentes },
					freeze: true,
					freeze_message: __("A submeter…"),
				}).then((r) => {
					const { submetidas = [], falhas = [] } = r.message || {};
					if (submetidas.length) {
						frappe.show_alert({
							message: __("{0} folha(s) submetida(s): {1}", [submetidas.length, submetidas.join(", ")]),
							indicator: "green",
						}, 6);
					}
					if (falhas.length) {
						const detalhe = falhas.map((f) => `<li><b>${frappe.utils.escape_html(f.doc)}</b> — ${frappe.utils.escape_html(f.razao)}</li>`).join("");
						frappe.msgprint({
							title: __("Algumas folhas não foram submetidas"),
							indicator: "orange",
							message: `<ul>${detalhe}</ul>`,
						});
					}
					this.refresh();
				});
			}
		);
	}

	// Calendário de Equipas strip: what each team does on the chosen date, per regime
	// (sigos.calendario_equipas.equipas_do_dia). Empty when no calendar is set up.
	_carregar_calendario() {
		frappe.xcall("sigos.calendario_equipas.equipas_do_dia", { data: this.state.data }).then((cals) => {
			const esc = frappe.utils.escape_html;
			const $c = this.$root.find(".vh-cal");
			if (!cals || !cals.length) { $c.empty().hide(); return; }
			$c.html(cals.map((c) => `<div class="vh-cal-row">
				<span class="vh-cal-reg">${esc(c.regime)}</span>
				${c.equipas.map((e) => `<button type="button" class="vh-cal-eq ${e.e_folga ? "folga" : ""} ${this.state.equipaFiltro === e.equipa ? "on" : ""}"
					data-eq="${esc(e.equipa)}" title="${__("Filtrar por esta equipa")}">
					${this._equipa_dot(e.equipa)}<b>${esc(e.equipa)}</b><span>${esc(e.turno)}</span></button>`).join("")}
			</div>`).join("")).show();
			$c.find(".vh-cal-eq").on("click", (ev) => {
				const eq = $(ev.currentTarget).attr("data-eq");
				this.state.equipaFiltro = this.state.equipaFiltro === eq ? null : eq;
				this.$root.find('[data-role="equipa-filtro"]').val(this.state.equipaFiltro || "");
				$c.find(".vh-cal-eq").each((_, b) => $(b).toggleClass("on", $(b).attr("data-eq") === this.state.equipaFiltro));
				this._render();
			});
		}).catch(() => this.$root.find(".vh-cal").empty().hide());
	}

	_populate_posto_filter() {
		const $sel = this.$root.find('[data-role="posto-filtro"]');
		if (!$sel.length) return;
		const actual = this.state.postoFiltro;
		const postos = [...new Set(this.rows.map((r) => this._posto_label(r)).filter(Boolean))].sort();
		$sel.empty().append(`<option value="">${__("Todos os Postos")}</option>`);
		postos.forEach((p) => $sel.append(`<option value="${frappe.utils.escape_html(p)}">${frappe.utils.escape_html(p)}</option>`));
		if (actual && postos.includes(actual)) $sel.val(actual);
		else if (actual) { this.state.postoFiltro = null; }
	}

	// Turno da Equipa filter — only the equipas present on the board for this
	// date/período; hidden when nobody is in a team. "Sem Equipa" when mixed.
	_populate_equipa_filter() {
		const $sel = this.$root.find('[data-role="equipa-filtro"]');
		if (!$sel.length) return;
		const actual = this.state.equipaFiltro;
		const pessoas = this.rows.filter((r) => !r._isVaga);
		const equipas = [...new Set(pessoas.map((r) => r.turno_equipa).filter(Boolean))].sort();
		const semEquipa = pessoas.some((r) => !r.turno_equipa);
		const esc = frappe.utils.escape_html;
		$sel.empty().append(`<option value="">${__("Todas as Equipas")}</option>`);
		equipas.forEach((e) => $sel.append(`<option value="${esc(e)}">${esc(e)}</option>`));
		if (equipas.length && semEquipa) $sel.append(`<option value="__sem__">${__("Sem Equipa")}</option>`);
		$sel.toggle(equipas.length > 0);
		const valido = actual && (equipas.includes(actual) || (actual === "__sem__" && semEquipa));
		if (valido) $sel.val(actual);
		else if (actual) this.state.equipaFiltro = null;
	}

	_apply_theme() {
		this.page.main.toggleClass("theme-dark", this.theme === "dark");
	}
	_toggle_theme() {
		this.theme = this.theme === "dark" ? "light" : "dark";
		localStorage.setItem(this.THEME_KEY, this.theme);
		this._apply_theme();
	}

	_icon(name, cls) {
		const paths = {
			check: '<path d="M20 6L9 17l-5-5"/>',
			chev: '<path d="M9 6l6 6-6 6"/>',
			flag: '<path d="M12 2v20M12 4h7l-1.5 4L19 12h-7"/>',
			phone: '<path d="M22 16.92v3a2 2 0 01-2.18 2 19.79 19.79 0 01-8.63-3.07 19.5 19.5 0 01-6-6 19.79 19.79 0 01-3.07-8.67A2 2 0 014.11 2h3a2 2 0 012 1.72c.127.96.362 1.903.7 2.81a2 2 0 01-.45 2.11L8.09 9.91a16 16 0 006 6l1.27-1.27a2 2 0 012.11-.45c.907.338 1.85.573 2.81.7A2 2 0 0122 16.92z"/>',
			info: '<circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/>',
			search: '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/>',
			sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
			moon: '<path d="M21 12.8A9 9 0 1111.2 3a7 7 0 009.8 9.8z"/>',
		};
		return `<svg class="${cls || ""}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">${paths[name] || ""}</svg>`;
	}

	_inject_fonts() {
		if (document.getElementById("vh-fonts")) return;
		const l = document.createElement("link");
		l.id = "vh-fonts"; l.rel = "stylesheet";
		l.href = "https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&family=Inter:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap";
		document.head.appendChild(l);
	}

	_inject_css() {
		if (document.getElementById("vh-css")) return;
		const css = `
.sigos-vhoje { background:#F4F6FA; transition:background-color .3s ease; }
.layout-main-section-wrapper:has(.sigos-vhoje), .page-body:has(.sigos-vhoje) { background:#F4F6FA; }
.sigos-vhoje.theme-dark { background:#151A24; }
.layout-main-section-wrapper:has(.sigos-vhoje.theme-dark), .page-body:has(.sigos-vhoje.theme-dark) { background:#151A24; }

.vh-root {
  --paper:#F4F6FA; --paper2:#FFFFFF; --paper3:#EEF1F6;
  --ink:#0E1726; --ink2:#5B6B82; --ink3:#93A1B5;
  --line:#E6EAF2; --line2:#D5DCE8;
  --accent:#4F46E5; --accentInk:#4338CA; --accent-soft:rgba(79,70,229,.08);
  --mark:#E8A020; --mark-soft:#FDF1DD;
  --done:#2FA56A; --done-soft:#E4F5EC;
  --falta:#C0392B; --falta-soft:#FBE7E5;
  --folga:#6B7890; --folga-soft:#EEF1F6;
  --danger:#C0392B;
  --shadow:0 1px 2px rgba(14,23,38,.04), 0 4px 14px rgba(14,23,38,.05);
  --r:14px; --r-sm:9px;
  --display:'Space Grotesk',system-ui,sans-serif; --body:'Inter',system-ui,sans-serif;
  --mono:'IBM Plex Mono',ui-monospace,Menlo,Consolas,monospace;
  max-width:100%; padding:20px 20px 80px;
  color:var(--ink); font-family:var(--body); font-size:13.5px; line-height:1.45; -webkit-font-smoothing:antialiased;
}
.sigos-vhoje.theme-dark .vh-root {
  --paper:#151A24; --paper2:#1C2230; --paper3:#242B3B;
  --ink:#EDF1F7; --ink2:#A7B3C6; --ink3:#76839A;
  --line:#2C3444; --line2:#374155;
  --accent:#7B76F0; --accentInk:#9490F5; --accent-soft:rgba(123,118,240,.14);
  --mark:#F0AD4E; --mark-soft:#3A2E14;
  --done:#3FBF7F; --done-soft:#123422;
  --falta:#E0574A; --falta-soft:#3A1917;
  --folga:#8B97AC; --folga-soft:#242B3B;
  --shadow:0 1px 2px rgba(0,0,0,.25), 0 6px 18px rgba(0,0,0,.28);
}
.sigos-vhoje .page-head, .sigos-vhoje + .page-head { display:none; }
.vh-root * { box-sizing:border-box; }
.vh-root .num { font-variant-numeric:tabular-nums; }

.vh-head { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; flex-wrap:wrap; margin-bottom:16px; }
.vh-h1 { font-family:var(--display); font-weight:600; font-size:26px; letter-spacing:-.02em; margin:0; color:var(--ink); }
.vh-sub { font-size:13px; color:var(--ink2); margin:6px 0 0; max-width:56ch; }
.vh-head-actions { display:flex; align-items:center; gap:8px; }
.vh-stamp { font-size:11px; color:var(--ink3); margin-right:4px; white-space:nowrap; }
.vh-theme-btn, .vh-refresh-btn {
  font-family:var(--body); font-weight:600; border-radius:var(--r-sm); cursor:pointer; transition:.15s;
  background:var(--paper2); border:1px solid var(--line2); color:var(--ink2); box-shadow:var(--shadow);
}
.vh-theme-btn { width:38px; height:38px; display:inline-flex; align-items:center; justify-content:center; padding:0; }
.vh-theme-btn svg { width:16px; height:16px; }
.vh-theme-btn .i-moon { display:none; }
.sigos-vhoje.theme-dark .vh-theme-btn .i-sun { display:none; }
.sigos-vhoje.theme-dark .vh-theme-btn .i-moon { display:block; }
.vh-refresh-btn, .vh-submit-btn { font-size:13px; padding:11px 16px; }
.vh-theme-btn:hover, .vh-refresh-btn:hover { border-color:var(--accent); color:var(--accent); }
.vh-submit-btn { background:var(--done); border-color:var(--done); color:#fff; }
.vh-submit-btn:hover { filter:brightness(1.08); }
.vh-submit-btn .vh-submit-count { font-family:var(--mono); opacity:.85; }

.vh-bar { background:var(--paper2); border:1px solid var(--line); border-radius:var(--r); box-shadow:var(--shadow);
  padding:14px 16px; display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin-bottom:16px; }
.vh-bar .form-group { margin-bottom:0; }
.vh-bar .control-input-wrapper { min-width:150px; }
.vh-seg { display:flex; gap:3px; background:var(--paper3); border:1px solid var(--line); border-radius:11px; padding:3px; }
.vh-seg button { font-family:var(--body); font-size:12px; font-weight:600; border:0; background:transparent; color:var(--ink2);
  padding:6px 13px; border-radius:8px; cursor:pointer; transition:.15s; }
.vh-seg button.on { background:var(--paper2); color:var(--accent); box-shadow:0 1px 3px rgba(16,23,38,.12); }
.vh-search { display:flex; align-items:center; gap:8px; background:var(--paper3); border:1px solid var(--line2);
  border-radius:var(--r-sm); padding:0 12px; height:34px; flex:1; min-width:200px; }
.vh-search svg { width:13px; height:13px; color:var(--ink3); flex:none; }
.vh-search input { border:0; background:transparent; outline:0; font-family:var(--body); font-size:12.5px; color:var(--ink); width:100%; }
.vh-select { font-family:var(--body); font-size:12.5px; font-weight:600; color:var(--ink2); background:var(--paper3);
  border:1px solid var(--line2); border-radius:var(--r-sm); padding:0 10px; height:34px; cursor:pointer; }
.vh-select:hover { border-color:var(--accent); color:var(--accent); }

.vh-sum { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:16px; }
.vh-cal { display:flex; flex-direction:column; gap:6px; margin:0 0 12px; }
.vh-cal-row { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.vh-cal-reg { font-size:11px; font-weight:700; letter-spacing:.05em; text-transform:uppercase; color:var(--ink3); min-width:44px; }
.vh-cal-eq { display:inline-flex; align-items:center; gap:7px; padding:5px 12px; border-radius:999px; border:1px solid var(--line); background:var(--paper2); color:var(--ink); font-size:12.5px; cursor:pointer; }
.vh-cal-eq b { font-weight:600; }
.vh-cal-eq span { color:var(--ink2); }
.vh-cal-eq.folga span { color:var(--ink3); font-style:italic; }
.vh-cal-eq.on { border-color:var(--accent, #4F46E5); box-shadow:0 0 0 2px rgba(79,70,229,.15); }
.vh-pill { display:flex; align-items:baseline; gap:7px; background:var(--paper2); border:1px solid var(--line);
  border-radius:999px; padding:8px 16px; box-shadow:var(--shadow); }
.vh-pill b { font-family:var(--display); font-size:17px; font-weight:600; }
.vh-pill span { font-size:10.5px; text-transform:uppercase; letter-spacing:.08em; color:var(--ink3); font-weight:600; }
.vh-pill.tot b { color:var(--ink); } .vh-pill.done b { color:var(--done); } .vh-pill.bad b { color:var(--falta); }

.vh-roster { display:flex; flex-direction:column; gap:10px; }
.vh-group { background:var(--paper2); border:1px solid var(--line); border-radius:var(--r); box-shadow:var(--shadow); overflow:hidden; }
.vh-group summary { list-style:none; cursor:pointer; padding:13px 16px; display:flex; align-items:center; gap:10px;
  font-family:var(--display); font-weight:600; font-size:14.5px; color:var(--ink); user-select:none; }
.vh-group summary::-webkit-details-marker { display:none; }
.vh-group summary svg.vh-chev { width:16px; height:16px; color:var(--ink3); transition:transform .2s ease; flex:none; }
.vh-group[open] summary svg.vh-chev { transform:rotate(90deg); }
.vh-group-aside { margin-left:auto; display:flex; align-items:center; gap:8px; }
.vh-group-n { font-family:var(--body); font-weight:600; font-size:11.5px; color:var(--ink3); background:var(--paper3); border-radius:999px; padding:2px 9px; }
.vh-group-cov { font-family:var(--body); font-weight:700; font-size:11px; border-radius:999px; padding:2px 9px; }
.vh-group-cov.critical { color:var(--falta); background:var(--falta-soft); }
.vh-rows { border-top:1px solid var(--line); }

.vh-row { border-bottom:1px solid var(--line); }
.vh-row:last-child { border-bottom:0; }
.vh-rowhead { display:flex; align-items:flex-start; gap:12px; padding:11px 16px; cursor:pointer; transition:background .12s; }
.vh-rowhead:hover { background:var(--paper3); }
.vh-rowhead:focus-visible { outline:2px solid var(--accent); outline-offset:-2px; }
.vh-ring { width:9px; height:9px; border-radius:50%; flex:none; margin-top:6px; background:var(--paper3); border:2px solid var(--line2); box-shadow:0 0 0 3px var(--paper2); }
.vh-row[data-status="Desfalcado"] .vh-ring { background:var(--falta); border-color:var(--falta); }
.vh-row[data-status="Falta"] .vh-ring, .vh-row[data-status="Suspensão"] .vh-ring { background:var(--falta); border-color:var(--falta); }
.vh-row[data-status="Atraso"] .vh-ring, .vh-row[data-status="Saída Antecipada"] .vh-ring, .vh-row[data-status="Outro"] .vh-ring { background:var(--mark); border-color:var(--mark); }
.vh-row[data-status="Licença"] .vh-ring { background:var(--accentInk); border-color:var(--accentInk); }
.vh-row[data-status="Folga"] .vh-ring { background:var(--folga); border-color:var(--folga); }

.vh-info { flex:1; min-width:0; }
.vh-idline { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.vh-name { font-weight:600; font-size:13.5px; color:var(--ink); }
.vh-mec { font-family:var(--mono); font-size:11px; color:var(--ink3); font-weight:500; }
.vh-cat { font-size:10px; font-weight:700; text-transform:uppercase; letter-spacing:.04em; color:var(--ink2);
  background:var(--paper3); border:1px solid var(--line2); border-radius:5px; padding:1.5px 6px; }
.vh-meta { font-size:11.5px; color:var(--ink2); margin-top:3px; display:flex; align-items:center; flex-wrap:wrap; }
.vh-meta b { color:var(--ink2); font-weight:600; }
.vh-meta .dot { color:var(--ink3); margin:0 5px; }
.vh-folga-lbl { color:var(--folga); font-weight:700; font-style:italic; }
.vh-flag { display:inline-flex; align-items:center; gap:4px; background:var(--mark-soft); color:var(--mark); font-size:10.5px; font-weight:700; padding:2px 8px 2px 6px; border-radius:999px; }
.vh-flag svg { width:10px; height:10px; }
.vh-flag-cobertura { background:var(--accent-soft); color:var(--accentInk); }
.vh-accao-chip { font-size:11px; color:var(--ink2); margin-top:3px; }
.vh-accao-chip b { color:var(--ink); font-weight:700; }

.vh-right { display:flex; align-items:center; gap:12px; flex:none; }
.vh-call { display:inline-flex; align-items:center; gap:6px; background:var(--paper3); border:1px solid var(--line2);
  color:var(--ink2); border-radius:999px; padding:5px 11px 5px 9px; font-family:var(--mono); font-size:11.5px; font-weight:600;
  text-decoration:none; transition:.15s; }
.vh-call:hover { background:var(--done-soft); border-color:var(--done); color:var(--done); }
.vh-call svg { width:12px; height:12px; flex:none; }
.vh-status { display:flex; align-items:center; gap:8px; }
.vh-status-txt { font-size:12px; font-weight:600; color:var(--ink3); }
.vh-row[data-status="Desfalcado"] .vh-status-txt { color:var(--falta); font-weight:700; }
.vh-row[data-status="Falta"] .vh-status-txt, .vh-row[data-status="Suspensão"] .vh-status-txt { color:var(--falta); }
.vh-row[data-status="Atraso"] .vh-status-txt, .vh-row[data-status="Saída Antecipada"] .vh-status-txt, .vh-row[data-status="Outro"] .vh-status-txt { color:var(--mark); }
.vh-row[data-status="Licença"] .vh-status-txt { color:var(--accentInk); }
.vh-row[data-status="Folga"] .vh-status-txt { color:var(--folga); font-style:italic; }
.vh-check svg { width:15px; height:15px; color:var(--done); }
.vh-rowchev svg { width:14px; height:14px; color:var(--ink3); transition:transform .2s ease; }
.vh-row[data-open="true"] .vh-rowchev svg { transform:rotate(90deg); color:var(--accent); }
.vh-row[data-open="true"] .vh-panel { display:block; }
.vh-panel { display:none; }

/* Desfalque — vacated posto/turno/regime slot, no vigilante attached. Not
   interactive (no click, no chevron, no call button), so it gets its own
   non-hover header and a dashed left edge instead of the usual solid ring. */
.vh-row-vaga { background:var(--falta-soft); }
.vh-rowhead-vaga { cursor:default; }
.vh-rowhead-vaga:hover { background:transparent; }
.vh-vaga-lbl { color:var(--falta); font-weight:700; text-transform:uppercase; font-size:11.5px; letter-spacing:.04em; }

/* ---- Table view ---------------------------------------------------------
   Scoped under .sigos-vhoje throughout: Frappe's own desk CSS carries table/
   th/td rules that otherwise out-specificity plain .vh-tbl-* class selectors
   and flatten this back to a bare default-looking table. */
.sigos-vhoje .vh-tbl-scroll { overflow-x:auto; border-radius:var(--r); box-shadow:var(--shadow); }
.sigos-vhoje .vh-tbl { width:100%; min-width:820px; border-collapse:separate; border-spacing:0;
  background:var(--paper2); border:1px solid var(--line); border-radius:var(--r); overflow:hidden; }
.sigos-vhoje .vh-tbl thead th {
  position:sticky; top:0; z-index:1; text-align:left; font-size:10.5px; text-transform:uppercase; letter-spacing:.07em;
  font-weight:700; color:var(--ink2); padding:12px 14px; border-bottom:2px solid var(--line2); background:var(--paper3);
  white-space:nowrap;
}
.sigos-vhoje .vh-tbl-sortable { cursor:pointer; user-select:none; transition:color .13s, background .13s; }
.sigos-vhoje .vh-tbl-sortable:hover { color:var(--accent); background:var(--line); }
.sigos-vhoje .vh-tbl-sortable.active { color:var(--accent); background:var(--accent-soft); }
.sigos-vhoje .vh-tbl-sort-ico { display:inline-block; width:11px; font-size:9px; margin-left:4px; color:var(--ink3); opacity:.6; }
.sigos-vhoje .vh-tbl-sortable.active .vh-tbl-sort-ico { color:var(--accent); opacity:1; font-size:10px; }
.sigos-vhoje .vh-tbl-row td { padding:11px 14px; border-top:1px solid var(--line); font-size:12.5px; color:var(--ink); vertical-align:middle; white-space:nowrap; }
.sigos-vhoje .vh-tbl-row.vh-tbl-alt td { background:var(--paper3); }
.sigos-vhoje .vh-tbl-row:hover td { background:var(--accent-soft); }
.sigos-vhoje .vh-tbl-row td.mono { font-family:var(--mono); font-size:11.5px; color:var(--ink3); }
.sigos-vhoje .vh-tbl-name { font-weight:600; }
.sigos-vhoje .vh-tbl-name-link { cursor:pointer; }
.sigos-vhoje .vh-tbl-name-link:hover { color:var(--accent); text-decoration:underline; }
.sigos-vhoje .vh-tbl-stripe { box-shadow:inset 3px 0 0 var(--pc, transparent); }
.sigos-vhoje .vh-tbl-posto-dot { display:inline-block; width:8px; height:8px; border-radius:50%; background:var(--pc, var(--ink3)); margin-right:7px; vertical-align:1px; }
.sigos-vhoje .vh-eq-dot { display:inline-block; width:8px; height:8px; border-radius:50%; background:var(--ec, var(--ink3)); margin-right:6px; vertical-align:1px; box-shadow:0 0 0 2px var(--paper2); }
.sigos-vhoje .vh-tbl-lic { display:inline-flex; vertical-align:-2px; margin-right:6px; color:var(--mark); }
.sigos-vhoje .vh-tbl-lic svg { width:12px; height:12px; }
.sigos-vhoje .vh-tbl-cobertura-tag { display:inline-block; margin-left:6px; padding:1px 7px; border-radius:999px;
  font-size:10px; font-weight:700; background:var(--accent-soft); color:var(--accentInk); vertical-align:1px; }
.sigos-vhoje .vh-tbl-accao { color:var(--ink2); font-size:11.5px; }
.sigos-vhoje .vh-tbl-accao b { color:var(--ink); font-weight:700; }
.sigos-vhoje .vh-tbl-tel { font-family:var(--mono); font-size:11.5px; color:var(--ink2); text-decoration:none; }
.sigos-vhoje .vh-tbl-tel:hover { color:var(--accent); text-decoration:underline; }
.sigos-vhoje .vh-tbl-row-vaga td, .sigos-vhoje .vh-tbl-row-vaga.vh-tbl-alt td { background:var(--falta-soft); }
.sigos-vhoje .vh-tbl-row[data-status="Desfalcado"] .vh-status-txt { color:var(--falta); font-weight:700; }
.sigos-vhoje .vh-tbl-row[data-status="Falta"] .vh-status-txt, .sigos-vhoje .vh-tbl-row[data-status="Suspensão"] .vh-status-txt { color:var(--falta); font-weight:700; }
.sigos-vhoje .vh-tbl-row[data-status="Atraso"] .vh-status-txt, .sigos-vhoje .vh-tbl-row[data-status="Saída Antecipada"] .vh-status-txt, .sigos-vhoje .vh-tbl-row[data-status="Outro"] .vh-status-txt { color:var(--mark); font-weight:700; }
.sigos-vhoje .vh-tbl-row[data-status="Licença"] .vh-status-txt { color:var(--accentInk); font-weight:700; }
.sigos-vhoje .vh-tbl-row[data-status="Folga"] .vh-status-txt, .sigos-vhoje .vh-tbl-row[data-status="Folga"] .vh-folga-lbl { color:var(--folga); font-style:italic; }
.sigos-vhoje .vh-tbl-menu-cell { width:1%; text-align:right; }
.sigos-vhoje .vh-tbl-menu-btn {
  font-family:var(--body); font-size:15px; font-weight:700; line-height:1; color:var(--ink2);
  background:var(--paper3); border:1px solid var(--line2); border-radius:var(--r-sm); width:30px; height:26px;
  cursor:pointer; transition:.13s;
}
.sigos-vhoje .vh-tbl-menu-btn:hover { background:var(--accent); border-color:var(--accent); color:#fff; }

/* Custom row-actions menu — position:fixed + appended to document.body, so a
   table cell's overflow can never clip it (same reasoning as the mark dialog's
   Link dropdown fix). Own token copy since it mounts outside .vh-root. */
.vh-menu {
  --paper2:#FFFFFF; --paper3:#EEF1F6; --ink:#0E1726; --ink2:#5B6B82; --line:#E6EAF2; --line2:#D5DCE8;
  --accent:#4F46E5; --falta:#C0392B; --r-sm:9px;
  --display:'Space Grotesk',system-ui,sans-serif; --body:'Inter',system-ui,sans-serif;
  /* position:fixed from the start — without it the element measures as a
     static full-width block the instant it's appended to <body>, which was
     the actual bug: outerWidth() returned ~page-width instead of the menu's
     real ~190px, so "right-align to button" computed a deeply negative left
     and got clamped all the way to the screen's left edge every time. */
  position:fixed; top:-9999px; left:-9999px;
  z-index:1071; width:max-content; min-width:190px; max-width:260px;
  background:var(--paper2); border:1px solid var(--line); border-radius:var(--r-sm);
  box-shadow:0 8px 24px rgba(14,23,38,.18); padding:6px; display:flex; flex-direction:column; gap:1px;
}
.vh-menu.theme-dark {
  --paper2:#1C2230; --paper3:#242B3B; --ink:#EDF1F7; --ink2:#A7B3C6; --line:#2C3444; --line2:#374155;
  --accent:#7B76F0; --falta:#E0574A;
}
.vh-menu-item { font-family:var(--body); font-size:12.5px; font-weight:600; color:var(--ink); background:transparent;
  border:0; border-radius:6px; padding:8px 10px; text-align:left; cursor:pointer; text-decoration:none; display:block; }
.vh-menu-item:hover { background:var(--paper3); color:var(--accent); }
.vh-menu-item.disabled { color:var(--ink2); cursor:default; }
.vh-menu-item.disabled:hover { background:transparent; color:var(--ink2); }
.vh-menu-item .soon { font-size:9px; text-transform:uppercase; letter-spacing:.05em; background:var(--paper3); border-radius:999px; padding:1px 6px; margin-left:4px; }

.vh-panel-in { padding:2px 16px 18px 37px; display:flex; flex-direction:column; gap:14px; }
.vh-profile { display:grid; grid-template-columns:repeat(3,1fr); gap:14px; background:var(--paper3); border:1px solid var(--line); border-radius:var(--r-sm); padding:12px 14px; }
.vh-pf-lbl { font-size:9.5px; text-transform:uppercase; letter-spacing:.07em; color:var(--ink3); font-weight:700; display:block; margin-bottom:3px; }
.vh-pf-val { font-size:12.5px; color:var(--ink); font-weight:500; }
.vh-pf-val.mono { font-family:var(--mono); }
.vh-pf-val a { color:var(--ink); text-decoration:none; }
.vh-pf-val a:hover { color:var(--accent); text-decoration:underline; }

.vh-actions { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
.vh-actbtn { font-family:var(--body); font-size:12.5px; font-weight:700; border-radius:999px; padding:8px 16px; cursor:pointer; transition:.15s; display:inline-flex; align-items:center; gap:7px; }
.vh-actbtn.primary { background:var(--mark); border:1px solid var(--mark); color:#3a2c05; }
.vh-actbtn.primary:hover { filter:brightness(1.05); }
.vh-actbtn.primary.on { background:var(--ink); border-color:var(--ink); color:var(--paper2); }
.vh-actbtn.ghost { background:transparent; border:1px dashed var(--line2); color:var(--ink3); cursor:default; }
.vh-actbtn.ghost .soon { font-size:9px; text-transform:uppercase; letter-spacing:.05em; background:var(--paper3); border-radius:999px; padding:1px 6px; }
/* Compact table-cell counterpart of .vh-actbtn.primary — same accent, tighter fit. */
.vh-tbl-fill-btn { font-family:var(--body); font-size:11px; font-weight:700; border-radius:999px;
  padding:4px 12px; cursor:pointer; background:var(--mark); border:1px solid var(--mark); color:#3a2c05; }
.vh-tbl-fill-btn:hover { filter:brightness(1.05); }
.vh-folga-note { display:inline-flex; align-items:center; gap:7px; font-size:12px; font-weight:600; color:var(--folga);
  background:var(--folga-soft); border:1px solid var(--line2); border-radius:999px; padding:7px 14px 7px 12px; }
.vh-folga-note svg { width:14px; height:14px; flex:none; }
/* Desfalque origin note (usually a Rotatividade) — informational, not alarming
   like the Desfalque label itself already is, so muted ink rather than --falta. */
.vh-vaga-note { display:inline-flex; align-items:center; gap:6px; font-size:11.5px; font-weight:600; color:var(--ink3);
  margin-top:4px; }
.vh-vaga-note svg { width:13px; height:13px; flex:none; }

/* Mark dialog body — a Dialog mounts at document.body, outside .vh-root, so the
   design tokens are redefined here rather than inherited. .theme-dark is added
   to this element directly (mirrors the page's own toggle, not a CSS media query). */
.vh-dialog-body {
  --paper:#F4F6FA; --paper2:#FFFFFF; --paper3:#EEF1F6;
  --ink:#0E1726; --ink2:#5B6B82; --ink3:#93A1B5;
  --line:#E6EAF2; --line2:#D5DCE8;
  --accent:#4F46E5; --accentInk:#4338CA;
  --mark:#E8A020; --falta:#C0392B; --folga:#6B7890; --done:#2FA56A; --done-soft:#E4F5EC;
  --r-sm:9px;
  --display:'Space Grotesk',system-ui,sans-serif; --body:'Inter',system-ui,sans-serif;
  --mono:'IBM Plex Mono',ui-monospace,Menlo,Consolas,monospace;
  font-family:var(--body); display:flex; flex-direction:column; gap:14px; padding:2px 2px 6px;
}
.vh-dialog-body.theme-dark {
  --paper:#151A24; --paper2:#1C2230; --paper3:#242B3B;
  --ink:#EDF1F7; --ink2:#A7B3C6; --ink3:#76839A;
  --line:#2C3444; --line2:#374155;
  --accent:#7B76F0; --accentInk:#9490F5;
  --mark:#F0AD4E; --falta:#E0574A; --folga:#8B97AC; --done:#3FBF7F; --done-soft:#123422;
}
/* Link-field dropdowns (awesomplete) are position:absolute and get clipped by
   Frappe's own .modal-body { overflow-y:auto } once a field sits near the bottom
   of a tall dialog — the options render but the lower portion is cut off/unclickable.
   The outer .modal already scrolls the whole dialog when it doesn't fit the
   viewport, so let modal-body size to its content instead of double-scrolling and
   clipping the dropdown out of view. */
.modal:has(.vh-dialog-body) .modal-body { overflow: visible; max-height: none; }
.modal:has(.vh-dialog-body) .awesomplete ul { z-index: 1071; }
.vh-dg-guard { display:flex; align-items:center; gap:12px; padding:12px 14px; background:var(--paper3);
  border:1px solid var(--line); border-radius:var(--r-sm); }
.vh-dg-ava { width:38px; height:38px; border-radius:50%; flex:none; display:flex; align-items:center; justify-content:center;
  color:#fff; font-family:var(--display); font-weight:600; font-size:14px; }
.vh-dg-guard-txt { display:flex; flex-direction:column; gap:2px; min-width:0; }
.vh-dg-name { font-family:var(--display); font-weight:600; font-size:15px; color:var(--ink); }
.vh-dg-meta { font-size:11.5px; color:var(--ink2); }
.vh-dg-submitted-badge { margin-left:auto; display:inline-flex; align-items:center; gap:5px; font-size:11px; font-weight:700;
  color:var(--done); background:var(--done-soft); border-radius:999px; padding:5px 12px; flex:none; }
.vh-dg-submitted-badge svg { width:12px; height:12px; }
.vh-field-lbl { font-size:10.5px; text-transform:uppercase; letter-spacing:.07em; color:var(--ink3); font-weight:700; margin-bottom:6px; display:block; }
.vh-pillrow { display:flex; gap:6px; flex-wrap:wrap; }
.vh-optbtn { font-family:var(--body); font-size:12px; font-weight:600; color:var(--ink2); background:var(--paper3);
  border:1px solid var(--line2); border-radius:999px; padding:6px 13px; cursor:pointer; transition:.13s; }
.vh-optbtn:hover { border-color:var(--accent); color:var(--accent); }
.vh-optbtn.on { background:var(--ink); color:var(--paper2); border-color:var(--ink); }
.vh-optbtn[data-tipo="Falta"].on { background:var(--falta); border-color:var(--falta); }
.vh-optbtn[data-tipo="Atraso"].on, .vh-optbtn[data-tipo="Saída Antecipada"].on { background:var(--mark); border-color:var(--mark); color:#3a2c05; }
.vh-optbtn[data-tipo="Licença"].on { background:var(--accentInk); border-color:var(--accentInk); }
.vh-optbtn.sm { padding:5px 11px; font-size:11.5px; }
.vh-2col { display:grid; grid-template-columns:1fr 1fr; gap:12px; }
.vh-sub-row, .vh-actor-row { display:none; }
.vh-sub-row.show, .vh-actor-row.show { display:block; animation:vh-dg-fade .15s ease both; }
@keyframes vh-dg-fade { from{ opacity:0; transform:translateY(-3px);} to{ opacity:1; transform:none;} }
.vh-dg-err { color:var(--falta); font-size:12px; font-weight:600; min-height:1em; }
@media (max-width:600px) { .vh-2col { grid-template-columns:1fr; } }

.vh-empty { display:none; padding:34px 16px; text-align:center; color:var(--ink3); font-size:12.5px; background:var(--paper2);
  border:1px solid var(--line); border-radius:var(--r); }
.vh-empty.show { display:block; }

@media (max-width:640px) {
  .vh-profile { grid-template-columns:1fr; }
  .vh-bar { flex-direction:column; align-items:stretch; }
  .vh-rowhead { flex-wrap:wrap; }
}
@media (prefers-reduced-motion: reduce) {
  .sigos-vhoje, .vh-ring, .vh-rowchev svg, .vh-group summary svg.vh-chev { transition:none !important; animation:none !important; }
}
`;
		const style = document.createElement("style");
		style.id = "vh-css";
		style.textContent = css;
		document.head.appendChild(style);
	}
};
