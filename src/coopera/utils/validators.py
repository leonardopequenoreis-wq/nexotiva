# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Validadores de dados de entrada do sistema."""

import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

_CPF_PREFIX_RE = re.compile(r"^\s*cpf\s*:?\s*", re.IGNORECASE)
# Só dígitos ASCII (0-9). ``\d`` aceitaria também dígitos de outros sistemas de escrita
# (arábicos, de largura total, devanágari...), que ``int()`` converte sem erro: um CPF
# digitado assim passaria na validação e escaparia da checagem de duplicidade e da busca.
_CPF_ALLOWED_CHARS_RE = re.compile(r"^[0-9.\-/\s]+$")
_NON_ASCII_DIGIT_RE = re.compile(r"[^0-9]")


def _ascii_digits(text: str) -> str:
    """Mantém só os dígitos ASCII 0-9 do texto."""
    return _NON_ASCII_DIGIT_RE.sub("", text)


def has_non_ascii_digit(text: str | None) -> bool:
    """Indica se o texto tem algum dígito fora de 0-9 (ex.: ``٥``, ``５``, ``५``)."""
    return any(ch.isdigit() and not ("0" <= ch <= "9") for ch in text or "")


def normalize_cpf_digits(cpf: str | None) -> str | None:
    """Extrai 11 dígitos de um CPF aceitando máscara e prefixo opcional 'CPF:'.

    Retorna None se o texto estiver vazio, contiver caracteres fora do padrão de
    CPF ou não tiver exatamente 11 dígitos.
    """
    if not cpf or not cpf.strip():
        return None
    cleaned = _CPF_PREFIX_RE.sub("", cpf.strip())
    if not cleaned or not _CPF_ALLOWED_CHARS_RE.fullmatch(cleaned):
        return None
    digits = _ascii_digits(cleaned)
    return digits if len(digits) == 11 else None


def extract_cpf_query_digits(query: str | None) -> str:
    """Extrai dígitos quando o termo de busca tem formato de CPF (com/sem máscara ou 'CPF:').

    Evita falso positivo com códigos alfanuméricos como 'COOP-001' ou 'Ramal 2'.
    """
    if not query or not query.strip():
        return ""
    cleaned = _CPF_PREFIX_RE.sub("", query.strip())
    if not cleaned or not _CPF_ALLOWED_CHARS_RE.fullmatch(cleaned):
        return ""
    return _ascii_digits(cleaned)


def validate_cpf(cpf: str | None) -> bool:
    """Valida um número de CPF brasileiro de acordo com o algoritmo oficial.

    Retorna True se for vazio (campo opcional) ou se for um CPF válido.
    Aceita entrada com ou sem máscara e colagem com o prefixo 'CPF:'.
    """
    if not cpf or not cpf.strip():
        return True

    clean = normalize_cpf_digits(cpf)
    if clean is None:
        return False

    # Rejeita sequências repetidas como 111.111.111-11
    if clean == clean[0] * 11:
        return False

    # Primeiro dígito verificador
    soma_1 = sum(int(clean[i]) * (10 - i) for i in range(9))
    resto_1 = soma_1 % 11
    digito_1 = 0 if resto_1 < 2 else 11 - resto_1
    if digito_1 != int(clean[9]):
        return False

    # Segundo dígito verificador
    soma_2 = sum(int(clean[i]) * (11 - i) for i in range(10))
    resto_2 = soma_2 % 11
    digito_2 = 0 if resto_2 < 2 else 11 - resto_2
    return digito_2 == int(clean[10])


def validate_cnpj(cnpj: str | None) -> bool:
    """Valida um número de CNPJ brasileiro de acordo com o algoritmo oficial da Receita Federal.
    
    Retorna True se for vazio (campo opcional) ou se for um CNPJ válido.
    """
    if not cnpj:
        return True
    if has_non_ascii_digit(cnpj):
        return False

    clean = _ascii_digits(cnpj)
    if len(clean) != 14:
        return False

    # Rejeita sequências de dígitos repetidos (ex: 00000000000000)
    if clean == clean[0] * 14:
        return False

    # Primeiro dígito verificador
    weights_1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    soma_1 = sum(int(clean[i]) * weights_1[i] for i in range(12))
    resto_1 = soma_1 % 11
    digito_1 = 0 if resto_1 < 2 else 11 - resto_1
    if digito_1 != int(clean[12]):
        return False

    # Segundo dígito verificador
    weights_2 = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    soma_2 = sum(int(clean[i]) * weights_2[i] for i in range(13))
    resto_2 = soma_2 % 11
    digito_2 = 0 if resto_2 < 2 else 11 - resto_2
    return digito_2 == int(clean[13])


def validate_document(doc: str | None) -> bool:
    """Valida CPF (11 dígitos) ou CNPJ (14 dígitos)."""
    if not doc:
        return True
    if has_non_ascii_digit(doc):
        return False
    clean = _ascii_digits(doc)
    if len(clean) == 11:
        return validate_cpf(clean)
    if len(clean) == 14:
        return validate_cnpj(clean)
    return False


_CURRENCY_PREFIX_RE = re.compile(r"^([+-]?)\s*R\$\s*")
_PTBR_THOUSANDS_RE = re.compile(r"[+-]?[1-9][0-9]{0,2}(?:\.[0-9]{3})+(?:,[0-9]+)?")
# Um sinal decimal só (vírgula ou ponto), sem milhar: "1234,56", "1234.56", ",5", "5,".
_PLAIN_NUMBER_RE = re.compile(r"[+-]?(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+)")


def _read_typed_number(text: str, *, places: int, label: str, invalid: str) -> Decimal:
    """Lê um número escrito por uma pessoa ou recusa explicando (nunca adivinha).

    Aceita o formato brasileiro (``1.234,56``) e o número sem milhar com um só sinal decimal
    (``1234,56`` ou ``1234.56``). Um ponto seguido de grupos de três é milhar (``1.234`` = 1234).
    Recusa o que tem mais casas decimais do que o campo guarda, em vez de arredondar calado.

    DECISÃO PENDENTE: preço com 3 ou 4 casas (ex.: R$ 0,125 por kg). A coluna de preço guarda 2
    casas; aceitar mais exige mudar o banco e é decisão do responsável pelo produto. Até lá, recusa.
    """
    example = "1.234,567" if places == 3 else "1.234,56"
    cleaned = _CURRENCY_PREFIX_RE.sub(r"\1", text.strip())
    if not cleaned:
        raise ValueError(f"{label} {invalid}: o campo está vazio. Digite um número, por exemplo {example}.")
    if _PTBR_THOUSANDS_RE.fullmatch(cleaned):
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif _PLAIN_NUMBER_RE.fullmatch(cleaned):
        cleaned = cleaned.replace(",", ".")
    else:
        shown = cleaned if len(cleaned) <= 30 else cleaned[:30] + "…"
        raise ValueError(
            f"{label} {invalid}: “{shown}” não é um número que o programa entenda. "
            f"Escreva, por exemplo, {example}."
        )
    if len(cleaned.partition(".")[2]) > places:
        raise ValueError(
            f"{label} {invalid}: use no máximo {places} casas depois da vírgula, por exemplo {example}."
        )
    return Decimal(cleaned)


def _parse_numeric_decimal(
    value: str | float | Decimal,
    *,
    quant: Decimal,
    label: str,
    invalid: str = "inválido",
    exact: bool = False,
) -> Decimal:
    """Converte para ``Decimal`` na escala do campo.

    Texto passa por ``_read_typed_number`` (recusa casa a mais). ``Decimal``, ``int`` e ``float``
    de conta interna são arredondados com ROUND_HALF_UP; com ``exact=True``, para o que uma pessoa
    informou, a casa a mais também é recusada nesses tipos (E8B-09).
    """
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, float)):
        dec = Decimal(str(value))
    elif isinstance(value, str):
        dec = _read_typed_number(value, places=-int(quant.as_tuple().exponent), label=label, invalid=invalid)
    else:
        raise ValueError(f"{label} {invalid}: informe um número.")

    if not dec.is_finite():
        raise ValueError(f"{label} {invalid}: informe um número finito.")
    try:
        rounded = dec.quantize(quant, rounding=ROUND_HALF_UP)
    except InvalidOperation as err:
        raise ValueError(f"{label} {invalid}: o número excede o limite máximo suportado.") from err
    if exact and rounded != dec:
        places = -int(quant.as_tuple().exponent)
        raise ValueError(f"{label} {invalid}: use no máximo {places} casas depois da vírgula.")
    return rounded


_MAX_MONETARY_AMOUNT = Decimal("9999999999.99")
_MAX_QUANTITY_AMOUNT = Decimal("999999999.999")


def parse_decimal(value: str | float | Decimal, *, exact: bool = False) -> Decimal:
    """Converte com segurança valores para Decimal monetário com 2 casas decimais.

    Suporta notação pt-BR com separador de milhar (ex.: 'R$ 2.000', '1.250,50')
    e respeita o teto de Numeric(12, 2) (9.999.999.999,99). Texto com mais de 2 casas é recusado;
    ``Decimal`` calculado internamente é arredondado (ROUND_HALF_UP), a menos que ``exact=True``.
    Lança ValueError se a conversão for inválida ou exceder o limite suportado.
    """
    dec = _parse_numeric_decimal(
        value,
        quant=Decimal("0.01"),
        label="Valor monetário",
        exact=exact,
    )
    if abs(dec) > _MAX_MONETARY_AMOUNT:
        raise ValueError(
            "Valor monetário excede o limite máximo suportado (R$ 9.999.999.999,99)."
        )
    return dec


def parse_percent(value: str | float | Decimal, *, exact: bool = False) -> Decimal:
    """Converte um percentual (alíquota, umidade, impureza) para Decimal com 2 casas decimais.

    Mesma leitura pt-BR de ``parse_decimal``; muda só o nome do campo na mensagem de erro.
    A faixa válida (ex.: 0 a 100) é conferida por quem chama.
    """
    return _parse_numeric_decimal(
        value, quant=Decimal("0.01"), label="Percentual", exact=exact
    )


def parse_quantity(value: str | float | Decimal, *, exact: bool = False) -> Decimal:
    """Converte com segurança quantidades físicas para Decimal com 3 casas decimais.

    Segue a mesma convenção pt-BR de ``parse_decimal`` para separadores de milhar
    (ex.: '1.200' -> 1200.000, '1.500,250' -> 1500.250), preservando decimais
    com vírgula ('1,375', '0,125') e decimais com ponto abaixo de 1 ('0.125'),
    respeitando o teto de Numeric(12, 3) (999.999.999,999). Texto com mais de 3 casas é recusado.
    Lança ValueError se a conversão for inválida ou exceder o limite suportado.
    """
    dec = _parse_numeric_decimal(
        value,
        quant=Decimal("0.001"),
        label="Quantidade",
        invalid="inválida",
        exact=exact,
    )
    if abs(dec) > _MAX_QUANTITY_AMOUNT:
        raise ValueError(
            "Quantidade excede o limite máximo suportado (999.999.999,999)."
        )
    return dec


def fold_search_text(value: str | None) -> str:
    """Remove acentos, aplica casefold e normaliza espaços para busca tolerante em pt-BR."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().split())


def exact_decimal_for_column(value: object, precision: int, scale: int, field: str) -> Decimal:
    """Confere que o valor cabe exatamente numa coluna ``Numeric(precision, scale)``.

    O SQLite grava ``Numeric`` como ponto flutuante; dentro de 12 dígitos o valor volta exato,
    mas casas a mais seriam gravadas cruas (somas do banco as veriam) e lidas arredondadas por
    ponto flutuante. Regra (precisão monetária, 4/12/2026): no máximo ``precision - scale``
    dígitos antes da vírgula e nenhuma casa além de ``scale``; zeros finais sem informação são
    aceitos. Nunca arredonda: quem grava arredonda antes (``parse_decimal``/``parse_quantity``).
    Aceita somente ``Decimal`` e ``int`` (nunca ``float`` nem texto). Lança ValueError.
    """
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        raise ValueError(
            f"Valor de '{field}' precisa ser decimal exato, não {type(value).__name__}: {value!r}."
        )
    dec = Decimal(value)
    if not dec.is_finite():
        raise ValueError(f"Valor de '{field}' não é um número finito: {str(dec)!r}.")
    if abs(dec) >= Decimal(10) ** (precision - scale):
        raise ValueError(
            f"Valor de '{field}' com dígitos demais para o campo (no máximo "
            f"{precision - scale} antes da vírgula): {str(dec)!r}."
        )
    if dec != dec.quantize(Decimal(1).scaleb(-scale)):
        raise ValueError(f"Valor de '{field}' com mais de {scale} casas decimais: {str(dec)!r}.")
    return dec
