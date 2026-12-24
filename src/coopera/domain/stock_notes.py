# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Textos que ligam uma movimentação de estoque ao que a causou em outra estação (S-01, 24/12/2026).

Autorizações de custódia e entregas de venda ficam só na estação que as registrou; as movimentações de
estoque chegam a todas. Estes textos são lidos de volta para reconhecer o que foi feito lá: mudar um
deles faz a outra estação deixar de reconhecer.
"""

RELEASE_REFERENCE = "CUSTODY_AUTHORIZATION"
REVOKE_REFERENCE = "CUSTODY_AUTHORIZATION_REVOKE"
OWNER_SEPARATOR = " — "  # a observação da liberação termina com o nome do cooperado

DELIVERY_NOTE = "Entrega parcial da venda"
RETURN_NOTE = "Devolução da venda"
REJECTION_NOTE = "Retorno ao estoque de quantidade recusada na entrega"
