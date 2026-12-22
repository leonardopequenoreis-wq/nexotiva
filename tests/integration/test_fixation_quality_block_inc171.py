# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 171 — fixação de preço sobre lote com laudo reprovado (N12b do segundo agente).

DECISÃO (13/12/2026, responsável pelo produto: "Bloquear como custódia"): a fixação de preço segue a
mesma regra da liberação da custódia (Inc 122). Com autorização de custódia, vale o lote da
autorização e o laudo é conferido de novo na hora de fixar (um laudo revisto para REPROVADO depois da
autorização bloqueia). Sem autorização, mas com recebimento, vale o laudo mais recente daquele lote.
Fixação sem autorização e sem recebimento não é afetada.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from coopera.application.dtos import MemberCreateDTO, PriceFixationCreateDTO
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import CustodyAuthorizationStatus, QualityVerdict
from tests.integration.test_quality_rejection_blocks_custody import (
    _authorize,
    _inspect,
    _receive,
    _setup,
)


def _fix(svcs, member, product, *, auth_id=None, receiving_id=None, qty="2.000"):
    return svcs.price_fixation_service.create_fixation(
        PriceFixationCreateDTO(
            command_id=f"inc171-{uuid4()}",
            member_id=member.id,
            product_id=product.id,
            fixation_date=date(2026, 12, 5),
            fixed_quantity=Decimal(qty),
            unit_price=Decimal("12.50"),
            custody_authorization_id=auth_id,
            receiving_id=receiving_id,
            create_payable_title=False,
        )
    )


def _fixations(svcs, member):
    return svcs.price_fixation_service.list_fixations(member_id=member.id)


def test_rejected_receiving_blocks_fixation_without_custody(db_session):
    svcs, member, product = _setup()
    rid = _receive(svcs, member, product)
    _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=rid)

    with pytest.raises(ValidationError, match="reprovado"):
        _fix(svcs, member, product, receiving_id=rid)
    assert _fixations(svcs, member) == []


def test_verdict_revised_to_rejected_after_authorization_blocks_fixation(db_session):
    svcs, member, product = _setup()
    rid = _receive(svcs, member, product)
    inspection = _inspect(svcs, product, QualityVerdict.APPROVED, receiving_id=rid)
    auth = _authorize(svcs, member, product, receiving_id=rid)
    assert auth.status == CustodyAuthorizationStatus.ACTIVE

    svcs.quality_inspection_service.update_verdict(
        inspection.id, QualityVerdict.REJECTED, notes="Nova análise reprovou o lote"
    )
    with pytest.raises(ValidationError, match="reprovado"):
        _fix(svcs, member, product, auth_id=auth.id)
    assert _fixations(svcs, member) == []


def test_new_rejected_inspection_after_general_authorization_blocks_fixation(db_session):
    svcs, member, product = _setup()
    rid = _receive(svcs, member, product)
    auth = _authorize(svcs, member, product)
    _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=rid, day=4)

    with pytest.raises(ValidationError, match="reprovado"):
        _fix(svcs, member, product, auth_id=auth.id)


def test_fixation_message_names_the_fixation(db_session):
    svcs, member, product = _setup()
    rid = _receive(svcs, member, product)
    _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=rid)

    with pytest.raises(ValidationError) as caught:
        _fix(svcs, member, product, receiving_id=rid)
    message = str(caught.value)
    assert "fixação de preço" in message
    assert "autorizar" not in message


def test_approved_conditional_and_revised_lots_still_fix(db_session):
    svcs, member, product = _setup()
    ok = _receive(svcs, member, product, day=1)
    cond = _receive(svcs, member, product, day=2)
    revised = _receive(svcs, member, product, day=3)
    _inspect(svcs, product, QualityVerdict.APPROVED, receiving_id=ok)
    _inspect(svcs, product, QualityVerdict.CONDITIONAL, receiving_id=cond)
    bad = _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=revised)
    svcs.quality_inspection_service.update_verdict(bad.id, QualityVerdict.APPROVED, notes="Reclassificado")

    for rid in (ok, cond, revised):
        assert _fix(svcs, member, product, receiving_id=rid).receiving_id == rid
    auth = _authorize(svcs, member, product, receiving_id=ok)
    assert _fix(svcs, member, product, auth_id=auth.id).custody_authorization_id == auth.id


def test_rejected_lot_does_not_block_another_lot_or_plain_fixation(db_session):
    svcs, member, product = _setup()
    bad = _receive(svcs, member, product, day=1)
    good = _receive(svcs, member, product, day=2)
    _inspect(svcs, product, QualityVerdict.REJECTED, receiving_id=bad)

    assert _fix(svcs, member, product, receiving_id=good).receiving_id == good
    good_auth = _authorize(svcs, member, product, receiving_id=good)
    assert _fix(svcs, member, product, auth_id=good_auth.id).custody_authorization_id == good_auth.id
    plain = _fix(svcs, member, product)
    assert plain.receiving_id is None and plain.custody_authorization_id is None


def test_receiving_of_another_member_is_refused(db_session):
    svcs, member, product = _setup()
    other = svcs.member_service.create_member(MemberCreateDTO(name="Outra Produtora Inc171"))
    other_rid = _receive(svcs, other, product)

    with pytest.raises(ValidationError, match="não pertence"):
        _fix(svcs, member, product, receiving_id=other_rid)


def test_authorization_of_another_member_is_refused(db_session):
    svcs, member, product = _setup()
    other = svcs.member_service.create_member(MemberCreateDTO(name="Outro Produtor Inc171"))
    _receive(svcs, other, product)
    auth = _authorize(svcs, other, product)

    with pytest.raises(ValidationError, match="não pertence"):
        _fix(svcs, member, product, auth_id=auth.id)
