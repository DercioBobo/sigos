// SIGOS - Simulação de Salários: what each employee would receive in a month, "E se…?"
// values and printing on the real payslip layout (watermarked). Nothing is saved.
// Backend: sigos.payroll_ext.simulacao, called in small batches (progress + stop).
frappe.provide("sigos");

frappe.pages["simulacao-de-salarios"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper, title: __("Simulação de Salários"), single_column: true,
	});
	wrapper.simulacao = new sigos.SimulacaoDeSalarios(page);
};
frappe.pages["simulacao-de-salarios"].on_page_show = function (wrapper) {
	if (wrapper.simulacao) wrapper.simulacao.ao_mostrar();
};

sigos.SimulacaoDeSalarios = class SimulacaoDeSalarios {
	constructor(page) {
		this.page = page;
		this.API = "sigos.payroll_ext.simulacao.";
		this.LOTE = 10;
		this.rows = [];
		this.sel = new Set();
		this.busca = "";
		this.corrida = 0; // a newer run (or Parar) makes the older one stop
		this._css();
		this._montar();
	}

	// Opened from the Employee tab: that person, straight away.
	ao_mostrar() {
		const o = frappe.route_options || {};
		if (!o.funcionario) return;
		frappe.route_options = null;
		// from Controlo da Folha: same month/year as there
		if (o.mes) this.$r.find('[data-f="mes"]').val(String(o.mes));
		if (o.ano) this.$r.find('[data-f="ano"]').val(String(o.ano));
		Promise.resolve(this.ctrl.funcionario.set_value(o.funcionario)).then(() => this.simular());
	}

	_montar() {
		const hoje = frappe.datetime.get_today().split("-").map(Number);
		const meses = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto",
			"Setembro", "Outubro", "Novembro", "Dezembro"];
		const anos = [hoje[0] - 1, hoje[0], hoje[0] + 1];
		const sel = (f, rotulo, ops) => `<select data-f="${f}" class="form-control input-sm" aria-label="${rotulo}">${ops}</select>`;
		this.$r = $(`<div class="sml">
			<div class="sml-aviso"><b>${__("SIMULAÇÃO")}</b> — ${__("não é a folha oficial. Nada é gravado: usa os dados registados até agora.")}</div>
			<div class="sml-filtros">
				${sel("mes", __("Mês"), meses.map((m, i) => `<option value="${i + 1}" ${i + 1 === hoje[1] ? "selected" : ""}>${__(m)}</option>`).join(""))}
				${sel("ano", __("Ano"), anos.map((a) => `<option ${a === hoje[0] ? "selected" : ""}>${a}</option>`).join(""))}
				${sel("tipo", __("Tipo"), `<option value="">${__("Todos")}</option><option value="Vigilantes">${__("Vigilantes")}</option><option value="Administrativos">${__("Administrativos")}</option>`)}
				${sel("situacao", __("Situação"), `<option value="Activos">${__("Activos")}</option><option value="Demitidos">${__("Demitidos")}</option>`)}
				<div data-c="funcionario"></div><div data-c="delegacao"></div><div data-c="cliente"></div>
				<div data-c="project"></div><div data-c="posto"></div>
				<button type="button" class="btn btn-primary btn-sm" data-a="simular">${__("Simular")}</button>
			</div>
			<div data-z="progresso"></div>
			<div data-z="kpis"></div>
			<div class="sml-barra" style="display:none">
				<input type="search" class="form-control input-sm" data-a="busca" placeholder="${__("Pesquisar na lista…")}" aria-label="${__("Pesquisar na lista")}">
				<span data-z="nsel"></span>
				<button type="button" class="btn btn-default btn-sm" data-a="excel">${__("Exportar Excel")}</button>
				<button type="button" class="btn btn-default btn-sm" data-a="imprimir">${__("Imprimir seleccionados")}</button>
			</div>
			<div class="sml-tabela" data-z="tabela"><div class="sml-msg">${__("Escolha o mês e os filtros e carregue em Simular.")}</div></div>
		</div>`).appendTo(this.page.main);

		this.ctrl = {};
		[["funcionario", "Employee", __("Funcionário…")], ["delegacao", "Delegacao", __("Delegação…")],
			["cliente", "Customer", __("Cliente…")], ["project", "Project", __("Contrato…")],
			["posto", "Posto De Vigilancia", __("Posto…")]].forEach(([k, options, placeholder]) => {
			this.ctrl[k] = frappe.ui.form.make_control({
				df: { fieldtype: "Link", fieldname: k, options, placeholder },
				parent: this.$r.find(`[data-c="${k}"]`), render_input: true, only_input: true,
			});
		});

		this.$r.on("click", '[data-a="simular"]', () => this.simular());
		this.$r.on("click", '[data-a="parar"]', () => { this.corrida++; this._progresso(null); this._desenhar(); });
		this.$r.on("input", '[data-a="busca"]', (e) => { this.busca = this._norm(e.target.value); this._desenhar(); });
		this.$r.on("click", '[data-a="excel"]', () => this._excel());
		this.$r.on("click", '[data-a="imprimir"]', () => this._imprimir([...this.sel]));
		this.$r.on("change", "[data-todos]", (e) => {
			this._visiveis().filter((r) => r.estado === "OK")
				.forEach((r) => (e.target.checked ? this.sel.add(r.name) : this.sel.delete(r.name)));
			this._desenhar();
		});
		this.$r.on("change", "[data-sel]", (e) => {
			const n = $(e.target).attr("data-sel");
			if (e.target.checked) this.sel.add(n); else this.sel.delete(n);
			this._barra();
		});
		this.$r.on("click", "[data-abrir]", (e) => {
			const r = this.rows.find((x) => x.name === $(e.currentTarget).attr("data-abrir"));
			if (r) this._detalhe(r);
		});
	}

	// ─── Run ─────────────────────────────────────────────────────────────────────

	async simular() {
		const corrida = ++this.corrida;
		const f = {};
		this.$r.find("[data-f]").each((_, el) => { f[$(el).attr("data-f")] = el.value; });
		Object.entries(this.ctrl).forEach(([k, c]) => { f[k] = c.get_value() || null; });
		const { mes, ano, ...filtros } = f;

		this.rows = [];
		this.sel.clear();
		this._zona("kpis").empty();
		this._barra();
		this._progresso(null);
		this._msg(__("A carregar…"));
		let r;
		try {
			r = await frappe.xcall(this.API + "listar", { mes, ano, filtros });
		} catch (e) {
			if (corrida === this.corrida) this._msg(__("Não foi possível carregar a lista."));
			return;
		}
		if (corrida !== this.corrida) return;
		this.periodo = { inicio: r.inicio, fim: r.fim };
		const todos = r.funcionarios;
		if (!todos.length) return this._desenhar();

		for (let i = 0; i < todos.length; i += this.LOTE) {
			this._progresso(i, todos.length);
			const lote = todos.slice(i, i + this.LOTE);
			let res = {};
			try {
				res = await frappe.xcall(this.API + "simular", { employees: lote.map((x) => x.name), ...this.periodo });
			} catch (e) { /* these rows show as Erro; the others go on */ }
			if (corrida !== this.corrida) return;
			lote.forEach((x) => this.rows.push({ ...x, ...(res[x.name] || { estado: "Erro", aviso: __("O cálculo falhou.") }) }));
			this._desenhar();
		}
		this._progresso(null);
		if (filtros.funcionario && this.rows.length === 1) this._detalhe(this.rows[0]);
	}

	_progresso(i, n) {
		this._zona("progresso").html(i === null ? "" : `<div class="sml-prog">
			<div class="sml-prog-b"><i style="width:${Math.round((i / n) * 100)}%"></i></div>
			<span>${__("{0} de {1}", [i, n])}</span>
			<button type="button" class="btn btn-default btn-xs" data-a="parar">${__("Parar")}</button></div>`);
	}

	// ─── Table ───────────────────────────────────────────────────────────────────

	_visiveis() {
		if (!this.busca) return this.rows;
		return this.rows.filter((r) => this._norm(`${r.nome} ${r.name} ${r.vigilante || ""} ${r.posto || ""}`).includes(this.busca));
	}

	_desenhar() {
		const esc = this._esc, fmt = this._fmt;
		this._barra();
		if (!this.rows.length) {
			this._msg(__("Nenhum funcionário com estes filtros."));
			return;
		}
		const com = this.rows.filter((r) => r.bruto !== undefined);
		const soma = (k) => com.reduce((t, r) => t + (r[k] || 0), 0);
		const conta = (e) => this.rows.filter((r) => r.estado === e).length;
		const alertas = [
			[conta("Sem Estrutura"), __("sem estrutura salarial")], [conta("Congelado"), __("com salário congelado")],
			[conta("Erro"), __("com erro")], [conta("Processada"), __("já processada(s), com o valor da folha real")],
		].filter(([n]) => n).map(([n, t]) => ` · ${n} ${t}`).join("");
		const dt = frappe.datetime.str_to_user;
		this._zona("kpis").html(`<div class="sml-kpis">
				${[[__("Funcionários"), this.rows.length], [__("Rendimentos"), fmt(soma("bruto"))],
					[__("Descontos"), fmt(soma("total_descontos"))], [__("Líquido"), fmt(soma("liquido"))]]
					.map(([l, v]) => `<div><span>${l}</span><b>${v}</b></div>`).join("")}
			</div>
			<div class="sml-sub">${__("Período {0} a {1}", [dt(this.periodo.inicio), dt(this.periodo.fim)])}${alertas}</div>`);

		const vis = this._visiveis();
		if (!vis.length) {
			this._msg(__("Ninguém corresponde à pesquisa."));
			return;
		}
		const marcaveis = vis.filter((r) => r.estado === "OK");
		const todos = marcaveis.length && marcaveis.every((r) => this.sel.has(r.name));
		this._zona("tabela").html(`<table>
			<thead><tr><th><input type="checkbox" data-todos ${todos ? "checked" : ""} aria-label="${__("Seleccionar todos")}"></th>
				<th>${__("Nome")}</th><th>${__("Posto")}</th><th class="n">${__("Salário Base")}</th><th class="n">${__("Faltas")}</th>
				<th class="n">${__("Rendimentos")}</th><th class="n">${__("Descontos")}</th><th class="n">${__("Líquido")}</th><th></th></tr></thead>
			<tbody>${vis.map((r) => `<tr>
				<td>${r.estado === "OK" ? `<input type="checkbox" data-sel="${esc(r.name)}" ${this.sel.has(r.name) ? "checked" : ""} aria-label="${esc(r.nome)}">` : ""}</td>
				<td><button type="button" class="sml-nome" data-abrir="${esc(r.name)}">${esc(r.nome)}</button> <small>${esc(r.name)}</small></td>
				<td>${esc(r.posto || "—")}</td>
				${r.bruto === undefined ? `<td colspan="5"><span class="sml-tag mau">${esc(this._rotulo(r.estado))}</span></td>` : `
				<td class="n">${r.base === undefined ? "—" : fmt(r.base)}</td><td class="n">${r.info ? r.info.faltas : "—"}</td>
				<td class="n">${fmt(r.bruto)}</td><td class="n">${fmt(r.total_descontos)}</td><td class="n"><b>${fmt(r.liquido)}</b></td>`}
				<td>${r.slip ? `<a class="sml-tag" href="/app/salary-slip/${encodeURIComponent(r.slip)}" target="_blank">${__("Já processada")}</a>` : ""}</td>
			</tr>`).join("")}</tbody></table>`);
	}

	_rotulo(e) {
		return {
			"Sem Estrutura": __("Sem estrutura salarial"), Congelado: __("Salário congelado"), Erro: __("Erro no cálculo"),
		}[e] || e;
	}

	_barra() {
		const n = this.sel.size;
		this.$r.find(".sml-barra").toggle(!!this.rows.length);
		this._zona("nsel").text(n ? __("{0} seleccionado(s)", [n]) : __("Seleccione quem quer imprimir"));
		this.$r.find('[data-a="imprimir"]').prop("disabled", !n);
	}

	// ─── One person + "E se…?" ───────────────────────────────────────────────────

	_detalhe(r) {
		const d = new frappe.ui.Dialog({
			title: __("Simulação · {0}", [this._esc(r.nome)]), size: "large",
			fields: [{ fieldtype: "HTML", fieldname: "corpo" }],
		});
		const $h = d.fields_dict.corpo.$wrapper;
		const periodo = this.periodo;
		// processed months too: the what-if is then compared with what was actually paid
		const pode = r.estado === "OK" || (r.estado === "Processada" && r.info);
		let actual = r, ajustes = null;
		$h.html(`<div class="sml">
			<div data-z="det"></div>
			${pode ? `<div class="sml-ese"><h5>${__("E se…?")}</h5>
				<p class="text-muted">${r.estado === "Processada"
					? __("Mês já processado: o cálculo é refeito com as mesmas faltas do recibo e comparado com o valor pago. Útil, por exemplo, para uma Reclamação de Salário. Nada é alterado.")
					: __("Mude só o que quer testar. Os dados reais não são alterados.")}</p>
				<div class="sml-ese-c"><div data-e="base"></div><div data-e="faltas"></div><div data-e="componente"></div><div data-e="valor"></div></div>
				<button type="button" class="btn btn-default btn-sm" data-e-calc>${__("Recalcular")}</button>
				<button type="button" class="btn btn-default btn-sm" data-e-repor style="display:none">${__("Repor valores reais")}</button>
			</div>` : ""}</div>`);
		const det = () => $h.find('[data-z="det"]').html(this._detalhe_html(actual, ajustes ? r : null));
		det();
		d.show();
		if (!pode) return;

		const c = {};
		[["base", { fieldtype: "Currency", label: __("Salário base") }],
			["faltas", { fieldtype: "Float", precision: 1, label: __("Faltas não justificadas") }],
			["componente", { fieldtype: "Link", options: "Salary Component", label: __("Subsídio extra"),
				get_query: () => ({ filters: { type: "Earning" } }) }],
			["valor", { fieldtype: "Currency", label: __("Valor do subsídio extra") }]].forEach(([k, df]) => {
			c[k] = frappe.ui.form.make_control({ df: { fieldname: k, ...df }, parent: $h.find(`[data-e="${k}"]`), render_input: true });
		});
		const repor = () => {
			c.base.set_value(r.base);
			c.faltas.set_value(r.info.faltas_nao_justificadas);
			c.componente.set_value("");
			c.valor.set_value(0);
		};
		repor();

		$h.on("click", "[data-e-calc]", () => {
			const a = {};
			const base = flt(c.base.get_value()), faltas = flt(c.faltas.get_value()), valor = flt(c.valor.get_value());
			if (base !== flt(r.base)) a.base = base;
			if (faltas !== flt(r.info.faltas_nao_justificadas)) a.faltas = faltas;
			if (valor) {
				if (!c.componente.get_value()) {
					frappe.msgprint(__("Escolha o componente do subsídio extra."));
					return;
				}
				a.subsidio = { componente: c.componente.get_value(), valor };
			}
			if (!Object.keys(a).length) {
				frappe.show_alert({ message: __("Não mudou nenhum valor."), indicator: "orange" });
				return;
			}
			const $b = $h.find("[data-e-calc]").prop("disabled", true);
			frappe.xcall(this.API + "simular", { employees: [r.name], ...periodo, ajustes: a }).then((res) => {
				const novo = res[r.name];
				if (novo.estado !== "OK") {
					frappe.msgprint(novo.aviso || __("O cálculo falhou."));
					return;
				}
				actual = novo;
				ajustes = a;
				det();
				$h.find("[data-e-repor]").show();
			}).finally(() => $b.prop("disabled", false));
		});
		$h.on("click", "[data-e-repor]", () => {
			actual = r;
			ajustes = null;
			repor();
			det();
			$h.find("[data-e-repor]").hide();
		});
		d.set_primary_action(__("Imprimir Simulação"), () => this._imprimir([r.name], ajustes));
	}

	_detalhe_html(r, antes) {
		const esc = this._esc, fmt = this._fmt;
		const aviso = r.aviso ? `<div class="sml-aviso">${r.aviso}</div>` : "";
		if (r.bruto === undefined) return aviso || `<div class="sml-msg">${__("Sem dados.")}</div>`;
		const col = (t, ls, total) => `<div><h5>${t}</h5><table>${(ls || []).map((l) => `<tr>
				<td>${esc(l.componente)}${l.origem ? `<small>${esc(l.origem)}</small>` : ""}${l.informativo ? `<small>${__("informativo — não soma")}</small>` : ""}</td>
				<td class="n">${fmt(l.valor)}</td></tr>`).join("")}<tr class="t"><td>${__("Total")}</td><td class="n">${fmt(total)}</td></tr></table></div>`;
		const i = r.info;
		const dif = antes ? r.liquido - antes.liquido : 0;
		return `${aviso}
			${r.slip ? `<div class="sml-sub">${__("Este mês já foi processado:")} <a href="/app/salary-slip/${encodeURIComponent(r.slip)}" target="_blank">${esc(r.slip)}</a></div>` : ""}
			${r.simulou_pago ? `<div class="sml-sub">${__("E se…? sobre o mês processado — comparado com o pago em {0}", [`<a href="/app/salary-slip/${encodeURIComponent(r.simulou_pago)}" target="_blank">${esc(r.simulou_pago)}</a>`])}</div>` : ""}
			<div class="sml-cols">${col(__("Rendimentos"), r.rendimentos, r.bruto)}${col(__("Descontos"), r.descontos, r.total_descontos)}</div>
			<div class="sml-liq"><span>${__("Líquido a receber")}</span><b>${antes
				? `${fmt(antes.liquido)} → ${fmt(r.liquido)} <em class="${dif < 0 ? "mau" : ""}">(${dif < 0 ? "−" : "+"}${fmt(Math.abs(dif))})</em>`
				: fmt(r.liquido)}</b></div>
			${i ? `<div class="sml-sub">${__("Dias trabalhados")}: ${i.dias_trabalhados ?? "—"} / ${i.dias_de_trabalho ?? "—"} · ${__("Faltas")}: ${i.faltas} (${i.faltas_justificadas} ${__("justif.")})</div>` : ""}`;
	}

	// ─── Print / Excel ───────────────────────────────────────────────────────────

	_imprimir(nomes, ajustes) {
		if (!nomes.length) return;
		const periodo = this.periodo;
		frappe.model.with_doctype("Salary Slip", () => {
			const formatos = frappe.meta.get_print_formats("Salary Slip");
			const d = new frappe.ui.Dialog({
				title: __("Imprimir Simulação · {0}", [nomes.length]),
				fields: [
					{ fieldname: "formato", fieldtype: "Select", label: __("Formato (os mesmos do recibo de salário)"),
						options: formatos, default: frappe.get_meta("Salary Slip").default_print_format || formatos[0], reqd: 1 },
					{ fieldname: "timbre", fieldtype: "Check", label: __("Com papel timbrado"), default: 1 },
				],
				primary_action_label: __("Imprimir"),
				primary_action: (v) => {
					// Opened inside the click, or the browser blocks it as a pop-up.
					const w = window.open("", "_blank");
					if (!w) {
						frappe.msgprint(__("O navegador bloqueou a janela. Permita pop-ups para este site."));
						return;
					}
					d.hide();
					this._preparar_impressao(w, nomes, periodo, v, ajustes);
				},
			});
			d.show();
		});
	}

	async _preparar_impressao(w, nomes, periodo, v, ajustes) {
		w.document.write(`<p style="font-family:sans-serif;padding:24px">${__("A preparar a impressão…")} <span id="n"></span></p>`);
		let cabeca = "", folhas = [], ignorados = [];
		try {
			for (let i = 0; i < nomes.length; i += this.LOTE) {
				if (w.closed) return;
				w.document.getElementById("n").textContent = `${i} / ${nomes.length}`;
				const r = await frappe.xcall(this.API + "imprimir", {
					employees: nomes.slice(i, i + this.LOTE), ...periodo,
					formato: v.formato, timbre: v.timbre ? 1 : 0, ajustes: ajustes || null,
				});
				cabeca = r.cabeca;
				folhas = folhas.concat(r.folhas);
				ignorados = ignorados.concat(r.ignorados);
			}
		} catch (e) {
			w.close();
			return;
		}
		if (ignorados.length) {
			frappe.msgprint(__("Não foram impressos (já processados ou com erro): {0}", [ignorados.map(this._esc).join(", ")]));
		}
		if (w.closed) return;
		if (!folhas.length) {
			w.close();
			return;
		}
		w.document.open();
		w.document.write(this._documento(cabeca, folhas));
		w.document.close();
	}

	_documento(cabeca, folhas) {
		return `<!DOCTYPE html><html lang="pt"><head><meta charset="utf-8"><base href="${window.location.origin}/">
			<title>${__("SIMULAÇÃO")} - ${__("Salários")}</title>${cabeca}<style>
			.sim-folha { position: relative; overflow: hidden; margin: 16px auto; }
			.sim-marca, .sim-fixa { position: absolute; top: 40%; left: 50%; transform: translate(-50%, -50%) rotate(-32deg);
				font: 800 84px Arial, sans-serif; letter-spacing: 6px; color: rgba(200, 30, 30, .2); white-space: nowrap;
				pointer-events: none; z-index: 10; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
			.sim-fixa { display: none; }
			.sim-rodape { margin-top: 24px; padding-top: 8px; border-top: 1px solid #c81e1e; color: #c81e1e; font-size: 11px; text-align: center; }
			.sim-imprimir { position: fixed; top: 12px; right: 12px; z-index: 20; padding: 8px 16px; cursor: pointer; }
			@media print {
				.sim-imprimir, .sim-marca { display: none; }
				.sim-fixa { display: block; position: fixed; } /* fixed = repeated on every printed page */
				.sim-folha { margin: 0; overflow: visible; }
				.sim-folha + .sim-folha { break-before: page; page-break-before: always; }
			}</style></head><body>
			<button class="sim-imprimir" onclick="window.print()">${__("Imprimir")}</button>
			<div class="sim-fixa">${__("SIMULAÇÃO")}</div>${folhas.join("")}
			<script>window.addEventListener("load", function () { setTimeout(function () { window.print(); }, 300); });<\/script>
			</body></html>`;
	}

	_excel() {
		open_url_post("/api/method/" + this.API + "exportar", {
			linhas: JSON.stringify(this._visiveis().map((r) => ({ ...r, aviso: undefined }))), ...this.periodo,
		});
	}

	// ─── Helpers ─────────────────────────────────────────────────────────────────

	_zona(z) { return this.$r.find(`[data-z="${z}"]`); }
	_msg(t) { this._zona("tabela").html(`<div class="sml-msg">${t}</div>`); }
	_esc(v) { return frappe.utils.escape_html(v == null ? "" : String(v)); }
	_fmt(v) { return format_currency(v || 0); }
	_norm(v) { return String(v || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim(); }

	_css() {
		if (document.getElementById("sml-css")) return;
		$(`<style id="sml-css">
			.sml { font-size: 13px; padding: 12px 4px 60px; }
			.modal .sml { padding: 0; }
			.sml-aviso { background: var(--bg-yellow, #fff6dd); border-radius: 8px; padding: 9px 12px; margin-bottom: 12px; }
			.sml-filtros, .sml-barra { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 14px; }
			.sml-filtros select { width: auto; }
			.sml-filtros [data-c] { flex: 1 1 140px; max-width: 200px; }
			.sml-barra input { flex: 1 1 200px; max-width: 320px; }
			.sml-barra span { margin-left: auto; color: var(--text-muted); }
			.sml-prog { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
			.sml-prog-b { flex: 1; height: 6px; background: var(--control-bg); border-radius: 6px; overflow: hidden; }
			.sml-prog-b i { display: block; height: 100%; background: #1a3a5c; }
			.sml-kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 8px; }
			.sml-kpis div { border: 1px solid var(--border-color); border-radius: 8px; padding: 10px 12px; }
			.sml-kpis span { display: block; font-size: 12px; color: var(--text-muted); }
			.sml-kpis b { font-size: 18px; font-variant-numeric: tabular-nums; }
			.sml-sub { color: var(--text-muted); margin: 6px 0 12px; }
			.sml-tabela { border: 1px solid var(--border-color); border-radius: 8px; overflow-x: auto; }
			.sml table { width: 100%; border-collapse: collapse; }
			.sml th, .sml td { padding: 8px 10px; border-bottom: 1px solid var(--border-color); text-align: left; vertical-align: top; }
			.sml th { font-size: 12px; color: var(--text-muted); font-weight: 600; white-space: nowrap; }
			.sml .n { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
			.sml small { color: var(--text-muted); }
			.sml-cols small { display: block; }
			.sml-nome { border: 0; background: none; padding: 0; font-weight: 600; color: var(--text-color); text-align: left; }
			.sml-nome:hover { text-decoration: underline; }
			.sml-tag { font-size: 12px; border-radius: 999px; padding: 1px 9px; background: var(--control-bg); white-space: nowrap; }
			.sml .mau { color: var(--red-600); }
			.sml-msg { text-align: center; color: var(--text-muted); padding: 36px 12px; }
			.sml-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
			.sml-cols .t td { font-weight: 700; border-bottom: 0; }
			.sml-liq { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; background: var(--bg-green, #e4f5e9);
				border-radius: 8px; padding: 10px 12px; margin-top: 12px; }
			.sml-liq b { font-size: 16px; }
			.sml-liq em { font-style: normal; font-size: 13px; }
			.sml-ese { border-top: 1px solid var(--border-color); margin-top: 16px; padding-top: 14px; }
			.sml-ese-c { display: grid; grid-template-columns: 1fr 1fr; gap: 0 16px; }
			@media (max-width: 767px) { .sml-cols, .sml-ese-c { grid-template-columns: 1fr; } }
		</style>`).appendTo(document.head);
	}
};
