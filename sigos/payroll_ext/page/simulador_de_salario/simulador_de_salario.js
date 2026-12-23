// SIGOS - Simulador de Salário: a salary for anyone (any name, no real employee),
// for negotiation — gross → net, or net → gross. Same rules as the payroll: the chosen
// Salary Structure's formulas (INSS, IRPS, Sindicato…), the platform's subsídios and
// their INSS/IRPS exemptions. Nothing is saved. Backend: sigos.payroll_ext.simulador.
frappe.provide("sigos");

frappe.pages["simulador-de-salario"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper, title: __("Simulador de Salário"), single_column: true,
	});
	wrapper.simulador = new sigos.SimuladorDeSalario(page);
};

sigos.SimuladorDeSalario = class SimuladorDeSalario {
	constructor(page) {
		this.page = page;
		this.API = "sigos.payroll_ext.simulador.";
		this.modo = "bruto";
		this.subsidios = [];   // [{componente, valor}]
		this.descontos = [];   // [{descricao, valor}]
		this.remover = new Set();
		this.res = null;
		this.pedido = 0;
		this._css();
		frappe.xcall(this.API + "opcoes").then((o) => { this.op = o; this._montar(); });
	}

	_montar() {
		const o = this.op;
		this.$r = $(`<div class="sds">
			<div class="sds-aviso">${__("Simulação livre — não precisa de um funcionário real. Usa as fórmulas da estrutura salarial escolhida (INSS, IRPS, Sindicato…) para um mês completo, sem faltas. Nada é gravado.")}</div>
			<div class="sds-grid">
				<div class="sds-form">
					<div class="sds-seg">
						<button type="button" data-modo="bruto">${__("Do bruto para o líquido")}</button>
						<button type="button" data-modo="liquido">${__("Do líquido para o bruto")}</button>
					</div>
					<div data-c="nome"></div>
					<div class="sds-2"><div data-c="estrutura"></div><div data-c="regime"></div></div>
					<div data-c="base"></div>
					<div data-c="liquido"></div>
					<h6>${__("Subsídios")}</h6>
					<div data-z="subsidios"></div>
					<button type="button" class="btn btn-default btn-xs" data-a="mais-sub">+ ${__("Subsídio")}</button>
					<h6>${__("Descontos da estrutura")}</h6>
					<div data-z="desc-est" class="sds-chk"><small class="text-muted">${__("Aparecem depois do primeiro cálculo.")}</small></div>
					<h6>${__("Outros descontos")}</h6>
					<div data-z="descontos"></div>
					<button type="button" class="btn btn-default btn-xs" data-a="mais-desc">+ ${__("Desconto")}</button>
				</div>
				<div class="sds-res" data-z="res"><div class="sds-msg">${__("Indique o salário base.")}</div></div>
			</div>
		</div>`).appendTo(this.page.main);

		const mk = (k, df) => {
			const c = frappe.ui.form.make_control({ df: { fieldname: k, ...df, change: () => this._agendar() },
				parent: this.$r.find(`[data-c="${k}"]`), render_input: true });
			return c;
		};
		this.c = {
			nome: mk("nome", { fieldtype: "Data", label: __("Nome"), description: __("Qualquer nome — só aparece na impressão.") }),
			estrutura: mk("estrutura", { fieldtype: "Select", label: __("Estrutura Salarial"), options: o.estruturas.join("\n") }),
			regime: mk("regime", { fieldtype: "Select", label: __("Regime INSS"), options: o.regimes_inss.join("\n") }),
			base: mk("base", { fieldtype: "Currency", label: __("Salário base") }),
			liquido: mk("liquido", { fieldtype: "Currency", label: __("Líquido pretendido"),
				description: __("Calcula o salário base (e o bruto) necessário para o funcionário receber este valor.") }),
		};
		this.c.estrutura.set_value(o.padrao || "");
		this.c.regime.set_value("Normal");

		this.$r.on("click", "[data-modo]", (e) => { this.modo = $(e.currentTarget).attr("data-modo"); this._modo(); this._agendar(); });
		this.$r.on("click", '[data-a="mais-sub"]', () => { this.subsidios.push({ componente: "", valor: 0 }); this._linhas(); });
		this.$r.on("click", '[data-a="mais-desc"]', () => { this.descontos.push({ descricao: "", valor: 0 }); this._linhas(); });
		this.$r.on("click", "[data-tirar]", (e) => {
			const [lista, i] = $(e.currentTarget).attr("data-tirar").split(":");
			this[lista].splice(+i, 1);
			this._linhas();
			this._agendar();
		});
		this.$r.on("change", "[data-rem]", (e) => {
			const c = $(e.currentTarget).attr("data-rem");
			if (e.target.checked) this.remover.delete(c); else this.remover.add(c);
			this._agendar();
		});
		this.page.set_primary_action(__("Imprimir"), () => this._imprimir(), "printer");
		this._modo();
		this._linhas();
	}

	_modo() {
		this.$r.find("[data-modo]").each((_, b) => $(b).toggleClass("on", $(b).attr("data-modo") === this.modo));
		this.$r.find('[data-c="base"]').toggle(this.modo === "bruto");
		this.$r.find('[data-c="liquido"]').toggle(this.modo === "liquido");
	}

	// Subsídio rows (platform earning components) and extra deduction rows (free text).
	_linhas() {
		const $s = this._zona("subsidios").empty();
		this.subsidios.forEach((s, i) => {
			const $l = $(`<div class="sds-linha"><div data-p="c"></div><div data-p="v"></div>
				<button type="button" class="btn btn-xs btn-default" data-tirar="subsidios:${i}" aria-label="${__("Remover")}">×</button></div>`).appendTo($s);
			const info = (n) => {
				const c = this.op.subsidios.find((x) => x.name === n);
				return c && (c.nao_inss || c.nao_irps)
					? [c.nao_inss && __("não sujeito a INSS"), c.nao_irps && __("não sujeito a IRPS")].filter(Boolean).join(" · ") : "";
			};
			const comp = frappe.ui.form.make_control({
				df: { fieldtype: "Link", options: "Salary Component", placeholder: __("Subsídio…"),
					get_query: () => ({ filters: { type: "Earning" } }),
					change: () => { s.componente = comp.get_value(); $l.find("small").text(info(s.componente)); this._agendar(); } },
				parent: $l.find('[data-p="c"]'), render_input: true, only_input: true,
			});
			const val = frappe.ui.form.make_control({
				df: { fieldtype: "Currency", placeholder: __("Valor"), change: () => { s.valor = flt(val.get_value()); this._agendar(); } },
				parent: $l.find('[data-p="v"]'), render_input: true, only_input: true,
			});
			comp.set_value(s.componente); val.set_value(s.valor || "");
			$l.find('[data-p="c"]').append(`<small class="text-muted">${info(s.componente)}</small>`);
		});
		const $d = this._zona("descontos").empty();
		this.descontos.forEach((s, i) => {
			const $l = $(`<div class="sds-linha"><div data-p="c"></div><div data-p="v"></div>
				<button type="button" class="btn btn-xs btn-default" data-tirar="descontos:${i}" aria-label="${__("Remover")}">×</button></div>`).appendTo($d);
			const desc = frappe.ui.form.make_control({
				df: { fieldtype: "Data", placeholder: __("Descrição (ex.: Empréstimo)"), change: () => { s.descricao = desc.get_value(); this._agendar(); } },
				parent: $l.find('[data-p="c"]'), render_input: true, only_input: true,
			});
			const val = frappe.ui.form.make_control({
				df: { fieldtype: "Currency", placeholder: __("Valor"), change: () => { s.valor = flt(val.get_value()); this._agendar(); } },
				parent: $l.find('[data-p="v"]'), render_input: true, only_input: true,
			});
			desc.set_value(s.descricao); val.set_value(s.valor || "");
		});
	}

	// ─── Calculation ─────────────────────────────────────────────────────────────

	_agendar() {
		clearTimeout(this._t);
		this._t = setTimeout(() => this.calcular(), 350);
	}

	async calcular() {
		const base = flt(this.c.base.get_value()), liquido = flt(this.c.liquido.get_value());
		if (this.modo === "bruto" ? !base : !liquido) {
			this._zona("res").html(`<div class="sds-msg">${this.modo === "bruto" ? __("Indique o salário base.") : __("Indique o líquido pretendido.")}</div>`);
			this.res = null;
			return;
		}
		const pedido = ++this.pedido;
		let r;
		try {
			r = await frappe.xcall(this.API + "calcular", { dados: {
				estrutura: this.c.estrutura.get_value(), modo: this.modo, base, liquido,
				regime_inss: this.c.regime.get_value(),
				subsidios: this.subsidios.filter((s) => s.componente && s.valor),
				descontos: this.descontos.filter((s) => s.valor),
				remover: [...this.remover],
			} });
		} catch (e) {
			return; // the server already showed why
		}
		if (pedido !== this.pedido) return; // a newer change is on its way
		this.res = r;
		this._desc_estrutura(r);
		this._resultado(r);
	}

	// Structure deductions as checkboxes — untick to leave one out (e.g. Sindicato).
	_desc_estrutura(r) {
		this._zona("desc-est").html((r.descontos_estrutura || []).map((c) => `<label>
			<input type="checkbox" data-rem="${this._esc(c)}" ${this.remover.has(c) ? "" : "checked"}> ${this._esc(c)}</label>`).join("")
			|| `<small class="text-muted">${__("A estrutura não tem descontos.")}</small>`);
	}

	_resultado(r) {
		const esc = this._esc, fmt = this._fmt;
		const col = (t, ls, total) => `<div><h5>${t}</h5><table>${(ls || []).map((l) => `<tr>
				<td>${esc(l.componente)}${l.origem !== __("Estrutura") ? `<small>${esc(l.origem)}</small>` : ""}${l.informativo ? `<small>${__("informativo — não soma")}</small>` : ""}</td>
				<td class="n">${fmt(l.valor)}</td></tr>`).join("")}<tr class="t"><td>${__("Total")}</td><td class="n">${fmt(total)}</td></tr></table></div>`;
		const nome = this.c.nome.get_value();
		const destaque = r.modo === "liquido" ? `<div class="sds-alvo">
				<div><span>${__("Salário base necessário")}</span><b>${fmt(r.base)}</b></div>
				<div><span>${__("Bruto (base + subsídios)")}</span><b>${fmt(r.bruto)}</b></div>
				<div><span>${__("Líquido pretendido")}</span><b>${fmt(r.alvo)}</b></div>
			</div>` : "";
		this._zona("res").html(`
			${nome ? `<h4 class="sds-nome">${esc(nome)}</h4>` : ""}
			${(r.avisos || []).map((a) => `<div class="sds-aviso">${a}</div>`).join("")}
			${destaque}
			<div class="sds-cols">${col(__("Rendimentos"), r.rendimentos, r.bruto)}${col(__("Descontos"), r.descontos, r.total_descontos)}</div>
			<div class="sds-liq"><span>${__("Líquido a receber")}</span><b>${fmt(r.liquido)}</b></div>
			<div class="sds-sub">${__("Estrutura")}: ${esc(r.estrutura)} · ${__("Base INSS")}: ${fmt(r.base_inss)} · ${__("Base IRPS")}: ${fmt(r.base_irps)}
				${r.removidos.length ? ` · ${__("Sem")}: ${r.removidos.map(esc).join(", ")}` : ""}</div>`);
	}

	_imprimir() {
		if (!this.res) { frappe.msgprint(__("Faça primeiro um cálculo.")); return; }
		const w = window.open("", "_blank");
		if (!w) { frappe.msgprint(__("O browser bloqueou a janela de impressão.")); return; }
		w.document.write(`<html><head><title>${__("Simulação de Salário")}</title>
			<style>${$("#sds-css").text()} body { font-family: sans-serif; padding: 24px; }</style></head>
			<body class="sds"><h3>${__("Simulação de Salário")}</h3>
			<p>${frappe.datetime.str_to_user(frappe.datetime.get_today())} — ${__("simulação, não é um recibo.")}</p>
			${this._zona("res").html()}</body></html>`);
		w.document.close();
		w.focus();
		w.print();
	}

	// ─── Helpers ─────────────────────────────────────────────────────────────────

	_zona(z) { return this.$r.find(`[data-z="${z}"]`); }
	_esc(v) { return frappe.utils.escape_html(v == null ? "" : String(v)); }
	_fmt(v) { return format_currency(v || 0); }

	_css() {
		if (document.getElementById("sds-css")) return;
		$(`<style id="sds-css">
			.sds { font-size: 13px; padding: 12px 4px 60px; }
			.sds-aviso { background: var(--bg-yellow, #fff6dd); border-radius: 8px; padding: 9px 12px; margin-bottom: 12px; }
			.sds-grid { display: grid; grid-template-columns: minmax(280px, 380px) 1fr; gap: 24px; align-items: start; }
			.sds-form h6 { margin: 16px 0 6px; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; color: var(--text-muted); }
			.sds-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
			.sds-seg { display: flex; margin-bottom: 12px; }
			.sds-seg button { flex: 1; border: 1px solid var(--border-color); background: var(--card-bg, #fff); padding: 6px 8px; font-size: 12px; }
			.sds-seg button:first-child { border-radius: 6px 0 0 6px; }
			.sds-seg button:last-child { border-radius: 0 6px 6px 0; margin-left: -1px; }
			.sds-seg button.on { background: var(--primary, #2490ef); border-color: var(--primary, #2490ef); color: #fff; }
			.sds-linha { display: grid; grid-template-columns: 1fr 120px auto; gap: 6px; align-items: start; margin-bottom: 6px; }
			.sds-linha small { display: block; margin-top: 2px; }
			.sds-chk label { display: block; font-weight: normal; margin: 2px 0; }
			.sds-res { border: 1px solid var(--border-color); border-radius: 8px; padding: 16px; }
			.sds-nome { margin: 0 0 10px; }
			.sds-msg { text-align: center; color: var(--text-muted); padding: 36px 12px; }
			.sds-alvo { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin-bottom: 14px; }
			.sds-alvo div { border: 1px solid var(--border-color); border-radius: 8px; padding: 10px 12px; }
			.sds-alvo div:first-child { border-color: var(--primary, #2490ef); }
			.sds-alvo span { display: block; font-size: 12px; color: var(--text-muted); }
			.sds-alvo b { font-size: 18px; font-variant-numeric: tabular-nums; }
			.sds-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
			.sds table { width: 100%; border-collapse: collapse; }
			.sds td { padding: 7px 8px; border-bottom: 1px solid var(--border-color, #eee); vertical-align: top; }
			.sds td small { display: block; color: var(--text-muted, #777); }
			.sds .t td { font-weight: 700; border-bottom: 0; }
			.sds .n { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
			.sds-liq { display: flex; justify-content: space-between; background: var(--bg-green, #e4f5e9);
				border-radius: 8px; padding: 10px 12px; margin-top: 12px; }
			.sds-liq b { font-size: 16px; }
			.sds-sub { color: var(--text-muted, #777); margin-top: 10px; }
			@media (max-width: 900px) { .sds-grid, .sds-cols, .sds-alvo { grid-template-columns: 1fr; } }
		</style>`).appendTo(document.head);
	}
};
