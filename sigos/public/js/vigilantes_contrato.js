// sigos.vigilantes_contrato — "Vigilantes" button on Project (contract) and Customer: the
// count is on the button, the names in a modal: per posto (and contract, on Customer) or
// all together in one A-Z list — the choice is remembered per browser.
// Data: sigos.vigilantes_contrato (same count as billing).
frappe.provide("sigos.vigilantes_contrato");

(function () {
	const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
	const norm = (v) => String(v || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
	const plural = (n, um, varios) => `${n} ${n === 1 ? um : varios}`;
	const n_vig = (n) => plural(n, __("vigilante"), __("vigilantes"));
	const n_vazio = (n) => plural(n, __("posto vazio"), __("postos vazios"));

	const VISTA_KEY = "sigos_vgc_vista";

	// Called from each form's refresh.
	sigos.vigilantes_contrato.botao = function (frm) {
		if (frm.is_new()) return;
		const { doctype, docname } = frm;
		// Added at once with a fixed label, so a second refresh doesn't duplicate it.
		const $btn = frm.add_custom_button(__("Vigilantes"), () => abrir(frm));
		frappe.xcall("sigos.vigilantes_contrato.resumo", { doctype, name: docname }).then((r) => {
			if (!$btn || frm.docname !== docname) return;
			$btn.html(`${frappe.utils.icon("users", "sm")} ${esc(n_vig(r.total))}${
				r.vazios ? ` <span style="color:var(--red-600)">· ${esc(n_vazio(r.vazios))}</span>` : ""}`);
		});
	};

	function abrir(frm) {
		const { doctype, docname } = frm;
		const titulo = frm.doc.project_name || frm.doc.customer_name || docname;
		const d = new frappe.ui.Dialog({
			title: __("Vigilantes · {0}", [titulo]),
			size: "extra-large",
			fields: [{ fieldtype: "HTML", fieldname: "corpo" }],
		});
		const $c = d.fields_dict.corpo.$wrapper;
		$c.html(`<div class="vgc-vazio">${__("A carregar…")}</div>`);
		css();
		d.show();
		frappe.xcall("sigos.vigilantes_contrato.lista", { doctype, name: docname })
			.then((r) => montar(d, $c, r.contratos || [], doctype, docname))
			.catch(() => $c.html(`<div class="vgc-vazio">${__("Não foi possível carregar a lista.")}</div>`));
	}

	function montar(d, $c, contratos, doctype, docname) {
		const postos = contratos.flatMap((c) => c.postos);
		const todos = postos.flatMap((p) => p.vigilantes);
		if (!postos.length) {
			$c.html(`<div class="vgc-vazio">${__("Ainda não há postos nem vigilantes aqui.")}</div>`);
			return;
		}

		const f = { texto: "", regime: "", categoria: "" };
		let vista = localStorage.getItem(VISTA_KEY) === "juntos" ? "juntos" : "posto";
		const contados = todos.filter((v) => !v.a_cobrir);
		const vazios = postos.filter((p) => !p.vigilantes.length).length;
		const a_cobrir = todos.length - contados.length;
		const regimes = contar(contados, "regime");
		const categorias = contar(contados, "categoria");

		$c.html(`<div class="vgc">
			<div class="vgc-resumo"><b>${esc(n_vig(contados.length))}</b> · ${
				doctype === "Customer" ? `${esc(plural(contratos.length, __("contrato"), __("contratos")))} · ` : ""}${
				esc(plural(postos.length, __("posto"), __("postos")))}${
				vazios ? ` · <span class="vgc-alerta">${esc(plural(vazios, __("vazio"), __("vazios")))}</span>` : ""}${
				a_cobrir ? ` · ${__("mais {0} a cobrir", [a_cobrir])}` : ""}</div>
			<div class="vgc-filtros">
				<div class="vgc-chips">
					<button type="button" class="vgc-chip" data-regime="">${__("Todos")} <b>${contados.length}</b></button>
					${regimes.map(([r, n]) => `<button type="button" class="vgc-chip" data-regime="${esc(r)}">${esc(r)} <b>${n}</b></button>`).join("")}
				</div>
				<div class="vgc-vistas" role="group" aria-label="${__("Ver")}">
					<button type="button" data-vista="posto">${__("Por posto")}</button>
					<button type="button" data-vista="juntos">${__("Todos juntos")}</button>
				</div>
				<input type="search" class="form-control input-sm vgc-busca" aria-label="${__("Pesquisar")}"
					placeholder="${__("Pesquisar nome, nº ou posto…")}">
				<select class="form-control input-sm vgc-cat" aria-label="${__("Categoria")}">
					<option value="">${__("Todas as categorias")}</option>
					${categorias.map(([c, n]) => `<option value="${esc(c)}">${esc(c)} (${n})</option>`).join("")}
				</select>
			</div>
			<div class="vgc-lista"></div>
		</div>`);

		let visiveis = [];
		const desenhar = () => {
			$c.find(".vgc-chip").each(function () {
				const on = $(this).attr("data-regime") === f.regime;
				$(this).toggleClass("on", on).attr("aria-pressed", on);
			});
			$c.find("[data-vista]").each(function () {
				const on = $(this).attr("data-vista") === vista;
				$(this).toggleClass("on", on).attr("aria-pressed", on);
			});
			visiveis = [];
			const html = vista === "juntos" ? juntos() : contratos.map((c) => {
				const blocos = c.postos.map((p) => bloco(p, c)).filter(Boolean).join("");
				if (doctype !== "Customer") return blocos;
				if (!blocos && (c.postos.length || filtrado())) return "";
				return `<div class="vgc-contrato"><a href="/app/project/${encodeURIComponent(c.name)}" target="_blank">${esc(c.nome)}</a>
					<span>${esc(n_vig(c.total))}</span></div>${blocos || `<div class="vgc-nada">${__("Sem postos.")}</div>`}`;
			}).join("");
			$c.find(".vgc-lista").html(html || `<div class="vgc-vazio">${__("Nenhum vigilante corresponde.")}</div>`);
			d.get_secondary_btn().prop("disabled", !visiveis.length);
		};
		const filtrado = () => !!(f.texto || f.regime || f.categoria);

		const posto_bate = (p, c) => !f.texto || norm(`${p.nome} ${p.name} ${c.nome}`).includes(f.texto);
		const filtrar = (p, c) => p.vigilantes.filter((v) => (!f.regime || v.regime === f.regime)
			&& (!f.categoria || v.categoria === f.categoria)
			&& (posto_bate(p, c) || norm(`${v.nome} ${v.numero} ${v.name}`).includes(f.texto)));

		// One A-Z list; the posto (and contract, on Customer) becomes a column.
		function juntos() {
			const vs = contratos.flatMap((c) => c.postos.flatMap((p) => filtrar(p, c).map((v) => ({
				v, onde: doctype === "Customer" ? `${p.nome} · ${c.nome}` : p.nome }))));
			vs.sort((a, b) => a.v.nome.localeCompare(b.v.nome));
			visiveis.push(...vs.map((x) => x.v.name));
			return vs.map((x) => linha(x.v, x.onde)).join("");
		}

		function bloco(p, c) {
			const vs = filtrar(p, c);
			const vazio = !p.vigilantes.length;
			// An empty posto has no regime/categoria to match — only the search can keep it.
			if (vazio ? (f.regime || f.categoria || !posto_bate(p, c)) : !vs.length) return "";
			visiveis.push(...vs.map((v) => v.name));
			const nome = p.name
				? `<a href="/app/posto-de-vigilancia/${encodeURIComponent(p.name)}" target="_blank">${esc(p.nome)}</a>` : esc(p.nome);
			return `<div class="vgc-posto ${vazio ? "vgc-alerta" : ""}">${nome}
					<span>${vazio ? `0 · ${__("sem ninguém")}` : vs.filter((v) => !v.a_cobrir).length}</span></div>
				${vs.map((v) => linha(v)).join("")}`;
		}

		function linha(v, onde) {
			return `<a class="vgc-linha ${onde ? "com-posto" : ""}" href="/app/vigilante/${encodeURIComponent(v.name)}" target="_blank">
				<span class="vgc-num">${esc(v.numero || "—")}</span>
				<span class="vgc-nome">${esc(v.nome)}${v.a_cobrir ? ` <span class="vgc-cobrir">${__("A cobrir")}</span>` : ""}</span>
				<span>${esc(v.regime || "—")}</span>
				<span>${esc(v.categoria || "—")}</span>
				<span class="vgc-num">${esc(v.contacto)}</span>
				${onde ? `<span class="vgc-onde">${esc(onde)}</span>` : ""}
			</a>`;
		}

		$c.on("click", ".vgc-chip", function () { f.regime = $(this).attr("data-regime"); desenhar(); });
		$c.on("click", "[data-vista]", function () {
			vista = $(this).attr("data-vista");
			localStorage.setItem(VISTA_KEY, vista);
			desenhar();
		});
		$c.find(".vgc-busca").on("input", function () { f.texto = norm(this.value.trim()); desenhar(); });
		$c.find(".vgc-cat").on("change", function () { f.categoria = this.value; desenhar(); });
		d.set_secondary_action_label(__("Exportar Excel"));
		d.set_secondary_action(() => open_url_post(
			"/api/method/sigos.vigilantes_contrato.exportar",
			{ doctype, name: docname, vigilantes: JSON.stringify(visiveis) }));
		desenhar();
	}

	function contar(vigs, campo) {
		const m = new Map();
		vigs.forEach((v) => v[campo] && m.set(v[campo], (m.get(v[campo]) || 0) + 1));
		return [...m].sort((a, b) => b[1] - a[1]);
	}

	function css() {
		if (document.getElementById("sigos-vgc-css")) return;
		$(`<style id="sigos-vgc-css">
			.vgc-resumo { font-size: 14px; margin-bottom: 10px; }
			.vgc-alerta, .vgc-alerta a { color: var(--red-600) !important; }
			.vgc-filtros { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 8px; }
			.vgc-chips { display: flex; flex-wrap: wrap; gap: 6px; }
			.vgc-chip { border: 1px solid var(--border-color); background: var(--control-bg); color: var(--text-color);
				border-radius: 999px; padding: 4px 12px; font-size: 12px; }
			.vgc-chip.on { background: #1a3a5c; border-color: #1a3a5c; color: #fff; }
			.vgc-vistas { display: inline-flex; border: 1px solid var(--border-color); border-radius: 6px; overflow: hidden; }
			.vgc-vistas button { border: 0; background: var(--control-bg); color: var(--text-color); padding: 5px 12px; font-size: 12px; }
			.vgc-vistas button.on { background: #1a3a5c; color: #fff; }
			.vgc-busca { flex: 1 1 200px; width: auto; }
			.vgc-cat { flex: 0 1 200px; width: auto; }
			.vgc-lista { max-height: 60vh; overflow-y: auto; }
			.vgc-contrato { display: flex; justify-content: space-between; gap: 8px; font-size: 14px; font-weight: 700;
				padding: 14px 8px 6px; border-bottom: 2px solid var(--border-color); }
			.vgc-posto { display: flex; justify-content: space-between; gap: 8px; font-size: 12px; font-weight: 600;
				background: var(--subtle-fg, var(--control-bg)); padding: 6px 8px; margin-top: 8px; border-radius: 6px; }
			.vgc-contrato a, .vgc-posto a { color: inherit; }
			.vgc-linha { display: grid; grid-template-columns: 80px minmax(0, 2fr) 80px minmax(0, 1fr) 130px; gap: 10px;
				padding: 7px 8px; font-size: 13px; color: var(--text-color); border-bottom: 1px solid var(--border-color); }
			.vgc-linha.com-posto { grid-template-columns: 80px minmax(0, 2fr) 70px minmax(0, 1fr) 120px minmax(0, 2fr); }
			.vgc-linha:hover, .vgc-linha:focus-visible { background: var(--fg-hover-color, var(--control-bg));
				color: var(--text-color); text-decoration: none; }
			.vgc-nome { font-weight: 500; }
			.vgc-num { font-variant-numeric: tabular-nums; color: var(--text-muted); }
			.vgc-cobrir { font-size: 11px; border: 1px solid var(--border-color); border-radius: 999px; padding: 0 7px;
				color: var(--text-muted); }
			.vgc-vazio, .vgc-nada { color: var(--text-muted); text-align: center; padding: 28px 8px; }
			.vgc-nada { padding: 10px 8px; }
			@media (max-width: 767px) {
				.vgc-linha, .vgc-linha.com-posto { grid-template-columns: 56px minmax(0, 1fr) auto; }
				.vgc-linha > :nth-child(4) { grid-column: 2; color: var(--text-muted); }
				.vgc-linha > :nth-child(5) { grid-column: 3; }
				.vgc-linha > .vgc-onde { grid-column: 2 / -1; color: var(--text-muted); }
			}
		</style>`).appendTo(document.head);
	}
})();
