def execute():
	"""Guards whose faltas RH marks (ADC, Secretária…) no longer have an escala: take the
	existing ones off theirs. Past days stay as history."""
	from sigos.security_ops.doctype.escala_do_vigilante.escala_do_vigilante import (
		retirar_faltas_pelo_rh_das_escalas,
	)
	retirar_faltas_pelo_rh_das_escalas()
