# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Formatadores utilitários para apresentação de dados."""

import re
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, tzinfo
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Protocol

from coopera.utils.validators import fold_search_text

_MONTH_ABBR = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")


# Contexto próprio: mostrar um número não depende da precisão em vigor em quem chamou.
_DISPLAY = Context(prec=100, rounding=ROUND_HALF_UP)
NO_CATEGORY_LABEL = "Sem categoria"  # um nome só, em tela, PDF e planilha, para o lançamento sem categoria


def format_month(value: str) -> str:
    """Mostra um mês "AAAA-MM" como "jan/2026"; outro texto volta como veio."""
    match = re.fullmatch(r"(\d{4})-(\d{2})", value or "")
    if not match or not 1 <= int(match.group(2)) <= 12:
        return value
    return f"{_MONTH_ABBR[int(match.group(2)) - 1]}/{match.group(1)}"


def distinct_labels(records: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Rótulo de tela para cada (id, nome): só o nome, salvo homônimos.

    Quando registros diferentes têm o mesmo nome (sem diferenciar maiúsculas e espaços), cada um
    leva os 8 primeiros caracteres do id ("Maria · 4a8a7112"), para não confundir quem é quem.
    """
    names: dict[str, str] = {}
    for record_id, name in records:
        names.setdefault(record_id, (name or "").strip())
    ids_by_name: dict[str, set[str]] = {}
    for record_id, name in names.items():
        ids_by_name.setdefault(name.casefold(), set()).add(record_id)
    return {
        record_id: f"{name} · {record_id[:8]}" if len(ids_by_name[name.casefold()]) > 1 else name
        for record_id, name in names.items()
    }


def format_currency(value: Decimal | float | None) -> str:
    """Formata um valor numérico para a moeda brasileira (ex: R$ 1.250,50)."""
    if value is None:
        return "R$ 0,00"
    if not isinstance(value, Decimal):
        value = Decimal(str(value))

    # Meio centavo sobe, como nas contas gravadas (o f-string sozinho arredonda para o par).
    value = value.quantize(Decimal("0.01"), context=_DISPLAY)
    if value == 0:
        value = abs(value)
    # Formata com separador de milhar americano e substitui
    formatted = f"{value:,.2f}"
    # Inverte vírgula e ponto para o padrão pt-BR
    main_part, dec_part = formatted.split(".")
    main_part = main_part.replace(",", ".")
    return f"R$ {main_part},{dec_part}"


def format_quantity(value: Decimal | int, unit: str | None = None) -> str:
    """Formata uma quantidade física no padrão pt-BR (ex.: ``1.250,5 kg``).

    Regra (a mesma já usada no saldo e no histórico do estoque):
    - arredonda para 3 casas, a escala das colunas de quantidade;
    - ponto separa os milhares e vírgula separa as decimais;
    - zeros finais são omitidos, mas fica sempre ao menos uma casa
      (``250`` → ``250,0``; ``0,005`` → ``0,005``);
    - ``-0`` vira ``0``.

    Aceita só ``Decimal`` ou ``int``: ``float`` e texto são recusados para não
    esconder imprecisão nem conversões implícitas.
    """
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        raise TypeError("A quantidade precisa ser Decimal ou int.")
    quantized = Decimal(value).quantize(Decimal("0.001"), context=_DISPLAY)
    if quantized == 0:
        quantized = abs(quantized)
    integer_part, decimal_part = f"{quantized:,.3f}".split(".")
    decimal_part = decimal_part.rstrip("0") or "0"
    text = f"{integer_part.replace(',', '.')},{decimal_part}"
    return f"{text} {unit}" if unit else text


def format_count(count: int) -> str:
    """Contagem com ponto nos milhares ("9.114"), como os valores em dinheiro."""
    return f"{count:,}".replace(",", ".")


def plural(count: int, singular: str, plural_form: str) -> str:
    """Forma que concorda com ``count``: só 1 (ou -1) fica no singular; zero vai no plural ("0 registros").

    As mensagens para o produtor não marcam o plural entre parênteses: escolhem a palavra pela contagem.
    """
    return singular if abs(count) == 1 else plural_form


_NUMBER_CHOICE = re.compile(r"\[([^|\[\]]*)\|([^|\[\]]*)\]")


def choose_number(template: str, count: int) -> str:
    """Resolve cada ``[singular|plural]`` de um modelo de mensagem pela contagem (ver ``plural``)."""
    return _NUMBER_CHOICE.sub(lambda match: plural(count, match[1], match[2]), template)


def local_timezone() -> tzinfo | None:
    """Fuso usado para mostrar horários ao operador.

    ``None`` significa o fuso do sistema operacional, com as regras de cada data
    (horário de verão, quando houver). Os testes trocam esta função por um fuso
    fixo para não depender do relógio da máquina.
    """
    return None


def _as_utc(value: datetime) -> datetime:
    """Horário sem fuso é lido como UTC: é assim que a base grava os registros."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def format_local_datetime(value: datetime, fmt: str = "%d/%m/%Y %H:%M:%S") -> str:
    """Mostra um horário gravado em UTC no horário local do operador.

    Ex.: ``2026-12-04 19:47:28 UTC`` → ``04/12/2026 16:47:28`` em Belém (UTC-3).
    """
    return _as_utc(value).astimezone(local_timezone()).strftime(fmt)


def format_utc_datetime(value: datetime, fmt: str = "%d/%m/%Y %H:%M:%S") -> str:
    """Mostra o horário em UTC, com o sufixo ``UTC`` para não ser lido como local."""
    return f"{_as_utc(value).astimezone(UTC).strftime(fmt)} UTC"


def local_day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """Início e fim do dia local ``day``, em UTC, para filtrar registros gravados em UTC.

    Ex.: 04/12/2026 em Belém → de ``04/12 03:00 UTC`` a ``05/12 02:59:59.999999 UTC``.
    """
    tz = local_timezone()
    bounds = []
    for moment in (time.min, time.max):
        naive = datetime.combine(day, moment)
        # Sem fuso definido, ``astimezone()`` lê o horário como local do sistema.
        local = naive.replace(tzinfo=tz) if tz is not None else naive.astimezone()
        bounds.append(local.astimezone(UTC))
    return bounds[0], bounds[1]


def format_cpf(cpf: str | None) -> str:
    """Formata uma string de 11 dígitos para o padrão 000.000.000-00."""
    if not cpf:
        return ""
    clean = re.sub(r"[^0-9]", "", cpf)
    if len(clean) == 11:
        return f"{clean[:3]}.{clean[3:6]}.{clean[6:9]}-{clean[9:]}"
    return cpf


def mask_cpf(document: str | None) -> str | None:
    """Esconde as pontas do CPF: ``***.456.789-**``. CNPJ é público e passa inteiro."""
    digits = clean_document(document)
    if not digits:
        return None if document is None else ""
    if len(digits) == 14:
        return document
    return f"***.{digits[3:6]}.{digits[6:9]}-**" if len(digits) == 11 else "***"


def format_cnpj(cnpj: str | None) -> str:
    """Formata uma string de 14 dígitos para o padrão 00.000.000/0000-00."""
    if not cnpj:
        return ""
    clean = re.sub(r"[^0-9]", "", cnpj)
    if len(clean) == 14:
        return f"{clean[:2]}.{clean[2:5]}.{clean[5:8]}/{clean[8:12]}-{clean[12:]}"
    return cnpj


def format_document(doc: str | None) -> str:
    """Formata automaticamente CPF ou CNPJ."""
    if not doc:
        return ""
    clean = re.sub(r"[^0-9]", "", doc)
    if len(clean) == 11:
        return format_cpf(clean)
    if len(clean) == 14:
        return format_cnpj(clean)
    return doc


def clean_document(doc: str | None) -> str:
    """Retorna apenas os dígitos de um CPF/CNPJ."""
    if not doc:
        return ""
    return re.sub(r"[^0-9]", "", doc)


def format_phone(phone: str | None) -> str:
    """Formata um número de telefone com DDD."""
    if not phone:
        return ""
    clean = re.sub(r"[^0-9]", "", phone)
    if len(clean) == 11:
        return f"({clean[:2]}) {clean[2:7]}-{clean[7:]}"
    if len(clean) == 10:
        return f"({clean[:2]}) {clean[2:6]}-{clean[6:]}"
    return phone


def format_date(dt: date | datetime | str | None) -> str:
    """Formata uma data para o padrão DD/MM/AAAA."""
    if not dt:
        return ""
    if isinstance(dt, datetime):
        return dt.strftime("%d/%m/%Y")
    if isinstance(dt, date):
        return dt.strftime("%d/%m/%Y")
    if isinstance(dt, str):
        try:
            parsed = datetime.fromisoformat(dt)
            return parsed.strftime("%d/%m/%Y")
        except ValueError:
            return dt
    return str(dt)


class _Person(Protocol):
    """O que o rótulo lê do cadastro; ``cpf`` já vem como o operador atual pode vê-lo."""

    id: str
    name: str
    internal_code: str | None
    cpf: str | None
    community: str | None


def _cpf_mark(cpf: str | None) -> str:
    if cpf and "*" in cpf:  # já escondido deste perfil: o rótulo usa um pedaço do identificador no lugar
        return ""
    digits = re.sub(r"[^0-9]", "", cpf or "")
    return f" [CPF •••{digits[-4:]}]" if len(digits) >= 4 else ""


def member_labels(members: Iterable[_Person], *, with_community: bool = False) -> dict[str, str]:
    """Rótulo de tela de cada cooperado, igual em toda lista: nome, código interno e comunidade.

    Quem tem nome único leva só o código, e a comunidade quando ``with_community`` (listas de escolha).
    Homônimos levam sempre a comunidade. O CPF só aparece quando código e comunidade não bastam para
    separá-los; sem ele também, vale um pedaço do identificador. Passe o cadastro inteiro, com os inativos:
    quem fica de fora não conta como homônimo.
    """
    people = {person.id: person for person in members}
    groups: dict[str, list[_Person]] = {}
    for person in people.values():
        groups.setdefault(fold_search_text(person.name), []).append(person)
    labels: dict[str, str] = {}
    for group in groups.values():
        namesakes = len(group) > 1
        base, known = {}, {}
        for person in group:
            code, community = (person.internal_code or "").strip(), (person.community or "").strip()
            known[person.id] = bool(code or community)
            base[person.id] = " ".join((person.name or "").split()) + (f" [{code}]" if code else "") + (
                f" ({community})" if community and (namesakes or with_community) else "")
        if namesakes:
            repeated = Counter(fold_search_text(text) for text in base.values())
            for person in group:
                if not known[person.id] or repeated[fold_search_text(base[person.id])] > 1:
                    known[person.id] = bool(mark := _cpf_mark(person.cpf))
                    base[person.id] += mark
            repeated = Counter(fold_search_text(text) for text in base.values())
            for person in group:
                if not known[person.id] or repeated[fold_search_text(base[person.id])] > 1:
                    base[person.id] += id_mark(person.id)
        labels.update(base)
    return labels


def id_mark(record_id: str) -> str:
    """Último recurso para separar cadastros: não diz à pessoa quem é quem, só que são dois."""
    return f" · {record_id[:8]}"
