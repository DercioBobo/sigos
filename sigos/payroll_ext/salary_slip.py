"""
Salary Slip override (hooks.override_doctype_class): earnings that don't count for INSS
and/or IRPS, ticked per Salary Component (Não Sujeito a INSS / Não Sujeito a IRPS).

INSS and IRPS stay formulas in the Salary Structure; this only gives them the totals to
leave out:

    INSS:  (gross_pay - custom_nao_sujeito_inss) * 0.03
    IRPS:  on custom_taxable_earnings (= gross_pay - custom_nao_sujeito_irps)

HRMS calculates earnings -> gross_pay -> deductions. The totals must be set right before
the deductions, once every earning is known — SIGOS's own rows and the Salary Structure's.
A before_validate step would be too early for the latter.
"""

import frappe
from frappe.utils import cint, flt
from hrms.payroll.doctype.salary_slip.salary_slip import SalarySlip


class SIGOSSalarySlip(SalarySlip):
	def calculate_component_amounts(self, component_type):
		if component_type == "deductions":
			self._calcular_nao_sujeitos()
		super().calculate_component_amounts(component_type)

	def _calcular_nao_sujeitos(self):
		inss, irps = 0.0, 0.0
		isencoes = _isencoes({d.salary_component for d in self.earnings if d.salary_component})
		for d in self.earnings:
			isencao = isencoes.get(d.salary_component)
			if not isencao or d.do_not_include_in_total:  # not in gross_pay — nothing to leave out
				continue
			# Same amount gross_pay counted for this row (get_component_totals).
			valor = flt(self.get_amount_based_on_payment_days(d)[0])
			if cint(isencao.custom_nao_sujeito_inss):
				inss += valor
			if cint(isencao.custom_nao_sujeito_irps):
				irps += valor
		self.custom_nao_sujeito_inss = flt(inss, 2)
		self.custom_nao_sujeito_irps = flt(irps, 2)
		self.custom_taxable_earnings = flt(flt(self.gross_pay) - irps, 2)


def _isencoes(componentes):
	"""{component: its two exemption flags}. Errors are not swallowed: a slip that taxes
	the wrong amount must not be saved quietly."""
	if not componentes or not frappe.get_meta("Salary Component").has_field("custom_nao_sujeito_inss"):
		return {}
	return {
		c.name: c
		for c in frappe.get_all(
			"Salary Component",
			filters={"name": ["in", list(componentes)]},
			fields=["name", "custom_nao_sujeito_inss", "custom_nao_sujeito_irps"],
		)
	}
