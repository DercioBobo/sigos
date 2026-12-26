// SIGOS - Controlo da Folha: for a payroll period, where each employee stands
// (Submetido / Rascunho / Negativo / Sem recibo / Congelado / Sem SSA) and duplicated
// slips. Read-only and fast — nothing
// is simulated (that's "Simulação de Salários"). Backend: sigos.payroll_ext.controlo_folha.
frappe.provide("sigos");

frappe.pages["controlo-da-folha"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper, title: __("Controlo da Folha"), single_column: true,
	});
	wrapper.controlo = new sigos.ControloDaFolha(page);
};

sigos.ControloDaFolha = class ControloDaFolha {
	constructor(page) {
		this.page = page;
		this.API = "sigos.payroll_ext.controlo_folha.";
		this.rows = [];
		this.filtro = null; // estado card clicked, or "duplicado"
		this.proc = "";     // "" all · "sim" processed (submitted) · "nao" not processed
		this.busca = "";
		this.ESTADOS = {
			"Submetido": { cor: "verde", dica: __("Recibo submetido — processado.") },
			"Rascunho": { cor: "azul", dica: __("Recibo criado mas ainda não submetido.") },
			"Negativo": { cor: "vermelho", dica: __("Rascunho com líquido negativo — não pode ser submetido.") },
			"Sem recibo": { cor: "laranja", dica: __("Nenhum recibo neste período.") },
			"Congelado": { cor: "cinza", dica: __("Salário congelado (Abandono / Doente / Suspenso) — fora da folha.") },
			"Sem SSA": { cor: "roxo", dica: __("Sem Salary Structure Assignment em vigor — a folha não o consegue processar.") },
		};
		this._css();
		this._montar();
		this.carregar();
	}

	_montar() {
		const hoje = frappe.datetime.get_today().split("-").map(Number);
		const meses = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto",
			"Setembro", "Outubro", "Novembro", "Dezembro"];
		const anos = [hoje[0] - 1, hoje[0], hoje[0] + 1];
		// "Activos" = Employee active (guards in Reserva, Doente… included); the others below
		// it are the guard's own estado (Vigilante.status)
		const situacoes = [["Activos", __("Ao serviço (todos)")], ["Activo", __("Activos")], ["Reserva", __("Reservas")],
			["Abandono de Posto", __("Abandono de Posto")], ["Doente", __("Doentes")],
			["Suspenso Preventivamente", __("Suspensos Preventivamente")], ["Inactivo", __("Inactivos")],
			["Demitidos", __("Demitidos")], ["Todos", __("Todos")]];
		const sel = (f, rotulo, ops) => `<select data-f="${f}" class="form-control input-sm" aria-label="${rotulo}">${ops}</select>`;
		this.$r = $(`<div class="cdf">
			<div class="cdf-filtros">
				${sel("mes", __("Mês"), meses.map((m, i) => `<option value="${i + 1}" ${i + 1 === hoje[1] ? "selected" : ""}>${__(m)}</option>`).join(""))}
				${sel("ano", __("Ano"), anos.map((a) => `<option ${a === hoje[0] ? "selected" : ""}>${a}</option>`).join(""))}
				${sel("tipo", __("Tipo"), `<option value="">${__("Todos")}</option><option value="Vigilantes">${__("Vigilantes")}</option><option value="Administrativos">${__("Administrativos")}</option>`)}
				${sel("situacao", __("Situação"), situacoes.map(([v, l]) => `<option value="${v}">${l}</option>`).join(""))}
				<div data-c="delegacao"></div><div data-c="cliente"></div><div data-c="posto"></div><div data-c="categoria"></div>
				<button type="button" class="btn btn-primary btn-sm" data-a="carregar" title="${__("Os dados actualizam sozinhos ao mudar um filtro")}">${__("Actualizar")}</button>
			</div>
			<div data-z="periodo" class="cdf-sub"></div>
			<div data-z="kpis"></div>
			<div class="cdf-barra" style="display:none">
				<div class="cdf-seg" data-z="seg"></div>
				<input type="search" class="form-control input-sm" data-a="busca" placeholder="${__("Pesquisar nome, número, posto…")}" aria-label="${__("Pesquisar na lista")}">
				<span data-z="nvis"></span>
				<button type="button" class="btn btn-default btn-sm" data-a="csv">${__("Exportar")}</button>
			</div>
			<div class="cdf-tabela" data-z="tabela"><div class="cdf-msg">${__("A carregar…")}</div></div>
		</div>`).appendTo(this.page.main);

		this.ctrl = {};
		[["delegacao", "Delegacao", __("Delegação…")], ["cliente", "Customer", __("Cliente…")],
			["posto", "Posto De Vigilancia", __("Posto…")], ["categoria", "Categoria Vigilante", __("Categoria…")]]
			.forEach(([k, options, placeholder]) => {
				this.ctrl[k] = frappe.ui.form.make_control({
					df: { fieldtype: "Link", fieldname: k, options, placeholder, change: () => this._agendar() },
					parent: this.$r.find(`[data-c="${k}"]`), render_input: true, only_input: true,
				});
			});

		this.$r.on("click", '[data-a="carregar"]', () => this.carregar(true));
		// a filter change loads by itself (Link fields fire on pick / leaving the field)
		this.$r.on("change", "[data-f]", () => this._agendar());
		this.$r.on("input", '[data-a="busca"]', (e) => { this.busca = this._norm(e.target.value); this._desenhar(); });
		this.$r.on("click", '[data-a="csv"]', () => this._csv());
		this.$r.on("click", "[data-proc]", (e) => {
			this.proc = $(e.currentTarget).attr("data-proc");
			// a single-estado card that contradicts the new choice would show nothing — drop it
			if (this.filtro && this.ESTADOS[this.filtro]
				&& ((this.proc === "sim" && this.filtro !== "Submetido") || (this.proc === "nao" && this.filtro === "Submetido"))) {
				this.filtro = null;
			}
			this._kpis();
			this._seg();
			this._desenhar();
		});
		this.$r.on("click", "[data-k]", (e) => {
			const k = $(e.currentTarget).attr("data-k");
			if (k === "") { // the Total card
				this.filtro = null;
				this.proc = "";
			} else if (k === "nao") { // Não processados: same filter as the button below
				this.proc = this.proc === "nao" && !this.filtro ? "" : "nao";
				this.filtro = null;
			} else {
				this.filtro = this.filtro === k ? null : k;
				if ((this.proc === "nao" && this.filtro === "Submetido")
					|| (this.proc === "sim" && this.ESTADOS[this.filtro] && this.filtro !== "Submetido")) this.proc = "";
			}
			this._kpis();
			this._seg();
			this._desenhar();
		});
		this.$r.on("click", "[data-ver]", (e) => {
			const r = this.rows.find((x) => x.recibo === $(e.currentTarget).attr("data-ver"));
			if (r) this._detalhe(r);
		});
		this.$r.on("click", "[data-simular]", (e) => {
			frappe.route_options = {
				funcionario: $(e.currentTarget).attr("data-simular"),
				mes: this.$r.find('[data-f="mes"]').val(), ano: this.$r.find('[data-f="ano"]').val(),
			};
			frappe.set_route("simulacao-de-salarios");
		});
	}

	_agendar() {
		clearTimeout(this._t);
		this._t = setTimeout(() => this.carregar(), 300);
	}

	async carregar(forcar) {
		const f = {};
		this.$r.find("[data-f]").each((_, el) => { f[$(el).attr("data-f")] = el.value; });
		Object.entries(this.ctrl).forEach(([k, c]) => { f[k] = c.get_value() || null; });
		const chave = JSON.stringify(f);
		if (!forcar && chave === this._chave) return; // same filters as on screen (e.g. focus left unchanged)
		this._chave = chave;
		const pedido = (this._pedido = (this._pedido || 0) + 1);
		const { mes, ano, ...filtros } = f;
		this.filtro = null;
		this.proc = "";
		this._msg(__("A carregar…"));
		this._zona("kpis").empty();
		let r;
		try {
			r = await frappe.xcall(this.API + "dados", { mes, ano, filtros });
		} catch (e) {
			if (pedido === this._pedido) {
				this._chave = null;
				this._msg(__("Não foi possível carregar."));
			}
			return;
		}
		if (pedido !== this._pedido) return; // filters changed meanwhile — a newer load is coming
		this.rows = r.linhas || [];
		this.resumo = r.resumo || {};
		this._zona("periodo").html(__("Período {0} a {1} · {2} funcionário(s)", [
			frappe.datetime.str_to_user(r.inicio), frappe.datetime.str_to_user(r.fim), this.rows.length]));
		this.$r.find(".cdf-barra").toggle(this.rows.length > 0);
		this._kpis();
		this._seg();
		this._desenhar();
	}

	// Processados (submitted slip) / Não processados (everything else) quick filter.
	_seg() {
		const n_sim = this.rows.filter((r) => r.estado === "Submetido").length;
		const op = (v, rotulo, n) => `<button type="button" class="btn btn-sm ${this.proc === v ? "btn-primary" : "btn-default"}"
			data-proc="${v}">${rotulo} <span class="cdf-n">${n}</span></button>`;
		this._zona("seg").html(op("", __("Todos"), this.rows.length)
			+ op("sim", __("Processados"), n_sim)
			+ op("nao", __("Não processados"), this.rows.length - n_sim));
	}

	// ─── Summary cards (clickable filters) ───────────────────────────────────────

	_kpis() {
		if (!this.rows.length) { this._zona("kpis").empty(); return; }
		const soma = (fn) => this.rows.filter(fn).reduce((t, r) => t + (r.liquido || 0), 0);
		const n_dup = this.rows.filter((r) => r.duplicado.length).length;
		// cards with nothing to show are left out
		const card = (k, rotulo, valor, cor, dica, sub, on = this.filtro === k) => !valor ? "" : `
			<button type="button" class="cdf-k cdf-${cor} ${on ? "on" : ""}" data-k="${this._esc(k)}"
				title="${this._esc(dica || "")}">
				<span>${rotulo}</span><b>${valor}</b>${sub ? `<small>${sub}</small>` : ""}
			</button>`;
		const est = Object.entries(this.ESTADOS).map(([k, e]) => card(k, __(k), this.resumo[k] || 0, e.cor, e.dica,
			k === "Submetido" ? this._fmt(soma((r) => r.estado === "Submetido"))
				: k === "Rascunho" ? this._fmt(soma((r) => r.estado === "Rascunho")) : ""));
		// Total: everyone the filters say should be in this payroll; frozen guards are
		// deliberately left out of it, so "a processar" excludes them. Click = clear filter.
		const n_total = this.rows.length;
		const n_congelados = this.resumo["Congelado"] || 0;
		const n_a_processar = n_total - n_congelados;
		const nao = card("nao", __("Não Processados"), n_total - (this.resumo["Submetido"] || 0), "laranja",
			__("Todos os que ainda não têm recibo submetido neste período."),
			n_congelados ? __("inclui {0} congelado(s)", [n_congelados]) : "", this.proc === "nao" && !this.filtro);
		const total = `<button type="button" class="cdf-k cdf-total ${this.filtro || this.proc ? "" : "on"}" data-k=""
			title="${this._esc(__("Todos os funcionários destes filtros. Clique para limpar o filtro dos cartões."))}">
			<span>${__("Total de Funcionários")}</span><b>${n_total}</b>
			<small>${__("{0} a processar", [n_a_processar])}</small>
		</button>`;
		this._zona("kpis").html(`<div class="cdf-kpis">${total}${nao}${est.join("")}
			${card("duplicado", __("Recibos duplicados"), n_dup, "vermelho", __("Mais do que um recibo não cancelado neste período."))}
		</div>`);
	}

	// ─── Table ───────────────────────────────────────────────────────────────────

	_visiveis() {
		return this.rows.filter((r) => {
			if (this.proc === "sim" && r.estado !== "Submetido") return false;
			if (this.proc === "nao" && r.estado === "Submetido") return false;
			if (this.filtro === "duplicado" && !r.duplicado.length) return false;
			if (this.filtro && this.ESTADOS[this.filtro] && r.estado !== this.filtro) return false;
			if (!this.busca) return true;
			return this._norm([r.nome, r.name, r.vigilante, r.posto, r.cliente, r.categoria, r.delegacao].join(" ")).includes(this.busca);
		});
	}

	_desenhar() {
		if (!this.rows.length) { this._msg(__("Nenhum funcionário com estes filtros.")); return; }
		const vis = this._visiveis();
		this._zona("nvis").text(__("{0} de {1}", [vis.length, this.rows.length]));
		if (!vis.length) { this._msg(__("Nenhum resultado.")); return; }
		const link = (dt, n, texto) => n ? `<a href="${this._url(dt, n)}" title="${this._esc(n)}">${this._esc(texto || n)}</a>` : "—";
		const linhas = vis.map((r) => {
			const e = this.ESTADOS[r.estado] || {};
			const dup = r.duplicado.length
				? `<div><small class="mau">${__("Duplicado:")} ${r.duplicado.map((n, i) => link("Salary Slip", n, `#${i + 1}`)).join(", ")}</small></div>` : "";
			return `<tr>
				<td><b>${r.vigilante ? link("Vigilante", r.vigilante, r.nome) : link("Employee", r.name, r.nome)}</b><small>${link("Employee", r.name)}${r.posto ? " · " + this._esc(r.posto) : ""}</small></td>
				<td><span class="cdf-tag cdf-${e.cor}" title="${this._esc(e.dica || "")}">${__(r.estado)}</span></td>
				<td>${link("Salary Slip", r.recibo, __("Abrir"))}${dup}</td>
				<td><small>${this._esc(r.cliente || "")}</small></td>
				<td class="n">${r.recibo ? this._fmt(r.bruto) : "—"}</td>
				<td class="n">${r.recibo ? (r.faltas || 0) : "—"}</td>
				<td class="n ${r.liquido < 0 ? "mau" : ""}">${r.recibo ? this._fmt(r.liquido) : "—"}</td>
				<td class="n">${r.recibo ? `<button type="button" class="btn btn-xs btn-default" data-ver="${this._esc(r.recibo)}">${__("Detalhes")}</button> ` : ""}<button type="button" class="btn btn-xs btn-default" data-simular="${this._esc(r.name)}">${__("Simular")}</button></td>
			</tr>`;
		});
		this._zona("tabela").html(`<table>
			<thead><tr>
				<th>${__("Funcionário")}</th><th>${__("Estado")}</th><th>${__("Recibo")}</th><th>${__("Cliente")}</th>
				<th class="n">${__("Bruto")}</th><th class="n">${__("Faltas")}</th><th class="n">${__("Líquido")}</th>
				<th></th>
			</tr></thead><tbody>${linhas.join("")}</tbody></table>`);
	}

	// ─── Slip details (all remunerações and deduções) ────────────────────────────

	async _detalhe(r) {
		const s = await frappe.xcall(this.API + "detalhe", { recibo: r.recibo });
		const esc = (v) => this._esc(v), fmt = (v) => this._fmt(v), dt = frappe.datetime.str_to_user;
		const col = (titulo, ls, total) => `<div><h5>${titulo}</h5><table>${ls.map((l) => `<tr>
				<td>${esc(l.componente)}${l.informativo ? `<small>${__("informativo — não soma")}</small>` : ""}</td>
				<td class="n">${fmt(l.valor)}</td></tr>`).join("")}
			<tr class="t"><td>${__("Total")}</td><td class="n">${fmt(total)}</td></tr></table></div>`;
		const i = s.info, est = this.ESTADOS[r.estado] || {};
		const d = new frappe.ui.Dialog({
			title: __("Recibo · {0}", [esc(r.nome)]), size: "large",
			fields: [{ fieldtype: "HTML", fieldname: "corpo" }],
			primary_action_label: __("Abrir recibo"),
			primary_action: () => { d.hide(); frappe.set_route("Form", "Salary Slip", r.recibo); },
		});
		d.fields_dict.corpo.$wrapper.html(`<div class="cdf cdf-det">
			<div class="cdf-det-topo"><span class="cdf-tag cdf-${est.cor}">${__(r.estado)}</span>
				${__("Período {0} a {1}", [dt(s.inicio), dt(s.fim)])} · ${__("Salário base")}: ${fmt(s.base)}</div>
			<div class="cdf-cols">${col(__("Remunerações"), s.rendimentos, s.bruto)}${col(__("Deduções"), s.descontos, s.total_descontos)}</div>
			<div class="cdf-liq"><span>${__("Líquido")}</span><b class="${s.liquido < 0 ? "mau" : ""}">${fmt(s.liquido)}</b></div>
			<div class="cdf-det-topo">${__("Dias trabalhados")}: ${i.dias_trabalhados ?? "—"} / ${i.dias_de_trabalho ?? "—"}
				· ${__("Faltas")}: ${i.faltas} (${i.faltas_justificadas} ${__("justif.")})</div>
		</div>`);
		d.show();
	}

	_csv() {
		const cab = [__("Funcionário"), __("Nome"), __("Vigilante"), __("Delegação"), __("Posto"), __("Cliente"),
			__("Categoria"), __("Estado"), __("Recibo"), __("Payroll Entry"), __("Bruto"), __("Deduções"), __("Líquido"), __("Faltas"),
			__("Duplicados")];
		const dados = this._visiveis().map((r) => [r.name, r.nome, r.vigilante || "", r.delegacao || "", r.posto || "",
			r.cliente || "", r.categoria || "", r.estado, r.recibo || "", r.payroll_entry || "", r.bruto, r.deducoes, r.liquido, r.faltas,
			r.duplicado.join(" ")]);
		frappe.tools.downloadify([cab, ...dados], null, __("Controlo da Folha"));
	}

	// ─── Helpers ─────────────────────────────────────────────────────────────────

	_zona(z) { return this.$r.find(`[data-z="${z}"]`); }
	_msg(t) { this._zona("tabela").html(`<div class="cdf-msg">${t}</div>`); }
	_esc(v) { return frappe.utils.escape_html(v == null ? "" : String(v)); }
	_url(dt, n) { return `/app/${frappe.router.slug(dt)}/${encodeURIComponent(n)}`; }
	_fmt(v) { return format_currency(v || 0); }
	_norm(v) { return String(v || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim(); }

	_css() {
		if (document.getElementById("cdf-css")) return;
		$(`<style id="cdf-css">
			.cdf { font-size: 13px; padding: 12px 4px 60px; }
			.cdf-filtros, .cdf-barra { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 14px; }
			.cdf-filtros select { width: auto; }
			.cdf-filtros [data-c] { flex: 1 1 140px; max-width: 200px; }
			.cdf-barra input { flex: 1 1 200px; max-width: 320px; }
			.cdf-barra > span { margin-left: auto; color: var(--text-muted); }
			.cdf-seg { display: inline-flex; gap: 0; }
			.cdf-seg .btn { border-radius: 0; margin-left: -1px; }
			.cdf-seg .btn:first-child { border-radius: 6px 0 0 6px; margin-left: 0; }
			.cdf-seg .btn:last-child { border-radius: 0 6px 6px 0; }
			.cdf-n { font-variant-numeric: tabular-nums; opacity: .75; margin-left: 4px; }
			.cdf-sub { color: var(--text-muted); margin: -4px 0 12px; }
			.cdf-kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; margin-bottom: 14px; }
			.cdf-k { text-align: left; border: 1px solid var(--border-color); border-left-width: 4px; border-radius: 8px;
				padding: 10px 12px; background: var(--card-bg, #fff); cursor: pointer; }
			.cdf-total { border-left-color: var(--text-color); }
			.cdf-k.on { box-shadow: 0 0 0 2px var(--primary, #2490ef); }
			.cdf-k span { display: block; font-size: 12px; color: var(--text-muted); }
			.cdf-k b { font-size: 20px; font-variant-numeric: tabular-nums; }
			.cdf-k small { display: block; color: var(--text-muted); font-variant-numeric: tabular-nums; }
			.cdf-tabela { border: 1px solid var(--border-color); border-radius: 8px; overflow-x: auto; }
			.cdf table { width: 100%; border-collapse: collapse; }
			.cdf th, .cdf td { padding: 8px 10px; border-bottom: 1px solid var(--border-color); text-align: left; vertical-align: top; }
			.cdf th { font-size: 12px; color: var(--text-muted); font-weight: 600; white-space: nowrap; }
			.cdf td small { display: block; color: var(--text-muted); }
			.cdf .n { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
			.cdf .mau { color: var(--red-600); }
			.cdf-det { padding: 0; }
			.cdf-det-topo { color: var(--text-muted); margin-bottom: 12px; }
			.cdf-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
			.cdf-cols .t td { font-weight: 700; border-bottom: 0; }
			.cdf-liq { display: flex; justify-content: space-between; align-items: center; background: var(--control-bg);
				border-radius: 8px; padding: 10px 12px; margin: 12px 0; }
			.cdf-liq b { font-size: 16px; font-variant-numeric: tabular-nums; }
			@media (max-width: 767px) { .cdf-cols { grid-template-columns: 1fr; } }
			.cdf-msg { text-align: center; color: var(--text-muted); padding: 36px 12px; }
			.cdf-tag { display: inline-block; font-size: 12px; border-radius: 999px; padding: 1px 9px; white-space: nowrap; margin: 1px 0; }
			.cdf-verde { border-left-color: var(--green-500); } .cdf-tag.cdf-verde { background: var(--bg-green); color: var(--green-700, #1a6b3c); }
			.cdf-azul { border-left-color: var(--blue-500); } .cdf-tag.cdf-azul { background: var(--bg-blue); color: var(--blue-700, #1c4f8a); }
			.cdf-vermelho { border-left-color: var(--red-500); } .cdf-tag.cdf-vermelho { background: var(--bg-red); color: var(--red-700, #9b1c1c); }
			.cdf-laranja { border-left-color: var(--orange-500); } .cdf-tag.cdf-laranja { background: var(--bg-orange); color: var(--orange-700, #8a4b0f); }
			.cdf-cinza { border-left-color: var(--gray-500); } .cdf-tag.cdf-cinza { background: var(--bg-gray, var(--control-bg)); color: var(--text-color); }
			.cdf-roxo { border-left-color: var(--purple-500); } .cdf-tag.cdf-roxo { background: var(--bg-purple); color: var(--purple-700, #5b2a86); }
		</style>`).appendTo(document.head);
	}
};
