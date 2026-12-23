frappe.ui.form.on("Vigilante", {
	// ─── Setup ─────────────────────────────────────────────────────────────────
	onload(frm) {
		if (frm.is_new() && !frm.doc.status) {
			// status is read-only (system-managed) — set_value is a no-op on read-only
			// fields, so write it directly to guarantee the onboarding state.
			frm.doc.status = "Pre-Adimissão RH";
			frm.refresh_field("status");
		}

		frm.set_query("posto_de_vigilancia", () => ({
			filters: { delegacao: frm.doc.delegacao },
		}));
	},

	refresh(frm) {
		frm.trigger("_aplicar_permissoes");
		frm.trigger("_botoes_aprovacao");
		sigos.danger_btn(frm, "limpar_escala");
		_calcular_idade(frm);
		_colorir_tabs(frm);
		_setup_proximo_btn(frm);
		_render_mini_dash(frm);
		_toggle_posicao(frm);
		_toggle_supervisor(frm);
		_toggle_subsidios_comb(frm);
		_abandono_de_posto(frm);
		_doente(frm);
		_suspenso(frm);
		_marcar_admissao_tardia(frm);

		// Histórico — everything that happened with the guard, on its own page
		if (!frm.is_new()) {
			frm.add_custom_button(__("Ver Histórico"), () => sigos.historico.abrir(frm.doc.name));
		}

		// Ver Escala — only for active guards already assigned to a posto
		if (!frm.is_new() && frm.doc.status === "Activo" && frm.doc.posto_de_vigilancia) {
			frm.add_custom_button(__("Ver Escala"), () => {
				sigos.show_escala_preview({
					posto: frm.doc.posto_de_vigilancia,
					titulo: frm.doc.nome_completo || frm.doc.name,
					destacar: frm.doc.name,   // highlight this guard's row
				});
			}, __("Acções"));
		}

		// Rotacionar — open a new Rotatividade (the form IS the wizard), pre-filled with this guard
		if (!frm.is_new() && frm.doc.status === "Activo") {
			frm.add_custom_button(__("Rotacionar"), () => {
				frappe.route_options = { vigilante: frm.doc.name };
				frappe.new_doc("Rotatividade");
			}, __("Acções"));
		}
	},

	// ─── Field events ──────────────────────────────────────────────────────────
	data_admissao(frm) {
		_marcar_admissao_tardia(frm);
	},

	data_de_nascimento(frm) {
		_calcular_idade(frm);
	},

	nome_completo(frm) {
		_verificar_duplicados(frm);
	},

	numero_documento(frm) {
		_verificar_duplicados(frm);
	},

	mecanografico(frm) {
		_verificar_duplicados(frm);
	},

	// The posto decides the contract (the server does the same on save).
	posto_de_vigilancia(frm) {
		const posto = frm.doc.posto_de_vigilancia;
		const aplicar = (project) => {
			if (frm.doc.posto_de_vigilancia !== posto) return;
			frm.set_value("projecto", project || null);
			frm.trigger("_aplicar_permissoes");
		};
		if (!posto) return aplicar(null);
		frappe.db.get_value("Posto De Vigilancia", posto, "project").then((r) => aplicar((r.message || {}).project));
	},

	delegacao(frm) {
		frm.set_value("posto_de_vigilancia", "");
		frm.set_query("posto_de_vigilancia", () => ({
			filters: { delegacao: frm.doc.delegacao },
		}));
	},

	// ─── Internal triggers ─────────────────────────────────────────────────────
	_aplicar_permissoes(frm) {
		// HR-only section: mecanografico, funcionario, empresa
		const campos_rh = ["mecanografico", "funcionario", "empresa", "motivo_de_admissao"];
		const campos_ops = ["posto_de_vigilancia", "categoria", "tipo_de_vigilante", "regime_do_vigilante", "delegacao"];

		const is_rh  = frappe.user.has_role("Aprovador RH")  || frappe.user.has_role("System Manager") || frappe.user.has_role("SIGOS Manager");
		const is_ops = frappe.user.has_role("Aprovador Operações") || frappe.user.has_role("System Manager") || frappe.user.has_role("SIGOS Manager");

		campos_rh.forEach(f  => frm.set_df_property(f, "read_only", is_rh  ? 0 : 1));
		campos_ops.forEach(f => frm.set_df_property(f, "read_only", is_ops ? 0 : 1));

		// Data de Admissão: editable by RH AND Operações (its own description says
		// so) — Operações needs it open when SIGOS Settings.admissao_automatica_activo
		// lets them create-and-activate a guard end to end without RH ever touching
		// the record, otherwise the auto-filled today() default is stuck read-only.
		frm.set_df_property("data_admissao", "read_only", (is_rh || is_ops) ? 0 : 1);

		_mecanografico_automatico(frm);
		_projecto_editavel(frm, is_ops);

		// funcionario always read-only (system-managed)
		frm.set_df_property("funcionario", "read_only", 1);

		// Regime drives the Escala — once it's SET, changes must go through
		// "Troca De Regime" (which migrates the escala). We only lock it when it
		// already has a value: an empty regime stays editable (and visible) so a
		// guard saved without one — e.g. Pre-Adimissão/Reserva — can still get it
		// assigned. (A read-only Frappe field with no value renders as nothing,
		// which is why an empty regime appeared to "disappear" after the first save.)
		if (!frm.is_new() && frm.doc.regime_do_vigilante) {
			frm.set_df_property("regime_do_vigilante", "read_only", 1);
			frm.set_df_property("regime_do_vigilante", "description",
				__("Para alterar o regime use o documento <b>Troca De Regime</b> — mantém a escala consistente."));
		}
	},

	_botoes_aprovacao(frm) {
		if (frm.is_new()) return;

		// RH: Pre-Adimissão RH → Pre-Adimissão
		if (frappe.user.has_role("Aprovador RH") && frm.doc.status === "Pre-Adimissão RH") {
			frm.add_custom_button(__("Admitir (RH)"), () => _admitir_rh(frm), __("Acções"));
		}

		// Ops: Pre-Adimissão → Activo
		if (frappe.user.has_role("Aprovador Operações") && frm.doc.status === "Pre-Adimissão") {
			frm.add_custom_button(__("Ativar"), () => {
				frappe.confirm(
					__("Confirmar ativação do vigilante?"),
					() => {
						frappe.call({
							method: "frappe.client.set_value",
							args: { doctype: "Vigilante", name: frm.doc.name, fieldname: "status", value: "Activo" },
							callback: () => frm.reload_doc(),
						});
					}
				);
			}, __("Acções"));

			// Straight to Reserva — no posto/regime needed (only Activo requires one,
			// see _validar_status_com_posto), so this skips the old detour of Ativar
			// with a throwaway posto just to immediately bench the guard via Rotatividade.
			frm.add_custom_button(__("Ativar em Reserva"), () => {
				_mudar_estado_op(frm, "colocar_em_reserva", __("Ativar em Reserva"),
					__("Fica empregado e disponível, sem posto."));
			}, __("Acções"));
		}

		// Definir Salário — RH/managers only; works for any employed guard (has Funcionário).
		const pode_rh = frappe.user.has_role("Aprovador RH")
			|| frappe.user.has_role("SIGOS Manager")
			|| frappe.user.has_role("System Manager");
		if (pode_rh && frm.doc.funcionario && frm.doc.status !== "Demitido") {
			frm.add_custom_button(__("Definir Salário"), () => _definir_salario(frm), __("Acções"));
		}

		// Repor Salário Padrão de Reserva — force-align a benched guard's base to
		// SIGOS Settings.salario_base_padrao_reserva, regardless of what they had before.
		if (pode_rh && frm.doc.funcionario && frm.doc.status === "Reserva") {
			frm.add_custom_button(__("Repor Salário Padrão de Reserva"), () => _repor_salario_padrao_reserva(frm), __("Acções"));
		}

		// Operational benching — release posto + escala, keep the guard employed.
		const pode_ops = frappe.user.has_role("Aprovador Operações")
			|| frappe.user.has_role("SIGOS Manager")
			|| frappe.user.has_role("System Manager");

		// Colocar em Reserva: bench an active or suspended guard (Employee stays Active)
		if (pode_ops && ["Activo", "Inactivo"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Colocar em Reserva"), () => {
				_mudar_estado_op(frm, "colocar_em_reserva", __("Colocar em Reserva"),
					__("O vigilante sai do posto e da escala, mas continua empregado e disponível para redistribuição."));
			}, __("Acções"));
		}

		// Inactivar: suspend an active or reserve guard (Employee → Suspended)
		if (pode_ops && ["Activo", "Reserva"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Inactivar"), () => {
				_mudar_estado_op(frm, "inactivar", __("Inactivar Vigilante"),
					__("Sai do posto e da escala; o Funcionário fica <b>Suspenso</b>."));
			}, __("Acções"));
		}
	},
});

// ─── Posição (customer-specific, SIGOS Settings.posicao_no_posto_activo) ──────
// Hidden by default — most customers don't track a per-posto position, so the
// field only shows once the flag is on. Fetched once per session, then cached.
let _posicao_activo = null;
function _toggle_posicao(frm) {
	if (_posicao_activo === null) {
		frappe.db.get_single_value("SIGOS Settings", "posicao_no_posto_activo").then((v) => {
			_posicao_activo = !!v;
			frm.set_df_property("posicao", "hidden", _posicao_activo ? 0 : 1);
		});
	} else {
		frm.set_df_property("posicao", "hidden", _posicao_activo ? 0 : 1);
	}
}

// ─── Número mecanográfico automático (SIGOS Settings.mecanografico_automatico) ─
// Given by the server on admission. A guard admitted before without a number stays
// editable, so RH can type it.
let _mec_auto = null;
function _mecanografico_automatico(frm) {
	if (_mec_auto === null) {
		frappe.xcall("sigos.mecanografico.automatico").then((v) => {
			_mec_auto = !!v;
			if (_mec_auto) _mecanografico_automatico(frm);
		});
		return;
	}
	if (!_mec_auto) return;
	if (frm.is_new()) frm.doc.mecanografico = null;  // e.g. a duplicated form
	if (!frm.doc.mecanografico && frm.doc.funcionario) return;
	frm.set_df_property("mecanografico", "read_only", 1);
	frm.set_df_property("mecanografico", "description",
		frm.doc.mecanografico ? "" : __("Gerado automaticamente na admissão."));
}

// ─── Supervisor (customer-specific, SIGOS Settings.supervisor_activo) ─────────
// Hidden by default — free text, no fixed list (customers use their own naming).
let _supervisor_activo = null;
function _toggle_supervisor(frm) {
	if (_supervisor_activo === null) {
		frappe.db.get_single_value("SIGOS Settings", "supervisor_activo").then((v) => {
			_supervisor_activo = !!v;
			frm.set_df_property("supervisor", "hidden", _supervisor_activo ? 0 : 1);
		});
	} else {
		frm.set_df_property("supervisor", "hidden", _supervisor_activo ? 0 : 1);
	}
}

// ─── Subsídios Combináveis (customer-specific, SIGOS Settings.subsidios_categoria_funcao_activo) ──
// Chefe de Turno / Chefe de Posto / Canino — three independent flags, NOT mutually
// exclusive (a guard can have all three on at once); each drives its own stackable
// earning on the Salary Slip (sigos/payroll_ext/salary_slip_hooks.py). Hidden by
// default like Posição — most customers don't use this.
let _subsidios_comb_activo = null;
const _CAMPOS_SUBSIDIOS_COMB = ["sec_subsidios_comb", "chefe_de_turno", "chefe_de_posto", "col_break_subsidios_comb", "com_cao"];
function _toggle_subsidios_comb(frm) {
	if (_subsidios_comb_activo === null) {
		frappe.db.get_single_value("SIGOS Settings", "subsidios_categoria_funcao_activo").then((v) => {
			_subsidios_comb_activo = !!v;
			_CAMPOS_SUBSIDIOS_COMB.forEach((f) => frm.set_df_property(f, "hidden", _subsidios_comb_activo ? 0 : 1));
		});
	} else {
		_CAMPOS_SUBSIDIOS_COMB.forEach((f) => frm.set_df_property(f, "hidden", _subsidios_comb_activo ? 0 : 1));
	}
}

// ─── Abandono de Posto (sigos/abandono.py) ─────────────────────────────────────
// Detected (daily job flagged a streak, guard still Activo/Reserva): red headline
// with the live streak + "Criar Presunção de Abandono" (Apenas Alerta mode).
// In Abandono (Presunção open): off posto + escala, salary frozen, no faltas —
// headline + Ver Presunção / Registar Regresso (previous posto if it still has
// room, Reserva or a new posto, optionally justified) / Demitir (DEM wizard).
function _abandono_de_posto(frm) {
	if (frm.is_new()) return;
	const pode_ops = frappe.user.has_role("Aprovador Operações")
		|| frappe.user.has_role("Operações SIGOS")
		|| frappe.user.has_role("SIGOS Manager")
		|| frappe.user.has_role("System Manager");
	const fmt = (d) => frappe.datetime.str_to_user(d);
	const abrir = (op) => {
		frappe.route_options = { vigilante: frm.doc.name, abreviatura_op: op };
		frappe.new_doc("Rotatividade");
	};

	_salario_congelado(frm, fmt);

	if (frm.doc.status === "Abandono de Posto") {
		const pres = frm.doc.presuncao_abandono
			? ` — <a href="/app/presuncao-de-abandono/${encodeURIComponent(frm.doc.presuncao_abandono)}">${__("Presunção {0}", [frappe.utils.escape_html(frm.doc.presuncao_abandono)])}</a>`
			: "";
		frm.dashboard.set_headline_alert(
			__("Em <b>Abandono de Posto</b> desde {0}{1} · salário congelado.",
				[fmt(frm.doc.data_inicio_abandono), pres]),
			"red",
		);
		if (frm.doc.presuncao_abandono) {
			frm.add_custom_button(__("Ver Presunção"),
				() => frappe.set_route("Form", "Presuncao De Abandono", frm.doc.presuncao_abandono), __("Acções"));
		}
		if (pode_ops) {
			frm.add_custom_button(__("Registar Regresso"), () => _registar_regresso(frm), __("Acções"));
		}
		// Dismissal goes through the Presunção → Jurista → Processo Disciplinar; only
		// managers keep the manual DEM (admin escape hatch), unless SIGOS Settings
		// allows manual dismissal for everyone.
		if (pode_ops) {
			frappe.call({
				method: "sigos.security_ops.doctype.rotatividade.rotatividade.pode_demitir",
				callback: (r) => {
					if (r.message && frm.doc.status === "Abandono de Posto") {
						frm.add_custom_button(__("Demitir (manual)"), () => abrir("DEM"), __("Acções"));
					}
				},
			});
		}
		return;
	}

	if (!frm.doc.abandono_detectado_em || !["Activo", "Reserva"].includes(frm.doc.status)) return;

	const pintar = (texto, limite) => frm.dashboard.set_headline_alert(
		__("Possível <b>Abandono de Posto</b>: {0} desde {1} (limite: {2}).",
			[texto, fmt(frm.doc.abandono_primeira_falta), limite]),
		"red",
	);
	pintar(__("ausência seguida"), "…");
	frappe.xcall("sigos.abandono.sequencia_vigilante", { vigilante: frm.doc.name })
		.then((r) => { if (r && r.valor) pintar(r.texto, r.limite); });

	if (pode_ops) {
		frm.add_custom_button(__("Criar Presunção de Abandono"), () => frappe.confirm(
			__("Abrir a Presunção de Abandono? O vigilante sai do posto e o salário fica congelado."),
			() => frappe.xcall("sigos.abandono.criar_presuncao_manual", { vigilante: frm.doc.name })
				.then((nome) => {
					frappe.show_alert({ message: __("Presunção {0} aberta.", [nome]), indicator: "red" }, 6);
					frm.reload_doc();
				}),
		), __("Acções"));
	}
}

// ─── Doentes (sigos/doenca.py) ─────────────────────────────────────────────────
// Activo/Reserva: "Marcar Doente" (off posto + escala, Baixa Médica opened).
// Doente: headline + Ver Baixa / Registar Regresso (previous posto if it still has
// room, Reserva, or a new posto via APR). Paid by INSS meanwhile — out of payroll.
const _PAPEIS_DOENCA = ["Aprovador Operações", "Operações SIGOS", "Aprovador RH", "RH Normal",
	"SIGOS Manager", "System Manager"];

function _doente(frm) {
	if (frm.is_new()) return;
	const pode = _PAPEIS_DOENCA.some((r) => frappe.user.has_role(r));
	const fmt = (d) => frappe.datetime.str_to_user(d);

	if (["Activo", "Reserva"].includes(frm.doc.status) && pode) {
		frm.add_custom_button(__("Marcar Doente"), () => {
			const d = new frappe.ui.Dialog({
				title: __("Marcar Doente (Baixa Médica)"),
				fields: [
					{ fieldtype: "HTML", options: `<p class="text-muted" style="margin-bottom:8px">${__(
						"Sai do posto e o salário fica congelado até ao regresso. Até 3 dias paga a empresa; mais, paga o INSS.")}</p>` },
					{ fieldname: "data_inicio", fieldtype: "Date", label: __("Doente desde"), reqd: 1,
						default: frappe.datetime.get_today() },
					{ fieldname: "atestado", fieldtype: "Attach", label: __("Atestado Médico (opcional)") },
					{ fieldname: "observacoes", fieldtype: "Small Text", label: __("Observações") },
				],
				primary_action_label: __("Marcar Doente"),
				primary_action(v) {
					if (v.data_inicio > frappe.datetime.get_today()) {
						frappe.msgprint(__("A data não pode ser no futuro.")); return;
					}
					d.hide();
					frm.call("marcar_doente", {
						data_inicio: v.data_inicio, atestado: v.atestado || null, observacoes: v.observacoes || null,
					}).then(() => frm.reload_doc());
				},
			});
			d.show();
		}, __("Acções"));
	}

	if (frm.doc.status !== "Doente") return;
	frm.dashboard.set_headline_alert(
		__("<b>Doente</b> · Baixa Médica {0} · salário congelado.",
			[frappe.utils.escape_html(frm.doc.baixa_medica || "")]),
		"blue",
	);
	if (frm.doc.baixa_medica) {
		frm.add_custom_button(__("Ver Baixa Médica"),
			() => frappe.set_route("Form", "Baixa Medica", frm.doc.baixa_medica), __("Acções"));
	}
	if (!pode) return;
	frm.add_custom_button(__("Registar Regresso"), () => {
		const abrir = (baixa) => {
			const destinos = [];
			if (baixa && baixa.posto_anterior) {
				destinos.push({ value: "Posto Anterior",
					label: __("Voltar ao posto anterior ({0}) — só se ainda houver vaga", [baixa.posto_anterior]) });
			}
			destinos.push(
				{ value: "Reserva", label: __("Ficar em Reserva") },
				{ value: "Novo Posto", label: __("Atribuir um novo posto (abre a Rotatividade APR)") },
			);
			const d = new frappe.ui.Dialog({
				title: __("Regresso da Baixa Médica"),
				fields: [
					{ fieldname: "destino", fieldtype: "Select", label: __("Destino"), reqd: 1,
						options: destinos, default: destinos[0].value },
					{ fieldname: "data_regresso", fieldtype: "Date", label: __("Data de Regresso"), reqd: 1,
						default: frappe.datetime.get_today(),
						description: baixa ? __("Doente desde {0}.", [fmt(baixa.data_inicio)]) : "" },
					{ fieldname: "atestado", fieldtype: "Attach", label: __("Atestado / Justificação (opcional)") },
					{ fieldname: "observacoes", fieldtype: "Small Text", label: __("Observações") },
				],
				primary_action_label: __("Confirmar Regresso"),
				primary_action(v) {
					if (v.data_regresso > frappe.datetime.get_today()) {
						frappe.msgprint(__("A data de regresso não pode ser no futuro.")); return;
					}
					d.hide();
					frm.call("registar_regresso_doenca", {
						destino: v.destino, data_regresso: v.data_regresso,
						atestado: v.atestado || null, observacoes: v.observacoes || null,
					}).then(() => {
						if (v.destino === "Novo Posto") {
							frappe.route_options = { vigilante: frm.doc.name, abreviatura_op: "APR" };
							frappe.new_doc("Rotatividade");
						} else {
							frm.reload_doc();
						}
					});
				},
			});
			d.show();
		};
		if (frm.doc.baixa_medica) {
			frappe.db.get_value("Baixa Medica", frm.doc.baixa_medica, ["posto_anterior", "data_inicio"])
				.then((r) => abrir(r.message)).catch(() => abrir(null));
		} else {
			abrir(null);
		}
	}, __("Acções"));
}

// ─── Suspensão Preventiva (sigos/suspensao.py) ────────────────────────────────
// Started from a submitted Participação; here: headline + Ver Participação +
// Registar Regresso when the process ends without dismissal.
function _suspenso(frm) {
	if (frm.is_new() || frm.doc.status !== "Suspenso Preventivamente") return;
	const part = frm.doc.participacao_suspensao;
	frm.dashboard.set_headline_alert(
		__("<b>Suspenso preventivamente</b>{0} · aguarda o processo disciplinar.",
			[part ? ` (<a href="/app/participacao/${encodeURIComponent(part)}">${frappe.utils.escape_html(part)}</a>)` : ""]),
		"red",
	);
	if (part) {
		frm.add_custom_button(__("Ver Participação"), () => frappe.set_route("Form", "Participacao", part), __("Acções"));
	}
	const pode = ["Aprovador Operações", "Operações SIGOS", "Jurista", "SIGOS Manager", "System Manager"]
		.some((r) => frappe.user.has_role(r));
	if (!pode || !part) return;
	frm.add_custom_button(__("Registar Regresso"), () => {
		frappe.db.get_value("Participacao", part, ["suspensao_posto", "suspensao_desde", "suspensao_remuneracao"])
			.then((r) => {
				const p = r.message || {};
				const destinos = [];
				if (p.suspensao_posto) {
					destinos.push({ value: "Posto Anterior",
						label: __("Voltar ao posto anterior ({0}) — só se ainda houver vaga", [p.suspensao_posto]) });
				}
				destinos.push(
					{ value: "Reserva", label: __("Ficar em Reserva") },
					{ value: "Novo Posto", label: __("Atribuir um novo posto (abre a Rotatividade APR)") },
				);
				const congelado = p.suspensao_remuneracao === "Salário Congelado";
				const d = new frappe.ui.Dialog({
					title: __("Fim da Suspensão Preventiva"),
					fields: [
						{ fieldtype: "HTML", options: `<p class="text-muted" style="margin-bottom:8px">${__(
							"Use quando o processo terminar sem despedimento.")}</p>` },
						{ fieldname: "destino", fieldtype: "Select", label: __("Destino"), reqd: 1,
							options: destinos, default: destinos[0].value },
						{ fieldname: "data_regresso", fieldtype: "Date", label: __("Data de Regresso"), reqd: 1,
							default: frappe.datetime.get_today() },
						{ fieldname: "pagar_periodo", fieldtype: "Check", label: __("Pagar o período suspenso (salário estava congelado)"),
							default: 1, hidden: congelado ? 0 : 1 },
						{ fieldname: "observacoes", fieldtype: "Small Text", label: __("Observações") },
					],
					primary_action_label: __("Confirmar"),
					primary_action(v) {
						if (v.data_regresso > frappe.datetime.get_today()) { frappe.msgprint(__("A data não pode ser no futuro.")); return; }
						d.hide();
						frm.call("registar_regresso_suspensao", {
							destino: v.destino, data_regresso: v.data_regresso,
							pagar_periodo: v.pagar_periodo ? 1 : 0, observacoes: v.observacoes || null,
						}).then(() => {
							if (v.destino === "Novo Posto") {
								frappe.route_options = { vigilante: frm.doc.name, abreviatura_op: "APR" };
								frappe.new_doc("Rotatividade");
							} else {
								frm.reload_doc();
							}
						});
					},
				});
				d.show();
			});
	}, __("Acções"));
}

// Congelar Salário (RH): only for guards in Abandono de Posto; frozen guards are
// left out of Payroll Entries until the freeze is lifted (by hand here, or
// automatically on Registar Regresso / Demissão).
function _salario_congelado(frm, fmt) {
	const pode_rh = ["Aprovador RH", "RH Normal", "SIGOS Manager", "System Manager"]
		.some((r) => frappe.user.has_role(r));
	if (frm.doc.salario_congelado) {
		frm.dashboard.add_comment(
			__("<b>Salário congelado</b> desde {0} — fora das Payroll Entries até ser descongelado. Motivo: {1}",
				[fmt(frm.doc.salario_congelado_desde), frappe.utils.escape_html(frm.doc.salario_congelado_motivo || "—")]),
			"blue", true,
		);
		if (pode_rh) {
			frm.add_custom_button(__("Descongelar Salário"), () => {
				frappe.prompt(
					[{ fieldname: "motivo", fieldtype: "Small Text", label: __("Motivo (opcional)") }],
					(v) => frm.call("descongelar_salario", { motivo: v.motivo || null }).then((r) => {
						if (r.message) frappe.msgprint({ message: r.message, title: __("Salário Descongelado"), indicator: "blue" });
						frm.reload_doc();
					}),
					__("Descongelar Salário"), __("Descongelar"),
				);
			}, __("Acções"));
		}
		return;
	}
	if (pode_rh && ["Abandono de Posto", "Doente", "Suspenso Preventivamente"].includes(frm.doc.status)) {
		frm.add_custom_button(__("Congelar Salário"), () => {
			frappe.prompt(
				[
					{ fieldtype: "HTML", options: `<p class="text-muted">${__("Fica fora das folhas de salário até ser descongelado.")}</p>` },
					{ fieldname: "motivo", fieldtype: "Small Text", label: __("Motivo"), reqd: 1 },
				],
				(v) => frm.call("congelar_salario", { motivo: v.motivo }).then(() => frm.reload_doc()),
				__("Congelar Salário"), __("Congelar"),
			);
		}, __("Acções"));
	}
}

// The guard came back: previous posto (only if it is still active and has room —
// the slot became a Vaga), Reserva, or a new posto (APR wizard). The salary is
// unfrozen (pay restarts today; the abandono period stays unpaid). A justification
// files a Justificacao De Faltas: the faltas before the limit are cleared and the
// férias withheld for them come back. The open Presunção closes as "Regressou".
function _registar_regresso(frm) {
	if (!frm.doc.presuncao_abandono) { _dialogo_regresso(frm, null); return; }
	frappe.db.get_value("Presuncao De Abandono", frm.doc.presuncao_abandono, "posto_de_vigilancia")
		.then((r) => _dialogo_regresso(frm, (r.message || {}).posto_de_vigilancia || null))
		.catch(() => _dialogo_regresso(frm, null));
}

function _dialogo_regresso(frm, postoAnterior) {
	const desde = frm.doc.abandono_inicio_ausencia || frm.doc.abandono_primeira_falta
		|| frm.doc.data_inicio_abandono;
	const ontem = frappe.datetime.add_days(frappe.datetime.get_today(), -1);
	const destinos = [];
	if (postoAnterior) {
		destinos.push({ value: "Posto Anterior",
			label: __("Voltar ao posto anterior ({0}) — só se ainda houver vaga", [postoAnterior]) });
	}
	destinos.push(
		{ value: "Reserva", label: __("Ficar em Reserva") },
		{ value: "Novo Posto", label: __("Atribuir um novo posto (abre a Rotatividade APR)") },
	);
	const d = new frappe.ui.Dialog({
		title: __("Registar Regresso"),
		fields: [
			{ fieldtype: "HTML", options: `<p class="text-muted" style="margin-bottom:8px">${
				__("Volta a ser pago a partir de hoje. O período em abandono não é pago.")}</p>` },
			{ fieldname: "destino", fieldtype: "Select", label: __("Destino"), reqd: 1,
				options: destinos, default: destinos[0].value },
			{ fieldtype: "Section Break" },
			{ fieldname: "justificado", fieldtype: "Check",
				label: __("Apresentou justificação (limpa as faltas e repõe as férias)") },
			{ fieldname: "justificar_desde", fieldtype: "Date", label: __("Justificar desde"),
				default: desde, depends_on: "eval:doc.justificado",
				description: __("Por defeito, a primeira falta da sequência.") },
			{ fieldname: "justificar_ate", fieldtype: "Date", label: __("Justificar até"),
				default: ontem, depends_on: "eval:doc.justificado",
				description: __("As faltas fora deste período continuam descontadas.") },
			{ fieldname: "doenca", fieldtype: "Check", label: __("Doença (atestado médico)"),
				depends_on: "eval:doc.justificado",
				description: __("As faltas ficam limpas; até 3 dias pagos pela empresa, 4 ou mais pagos pelo INSS (descontados).") },
			{ fieldname: "justificativo", fieldtype: "Attach", label: __("Justificativo"),
				depends_on: "eval:doc.justificado" },
			{ fieldname: "observacoes", fieldtype: "Small Text", label: __("Observações da Justificação"),
				depends_on: "eval:doc.justificado" },
			{ fieldtype: "Section Break" },
			{ fieldname: "motivo", fieldtype: "Small Text", label: __("Motivo / Notas (opcional)") },
		],
		primary_action_label: __("Confirmar Regresso"),
		primary_action(vals) {
			if (vals.justificado && vals.justificar_desde && vals.justificar_ate
				&& vals.justificar_desde > vals.justificar_ate) {
				frappe.msgprint(__("<b>Justificar desde</b> tem de ser anterior a <b>Justificar até</b>."));
				return;
			}
			if (vals.justificado && vals.justificar_ate && vals.justificar_ate > ontem) {
				frappe.msgprint(__("<b>Justificar até</b> não pode passar de ontem — o vigilante regressa hoje."));
				return;
			}
			d.hide();
			frm.call("registar_regresso", {
				motivo: (vals.motivo || "").trim() || null,
				justificado: vals.justificado ? 1 : 0,
				justificar_desde: vals.justificado ? vals.justificar_desde : null,
				justificar_ate: vals.justificado ? vals.justificar_ate : null,
				doenca: vals.justificado && vals.doenca ? 1 : 0,
				justificativo: vals.justificado ? vals.justificativo : null,
				observacoes: vals.justificado ? vals.observacoes : null,
				destino: vals.destino,
			}).then((r) => {
				const j = r.message && r.message.justificacao;
				if (j) {
					frappe.show_alert({
						message: j.submetida
							? __("Justificação {0} registada — dias perdoados.", [j.name])
							: __("Justificação {0} criada — pendente de aprovação do RH.", [j.name]),
						indicator: j.submetida ? "green" : "orange",
					}, 8);
				}
				if (vals.destino === "Novo Posto") {
					frappe.route_options = { vigilante: frm.doc.name, abreviatura_op: "APR" };
					frappe.new_doc("Rotatividade");
				} else {
					frm.reload_doc();
				}
			});
		},
	});
	d.show();
}

// ─── Operational state change (Reserva / Inactivo) ────────────────────────────
// Single dialog: shows the consequence + an optional reason, then calls the
// whitelisted controller method which releases the posto and saves.
function _mudar_estado_op(frm, metodo, titulo, aviso) {
	const d = new frappe.ui.Dialog({
		title: titulo,
		fields: [
			{ fieldtype: "HTML", options: `<p class="text-muted" style="margin-bottom:8px">${aviso}</p>` },
			{ fieldname: "motivo", fieldtype: "Small Text", label: __("Motivo (opcional)") },
		],
		primary_action_label: __("Confirmar"),
		primary_action(vals) {
			d.hide();
			frm.call(metodo, { motivo: (vals.motivo || "").trim() || null })
				.then(() => frm.reload_doc());
		},
	});
	d.show();
}

// ─── Definir Salário ──────────────────────────────────────────────────────────
// Shared dialog/flow (sigos.quick_docs, sigos/public/js/sigos_quick_docs.js) — also
// used by the Employee "Painel RH 360" deck and the Diretório de Colaboradores page.
function _definir_salario(frm) {
	sigos.quick_docs.definir_salario(frm.doc.name, () => frm.reload_doc(), frm.doc.salario_base_manual);
}

// ─── Repor Salário Padrão de Reserva ───────────────────────────────────────────
function _repor_salario_padrao_reserva(frm) {
	frappe.confirm(
		__("Repor o salário base para o <b>Salário Base Padrão para Reserva</b>? Substitui o valor actual."),
		() => {
			frappe.xcall("sigos.api.repor_salario_padrao_reserva", { vigilante: frm.doc.name }).then((r) => {
				frappe.show_alert({
					message: __("Salário base reposto: {0}", [format_currency((r && r.base) || 0)]),
					indicator: "green",
				}, 6);
				frm.reload_doc();
			});
		}
	);
}

// ─── Mini-dash: operational readiness at a glance, above the tabs ──────────────
// Shows the data the rest of the system depends on (Escala, Ausências, payroll).
// Missing-but-required values render LIGHT RED so gaps jump out. Required set
// depends on status — a Reserva guard has no posto/escala by design (neutral),
// Demitido/Inactivo require nothing.

const _DASH_REQ = {
	"Activo":           ["posto_de_vigilancia", "regime_do_vigilante", "categoria", "delegacao", "mecanografico", "data_admissao"],
	"Pre-Adimissão":    ["posto_de_vigilancia", "regime_do_vigilante", "categoria", "delegacao", "mecanografico", "data_admissao"],
	"Pre-Adimissão RH": ["delegacao", "categoria", "data_admissao"],
	"Reserva":          ["categoria", "delegacao", "mecanografico", "data_admissao"],
	"Abandono de Posto": ["categoria", "delegacao", "mecanografico", "data_admissao"],
	"Doente": ["categoria", "delegacao", "mecanografico", "data_admissao"],
	"Suspenso Preventivamente": ["categoria", "delegacao", "mecanografico", "data_admissao"],
};
const _DASH_STATUS_CLS = {
	"Activo": "vigd-st-on", "Reserva": "vigd-st-res",
	"Pre-Adimissão": "vigd-st-pre", "Pre-Adimissão RH": "vigd-st-pre",
	"Inactivo": "vigd-st-off", "Demitido": "vigd-st-dem",
	"Abandono de Posto": "vigd-st-abd",
	"Doente": "vigd-st-doe",
	"Suspenso Preventivamente": "vigd-st-sus",
};
const _DASH_PER_CLS = { "Manhã": "cell-manha", "Noite": "cell-noite", "Tarde": "cell-tarde" };

function _render_mini_dash(frm) {
	_inject_dash_css();
	frm.$wrapper.find(".sigos-vig-dash").remove();
	if (frm.is_new()) return;

	const req = new Set(_DASH_REQ[frm.doc.status] || []);
	const esc = frappe.utils.escape_html;

	const cell = (lbl, valor, opts = {}) => {
		const falta = opts.req && !valor;
		const html = opts.html || (valor ? esc(valor) : (falta ? __("Não definido") : "—"));
		return `<div class="vigd-cell ${falta ? "is-missing" : ""}" ${opts.attr || ""}>
			<span class="vigd-lbl">${lbl}</span>
			<span class="vigd-val">${html}</span>
		</div>`;
	};

	const stCls = _DASH_STATUS_CLS[frm.doc.status] || "vigd-st-off";
	let postoOpts = { req: req.has("posto_de_vigilancia") };
	if (frm.doc.status === "Reserva" && !frm.doc.posto_de_vigilancia) {
		postoOpts = { html: `<span class="vigd-dim">${__("Reserva — sem posto")}</span>` };
	} else if (frm.doc.status === "Suspenso Preventivamente") {
		postoOpts = { html: `<span class="vigd-dim">${__("Suspenso — sem posto (aguarda processo)")}</span>` };
	} else if (frm.doc.status === "Doente") {
		postoOpts = { html: `<span class="vigd-dim">${__("Doente — sem posto (Baixa Médica)")}</span>` };
	} else if (frm.doc.status === "Abandono de Posto" && !frm.doc.posto_de_vigilancia) {
		postoOpts = { html: `<span class="vigd-dim">${__("Abandono — da Reserva")}</span>` };
	}

	const cobridorBadge = frm.doc.cobertura_de_posto_activa
		? ` <span class="vigd-cobertura-badge" title="${esc(__("A cobrir outro colega — ver {0}", [frm.doc.cobertura_de_posto_activa]))}">${esc(__("Cobridor"))}</span>`
		: "";

	const $dash = $(`
		<div class="sigos-vig-dash">
			${cell(__("Estado"), null, { html: `<span class="vigd-st ${stCls}">${esc(frm.doc.status || "-")}</span>${cobridorBadge}<span data-vigd="coberto"></span>` })}
			${cell(__("Posto"), frm.doc.posto_de_vigilancia, postoOpts)}
			${cell(__("Regime"), frm.doc.regime_do_vigilante, { req: req.has("regime_do_vigilante") })}
			${cell(__("Categoria"), frm.doc.categoria, { req: req.has("categoria") })}
			${cell(__("Delegação"), frm.doc.delegacao, { req: req.has("delegacao") })}
			${cell(__("Mecanográfico"), frm.doc.mecanografico, { req: req.has("mecanografico") })}
			${cell(__("Admissão"), frm.doc.data_admissao ? frappe.datetime.str_to_user(frm.doc.data_admissao) : null, { req: req.has("data_admissao") })}
			${cell(__("Escala Hoje"), null, { html: `<span class="vigd-dim">…</span>`, attr: 'data-vigd="hoje"' })}
			${cell(__("Faltas (mês)"), null, { html: `<span class="vigd-dim">…</span>`, attr: 'data-vigd="faltas"' })}
		</div>`);

	(frm.layout?.wrapper ? $(frm.layout.wrapper) : frm.$wrapper.find(".form-layout")).prepend($dash);

	// Async stats — monthly faltas (payroll single source) + today's shift
	frappe.call({ method: "sigos.api.get_vigilante_dash", args: { vigilante: frm.doc.name } }).then(r => {
		const d = r.message || {};
		const $hoje = $dash.find('[data-vigd="hoje"] .vigd-val');
		const $faltas = $dash.find('[data-vigd="faltas"] .vigd-val');

		const ativo = frm.doc.status === "Activo";
		if (d.hoje) {
			if (d.hoje.e_folga) $hoje.html(`<span class="vigd-chip cell-folga">${__("Folga")}</span>`);
			else $hoje.html(`<span class="vigd-chip ${_DASH_PER_CLS[d.hoje.periodo] || "cell-folga"}">${esc(d.hoje.turno || "")}</span>`);
		} else if (d.sem_escala) {
			$hoje.html(`<span class="vigd-dim">${__("Não tem (faltas pelo RH)")}</span>`);
		} else if (ativo && frm.doc.posto_de_vigilancia) {
			// active + posto but no row today = not in any active escala — that's a gap
			$hoje.html(`<span class="vigd-warn">${__("Sem escala")}</span>`);
			$hoje.closest(".vigd-cell").addClass("is-warn");
		} else {
			$hoje.html(`<span class="vigd-dim">—</span>`);
		}

		const n = d.faltas_mes || 0;
		$faltas.html(`<span class="vigd-n ${n ? "vigd-n-warn" : ""}">${n}</span>`);

		if (d.cobertura_coberto) {
			$dash.find('[data-vigd="coberto"]').html(
				` <span class="vigd-cobertura-badge" title="${esc(__("Ver {0}", [d.cobertura_coberto.name]))}">`
				+ `${esc(__("Posto coberto por {0}", [d.cobertura_coberto.vigilante_cobridor]))}</span>`
			);
		}
	});
}

function _inject_dash_css() {
	if (document.getElementById("sigos-vig-dash-css")) return;
	const css = `
.sigos-vig-dash {
	display: grid; grid-template-columns: repeat(auto-fit, minmax(118px, 1fr)); gap: 1px;
	margin: 2px 0 14px; border: 1px solid #e4e8ec; border-radius: 12px; overflow: hidden;
	background: #e4e8ec; box-shadow: 0 1px 3px rgba(0,0,0,.05);
}
.vigd-cell { background: #fff; padding: 9px 12px; display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.vigd-lbl { font-size: .64em; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; color: #9aa2aa; white-space: nowrap; }
.vigd-val { font-size: .9em; font-weight: 700; color: #1a3a5c; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-family: var(--sigos-display, system-ui); }
.vigd-cell.is-missing { background: #fdecef; box-shadow: inset 0 0 0 1px #f5c2c9; }
.vigd-cell.is-missing .vigd-lbl { color: #b02a37; }
.vigd-cell.is-missing .vigd-val { color: #b02a37; font-weight: 600; font-style: italic; }
.vigd-cell.is-warn { background: #fff8e6; box-shadow: inset 0 0 0 1px #ffe08a; }
.vigd-warn { color: #8a6d1a; font-weight: 700; }
.vigd-dim { color: #aeb7c0; font-weight: 500; }
.vigd-st { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: .82em; }
.vigd-st-on  { background: #d1e7dd; color: #0f5132; }
.vigd-st-res { background: #dbeafe; color: #1e429f; }
.vigd-st-pre { background: #fff3cd; color: #856404; }
.vigd-st-off { background: #e2e3e5; color: #41464b; }
.vigd-st-dem { background: #f8d7da; color: #842029; }
.vigd-st-abd { background: #ffe5d0; color: #9a3412; }
.vigd-st-doe { background: #e0ecff; color: #1e40af; }
.vigd-st-sus { background: #f3e8ff; color: #6b21a8; }
.vigd-cobertura-badge { display: inline-block; margin-left: 6px; padding: 2px 10px; border-radius: 999px;
  font-size: .82em; font-weight: 600; background: #fff3cd; color: #856404; }
.vigd-chip { display: inline-block; padding: 2px 10px; border-radius: 999px; color: #fff; font-size: .82em; font-weight: 700; }
.vigd-n { font-size: 1.25em; }
.vigd-n-warn { color: #b8860b; }
`;
	const s = document.createElement("style");
	s.id = "sigos-vig-dash-css";
	s.textContent = css;
	document.head.appendChild(s);
}

// ─── Possible-duplicate hint (fuzzy name + exact document number) ────────────
// Debounced live lookup as RH/Ops types the name — catches the common failure
// mode of re-entering an existing guard under a slightly different spelling
// ("Dercio Anselmo" vs. the existing "Dercio Anselmo Bobo"). Purely advisory:
// never blocks save, just links to the likely match. Server side in
// sigos.api.buscar_vigilantes_similares; the exact-document-number case is
// also re-checked non-blockingly on save itself (vigilante.py, catches
// API/Data Import too).
let _dup_timer = null;
function _verificar_duplicados(frm) {
	clearTimeout(_dup_timer);
	frm.$wrapper.find(".sigos-vig-dup-warn").remove();

	const nome = (frm.doc.nome_completo || "").trim();
	const temNome = nome.split(/\s+/).filter(Boolean).length >= 2; // need at least 2 name parts for the fuzzy hint to bother
	// numero_documento/mecanografico are exact-match lookups — worth checking even
	// while the name itself is still too short (e.g. RH keys the mecanográfico first).
	if (!temNome && !frm.doc.numero_documento && !frm.doc.mecanografico) return;

	_dup_timer = setTimeout(() => {
		frappe.call({
			method: "sigos.api.buscar_vigilantes_similares",
			args: {
				nome,
				numero_documento: frm.doc.numero_documento || null,
				mecanografico: frm.doc.mecanografico || null,
				excluir: frm.is_new() ? null : frm.doc.name,
			},
		}).then((r) => _render_duplicados(frm, r.message || {}));
	}, 600);
}

function _render_duplicados(frm, data) {
	frm.$wrapper.find(".sigos-vig-dup-warn").remove();

	const porDoc = data.por_documento || [];
	const porMec = data.por_mecanografico || [];
	const exactos = new Set([...porDoc.map((r) => r.name), ...porMec.map((r) => r.name)]);
	const porNome = (data.por_nome || []).filter((r) => !exactos.has(r.name));
	if (!porDoc.length && !porMec.length && !porNome.length) return;

	_inject_dup_css();
	const esc = frappe.utils.escape_html;

	const linha = (r, badge) => `
		<div class="sigos-dup-row" data-name="${esc(r.name)}">
			<span class="sigos-dup-nome">${esc(r.nome_completo)}</span>
			<span class="sigos-dup-meta">${esc(r.name)} · ${esc(r.status || "")}${r.delegacao ? " · " + esc(r.delegacao) : ""}</span>
			${badge ? `<span class="sigos-dup-badge">${badge}</span>` : ""}
		</div>`;

	// mecanografico is a HARD block on save (see vigilante.py
	// _bloquear_mecanografico_duplicado) — numero_documento stays advisory-only,
	// like the fuzzy name hint, so the wording only promises "won't save" for the
	// mecanografico case.
	const linhas = porMec.map((r) => linha(r, __("Mesmo Nº Mecanográfico"))).join("")
		+ porDoc.map((r) => linha(r, __("Mesmo Documento"))).join("")
		+ porNome.map((r) => linha(r, null)).join("");

	let titulo;
	if (porMec.length) {
		titulo = __("Já existe um vigilante com este número mecanográfico — não será possível guardar até corrigir:");
	} else if (porDoc.length) {
		titulo = __("Já existe um vigilante com o mesmo número de documento:");
	} else {
		titulo = __("Possível duplicado — nome semelhante a vigilante(s) já existente(s):");
	}

	const $warn = $(`
		<div class="sigos-vig-dup-warn ${(porDoc.length || porMec.length) ? "is-forte" : ""}">
			<div class="sigos-dup-title">⚠ ${titulo}</div>
			${linhas}
		</div>`);

	$warn.find(".sigos-dup-row").on("click", function () {
		frappe.set_route("Form", "Vigilante", $(this).data("name"));
	});

	const $campo = frm.get_field("nome_completo") && frm.get_field("nome_completo").$wrapper;
	if ($campo && $campo.length) $campo.after($warn);
	else (frm.layout?.wrapper ? $(frm.layout.wrapper) : frm.$wrapper.find(".form-layout")).prepend($warn);
}

function _inject_dup_css() {
	if (document.getElementById("sigos-vig-dup-css")) return;
	const css = `
.sigos-vig-dup-warn { margin: 8px 0 14px; padding: 10px 14px; border-radius: 10px;
	background: #fff8e6; border: 1px solid #ffe08a; }
.sigos-vig-dup-warn.is-forte { background: #fdecef; border-color: #f5c2c9; }
.sigos-dup-title { font-weight: 700; font-size: .84em; color: #8a6d1a; margin-bottom: 6px; }
.sigos-vig-dup-warn.is-forte .sigos-dup-title { color: #b02a37; }
.sigos-dup-row { display: flex; align-items: center; gap: 8px; padding: 4px 0; cursor: pointer; font-size: .86em; }
.sigos-dup-row:hover .sigos-dup-nome { text-decoration: underline; }
.sigos-dup-nome { font-weight: 600; color: #1a3a5c; }
.sigos-dup-meta { color: #6b7280; }
.sigos-dup-badge { margin-left: auto; padding: 1px 8px; border-radius: 999px; font-size: .72em;
	font-weight: 700; background: #f5c2c9; color: #842029; white-space: nowrap; }
`;
	const s = document.createElement("style");
	s.id = "sigos-vig-dup-css";
	s.textContent = css;
	document.head.appendChild(s);
}

// ─── Wizard footer: Anterior / Próximo / Guardar at the bottom of the form ────
function _setup_proximo_btn(frm) {
	// Remove any prior footer to avoid duplicates on re-render
	frm.$wrapper.find(".sigos-wizard-nav").remove();
	if (!frm.is_new()) return;

	const $footer = $(`
		<div class="sigos-wizard-nav">
			<button class="sigos-wz-btn sigos-wz-prev">‹ ${__("Anterior")}</button>
			<div class="sigos-wz-steps"></div>
			<button class="sigos-wz-btn sigos-wz-next"></button>
		</div>`);

	// Sits at the bottom of the form body, below the tab content
	(frm.layout?.wrapper ? $(frm.layout.wrapper) : frm.$wrapper.find(".form-layout")).append($footer);

	const tabs = () => _form_tab_links(frm);
	const activeIdx = () => { const $t = tabs(); return Math.max(0, $t.index($t.filter(".active"))); };

	const update = () => {
		const $t = tabs();
		if ($t.length < 2) { $footer.hide(); return; }
		$footer.show();
		const idx = activeIdx();
		const last = idx >= $t.length - 1;

		$footer.find(".sigos-wz-prev").prop("disabled", idx === 0);
		$footer.find(".sigos-wz-next")
			.text(last ? __("Guardar") + " ✓" : __("Próximo") + " ›")
			.toggleClass("is-save", last);

		const dots = $t.map((i) =>
			`<span class="sigos-wz-dot ${i === idx ? "active" : ""} ${i < idx ? "done" : ""}"></span>`
		).get().join("");
		$footer.find(".sigos-wz-steps").html(
			`${dots}<span class="sigos-wz-label">${$t.eq(idx).text().trim()}</span>`
		);
	};

	$footer.find(".sigos-wz-prev").on("click", () => {
		const $t = tabs(), idx = activeIdx();
		if (idx > 0) { $t.eq(idx - 1).trigger("click"); frappe.utils.scroll_to(0); }
	});
	$footer.find(".sigos-wz-next").on("click", () => {
		const $t = tabs(), idx = activeIdx();
		if (idx >= $t.length - 1) { frm.save(); }
		else { $t.eq(idx + 1).trigger("click"); frappe.utils.scroll_to(0); }
	});

	// Keep footer in sync when the user clicks tabs directly
	tabs().off("click.sigoswz").on("click.sigoswz", () => setTimeout(update, 60));

	update();
}

function _form_tab_links(frm) {
	// Cover Frappe v15 selector variants
	return $(frm.wrapper).find(
		".form-tabs-list .nav-link, .form-tabs .nav-link, .nav-tabs .nav-link"
	);
}

// ─── Tab colours (Operacional = blue, RH = orange) ───────────────────────────
function _colorir_tabs(frm) {
	// Tabs render asynchronously; wait one tick then apply classes
	setTimeout(() => {
		$(frm.wrapper).find(".tab-link, .nav-link").each(function () {
			const label = $(this).text().trim();
			$(this).removeClass("sigos-tab-ops sigos-tab-rh");
			if (label === __("Dados Operacionais")) {
				$(this).addClass("sigos-tab-ops");
			} else if (label === __("Dados RH")) {
				$(this).addClass("sigos-tab-rh");
			}
		});
	}, 150);
}

// ─── Age calculator ──────────────────────────────────────────────────────────
function _calcular_idade(frm) {
	const val = frm.doc.data_de_nascimento
		? _idade_de_dob(frm.doc.data_de_nascimento)
		: null;
	// set_value ignores read_only fields — write directly then refresh
	frm.doc.idade = val;
	frm.refresh_field("idade");
}

function _idade_de_dob(dob_str) {
	const dob  = new Date(dob_str);
	const hoje = new Date();
	let idade  = hoje.getFullYear() - dob.getFullYear();
	const m    = hoje.getMonth() - dob.getMonth();
	if (m < 0 || (m === 0 && hoje.getDate() < dob.getDate())) idade--;
	return idade;
}

// Projecto comes from the posto; open only without a posto or when the posto has no contract.
function _projecto_editavel(frm, pode) {
	const posto = frm.doc.posto_de_vigilancia;
	const abrir = (sim) => frm.set_df_property("projecto", "read_only", sim ? 0 : 1);
	abrir(pode && !posto);
	if (!pode || !posto) return;
	Promise.all([
		frappe.db.get_value("Posto De Vigilancia", posto, "project"),
		frappe.xcall("sigos.security_ops.doctype.vigilante.vigilante.projecto_desbloqueado"),
	]).then(([r, desbloqueado]) => {
		if (frm.doc.posto_de_vigilancia === posto) abrir(desbloqueado || !(r.message || {}).project);
	});
}

// ─── Admissão tardia — dedução de Uniforme ─────────────────────────────────────
// Admission dated before the current payroll period (guard hired earlier, keyed
// in late): RH must decide whether the automatic Uniforme deduction is created,
// with a mandatory reason when not. The server enforces it too
// (_validar_uniforme_admissao_tardia); this only shows the fields / asks up front.

function _admissao_tardia(frm) {
	if (frm.doc.funcionario || !frm.doc.data_admissao) return Promise.resolve(false);
	return frappe.xcall("sigos.security_ops.doctype.vigilante.vigilante.admissao_tardia",
		{ data_admissao: frm.doc.data_admissao });
}

function _marcar_admissao_tardia(frm) {
	_admissao_tardia(frm).then((tardia) => {
		frm.doc.__admissao_tardia = tardia ? 1 : 0;
		frm.refresh_field("uniforme_admissao_tardia");
	});
}

function _admitir_rh(frm) {
	const admitir = (extra) => frappe.call({
		method: "frappe.client.set_value",
		args: {
			doctype: "Vigilante", name: frm.doc.name,
			fieldname: Object.assign({ status: "Pre-Adimissão" }, extra || {}),
		},
		callback: () => frm.reload_doc(),
	});

	_admissao_tardia(frm).then((tardia) => {
		if (!tardia) {
			frappe.confirm(__("Confirmar admissão pelo RH? Será criado o registo de Funcionário."), () => admitir());
			return;
		}
		const d = new frappe.ui.Dialog({
			title: __("Admitir (RH) — Admissão Tardia"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p>${__("A Data de Admissão ({0}) é anterior ao período de folha actual. Confirme se a dedução automática de Uniforme deve ser criada.",
						[frappe.datetime.str_to_user(frm.doc.data_admissao)])}</p>`,
				},
				{
					fieldname: "decisao", fieldtype: "Select", label: __("Dedução de Uniforme"), reqd: 1,
					options: ["", "Criar Dedução", "Não Criar"],
				},
				{
					fieldname: "motivo", fieldtype: "Small Text", label: __("Motivo"),
					depends_on: "eval:doc.decisao == 'Não Criar'",
					mandatory_depends_on: "eval:doc.decisao == 'Não Criar'",
				},
			],
			primary_action_label: __("Admitir"),
			primary_action: (v) => {
				d.hide();
				admitir({
					uniforme_admissao_tardia: v.decisao,
					motivo_sem_uniforme: v.decisao === "Não Criar" ? v.motivo : null,
				});
			},
		});
		d.show();
	});
}
