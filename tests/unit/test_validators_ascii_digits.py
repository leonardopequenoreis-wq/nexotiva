# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""CPF, CNPJ e documento do comprador aceitam só dígitos ASCII (0-9).

Regressão do ponto levantado pelas auditorias da rodada 5 (21/12/2026): ``\\d`` aceitava
dígitos de outros sistemas de escrita, que ``int()`` converte sem erro. Um CPF digitado
assim passava na validação e era gravado com esses caracteres, escapando da checagem
de duplicidade e da busca por CPF.
"""

import pytest

from coopera.utils.formatting import clean_document, format_cpf, format_document
from coopera.utils.validators import (
    extract_cpf_query_digits,
    has_non_ascii_digit,
    normalize_cpf_digits,
    validate_cnpj,
    validate_cpf,
    validate_document,
)

CPF_ASCII = "529.982.247-25"
CNPJ_ASCII = "11.222.333/0001-81"

# Mesmo CPF e CNPJ válidos, escritos com dígitos de outros sistemas.
_ARABE = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
_LARGO = str.maketrans("0123456789", "０１２３４５６７８９")
_DEVANAGARI = str.maketrans("0123456789", "०१२३४५६७८९")

CPF_ESTRANGEIROS = [
    pytest.param(CPF_ASCII.translate(_ARABE), id="arabe"),
    pytest.param(CPF_ASCII.translate(_LARGO), id="largura-total"),
    pytest.param(CPF_ASCII.translate(_DEVANAGARI), id="devanagari"),
    pytest.param("529.98２.247-25", id="um-digito-largo-no-meio"),
    pytest.param("CPF: " + CPF_ASCII.translate(_LARGO), id="prefixo-cpf"),
]
CNPJ_ESTRANGEIROS = [
    pytest.param(CNPJ_ASCII.translate(_ARABE), id="arabe"),
    pytest.param(CNPJ_ASCII.translate(_LARGO), id="largura-total"),
    pytest.param("11.222.333/0001-8١", id="um-digito-arabe-no-fim"),
    pytest.param(CNPJ_ASCII + "٥", id="digito-arabe-a-mais"),
]


def test_cpf_ascii_continua_valido():
    assert validate_cpf(CPF_ASCII)
    assert validate_cpf("52998224725")
    assert validate_cpf("CPF: " + CPF_ASCII)
    assert normalize_cpf_digits(CPF_ASCII) == "52998224725"
    assert extract_cpf_query_digits(CPF_ASCII) == "52998224725"


@pytest.mark.parametrize("cpf", CPF_ESTRANGEIROS)
def test_cpf_com_digito_fora_de_0_9_e_recusado(cpf):
    assert has_non_ascii_digit(cpf)
    assert not validate_cpf(cpf)
    assert normalize_cpf_digits(cpf) is None
    assert extract_cpf_query_digits(cpf) == ""
    assert not validate_document(cpf)


def test_cnpj_ascii_continua_valido():
    assert validate_cnpj(CNPJ_ASCII)
    assert validate_document(CNPJ_ASCII)
    assert validate_document(CPF_ASCII)


@pytest.mark.parametrize("cnpj", CNPJ_ESTRANGEIROS)
def test_cnpj_com_digito_fora_de_0_9_e_recusado(cnpj):
    assert not validate_cnpj(cnpj)
    assert not validate_document(cnpj)


def test_vazio_continua_opcional():
    for validator in (validate_cpf, validate_cnpj, validate_document):
        assert validator("")
        assert validator(None)
    assert not has_non_ascii_digit(None)
    assert not has_non_ascii_digit("")


def test_formatadores_ignoram_digitos_fora_de_0_9():
    largo = CPF_ASCII.translate(_LARGO)
    # O texto não tem 11 dígitos ASCII: volta como veio, sem virar um CPF formatado.
    assert format_cpf(largo) == largo
    assert format_document(largo) == largo
    assert clean_document(largo) == ""
    assert format_cpf("52998224725") == CPF_ASCII
