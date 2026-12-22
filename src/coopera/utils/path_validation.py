# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Módulo utilitário para validação lexical pura de caminhos Windows (COOPERA-LEX-01).

Implementa os 16 passos ordenados do Aditivo Lexical V1.1 da B0.1-R, sem chamadas
ao sistema de arquivos, sem resolução de links e sem efeitos colaterais no runtime.
"""

import uuid
from dataclasses import dataclass
from typing import Any


class LexicalValidationError(ValueError):
    """Exceção levantada diante de qualquer violação do perfil COOPERA-LEX-01.

    Derivada diretamente de ValueError da biblioteca padrão do Python.
    Independente de tests.security_guard e do restante da aplicação.
    Preserva a referência original da entrada em raw_input sem conversão ou formatação.
    """

    def __init__(self, code: str, message: str, raw_input: object):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.raw_input = raw_input


class ConfigurationError(ValueError):
    """Indica erro nas referências auxiliares da sessão ou na política configurada.

    Diferencia falhas de configuração do ambiente/chamador de rejeições lexicais
    do caminho candidato avaliado.
    """



@dataclass(frozen=True)
class LexicalValidationResult:
    """Registro imutável emitido após aprovação lexical estrita."""

    raw_input: str
    drive: str
    components: tuple[str, ...]
    comparison_key: tuple[str, ...]
    purpose: str
    extracted_uuid: str | None = None


# Conjunto normativo fechado B38-02: 29 pontos de código em 12 entradas
WHITESPACE_CODEPOINTS: frozenset[int] = frozenset(
    {
        # 1. U+0009–U+000D (5 pontos: TAB, LF, VT, FF, CR)
        0x0009,
        0x000A,
        0x000B,
        0x000C,
        0x000D,
        # 2. U+001C–U+001F (4 pontos: FS, GS, RS, US)
        0x001C,
        0x001D,
        0x001E,
        0x001F,
        # 3. U+0020 (1 ponto: Space)
        0x0020,
        # 4. U+0085 (1 ponto: Next Line)
        0x0085,
        # 5. U+00A0 (1 ponto: No-Break Space)
        0x00A0,
        # 6. U+1680 (1 ponto: Ogham Space Mark)
        0x1680,
        # 7. U+2000–U+200A (11 pontos: En Quad a Hair Space)
        0x2000,
        0x2001,
        0x2002,
        0x2003,
        0x2004,
        0x2005,
        0x2006,
        0x2007,
        0x2008,
        0x2009,
        0x200A,
        # 8. U+2028 (1 ponto: Line Separator)
        0x2028,
        # 9. U+2029 (1 ponto: Paragraph Separator)
        0x2029,
        # 10. U+202F (1 ponto: Narrow No-Break Space)
        0x202F,
        # 11. U+205F (1 ponto: Medium Mathematical Space)
        0x205F,
        # 12. U+3000 (1 ponto: Ideographic Space)
        0x3000,
    }
)

# Caracteres proibidos no Windows além de controles U+0000–U+001F
PROHIBITED_CHARS: frozenset[str] = frozenset('<>:"|?*')

# Dispositivos DOS reservados (comparação ASCII insensível à caixa)
DOS_DEVICES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CLOCK$",
        "COM1",
        "COM2",
        "COM3",
        "COM4",
        "COM5",
        "COM6",
        "COM7",
        "COM8",
        "COM9",
        "LPT1",
        "LPT2",
        "LPT3",
        "LPT4",
        "LPT5",
        "LPT6",
        "LPT7",
        "LPT8",
        "LPT9",
        "COM¹",
        "COM²",
        "COM³",
        "LPT¹",
        "LPT²",
        "LPT³",
    }
)

# Alfabeto restrito permitido em componentes (Passo 14.2)
ALLOWED_COMPONENT_CHARS: frozenset[str] = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-"
)

# Caracteres hexadecimais minúsculos ASCII
HEX_LOWER_CHARS: frozenset[str] = frozenset("0123456789abcdef")

# Catálogo normativo de finalidades admitidas
KNOWN_PURPOSES: frozenset[str] = frozenset(
    {
        "VOLUME",
        "ANCORA",
        "SESSAO",
        "DADOS",
        "BANCO_TESTE",
        "WAL_TESTE",
        "SHM_TESTE",
        "LOGS",
        "TEMP",
        "BASETEMP",
        "CACHE",
        "REFERENCIA_PROTEGIDA",
    }
)

# Finalidades que exigem ancoragem e GUID da sessão
SESSION_PURPOSES: frozenset[str] = frozenset(
    {
        "SESSAO",
        "DADOS",
        "BANCO_TESTE",
        "WAL_TESTE",
        "SHM_TESTE",
        "LOGS",
        "TEMP",
        "BASETEMP",
        "CACHE",
    }
)


def _validate_canonical_uuid_v4(uuid_val: Any) -> None:
    """Valida se o valor é uma representação canônica minúscula de UUID v4."""
    if type(uuid_val) is not str:
        raise ConfigurationError(
            f"Configuração rejeitada: expected_uuid deve ser do tipo str, recebido: {type(uuid_val).__name__}"
        )
    if len(uuid_val) != 36:
        raise ConfigurationError(
            f"Configuração rejeitada: expected_uuid deve possuir exatamente 36 caracteres, recebido tamanho {len(uuid_val)}"
        )

    # Verificação posicional de hífens (8-4-4-4-12) e caracteres hexadecimais minúsculos
    hyphen_indices = {8, 13, 18, 23}
    for i, ch in enumerate(uuid_val):
        if i in hyphen_indices:
            if ch != "-":
                raise ConfigurationError(
                    f"Configuração rejeitada: expected_uuid sem hífen na posição {i}."
                )
        else:
            if ch not in HEX_LOWER_CHARS:
                raise ConfigurationError(
                    f"Configuração rejeitada: expected_uuid contém caractere não hexadecimal minúsculo na posição {i}."
                )

    try:
        parsed = uuid.UUID(uuid_val)
    except ValueError as exc:
        raise ConfigurationError(
            f"Configuração rejeitada: expected_uuid inválido para uuid.UUID: {exc}"
        ) from exc

    if str(parsed) != uuid_val:
        raise ConfigurationError(
            "Configuração rejeitada: expected_uuid diverge de str(parsed) (não canônico)."
        )

    if parsed.version != 4:
        raise ConfigurationError(
            f"Configuração rejeitada: expected_uuid deve ser de versão 4 (UUID v4), recebido: versão {parsed.version}"
        )
    if parsed.variant != uuid.RFC_4122:
        raise ConfigurationError(
            f"Configuração rejeitada: expected_uuid deve seguir a variante RFC 4122, recebido: {parsed.variant}"
        )


def _validate_anchor_config(anchor_val: Any) -> tuple[str, tuple[str, ...]]:
    """Valida preliminarmente a âncora fornecida na configuração como ANCORA válida.

    Converte falhas lexicais da âncora em ConfigurationError, preservando a causa.
    """
    if type(anchor_val) is not str:
        raise ConfigurationError(
            f"Configuração rejeitada: parâmetro 'anchor' deve ser do tipo str, recebido: {type(anchor_val).__name__}"
        )
    try:
        res = validate_path_lexical(anchor_val, purpose="ANCORA")
    except LexicalValidationError as exc:
        raise ConfigurationError(
            f"Configuração rejeitada: âncora '{anchor_val}' é lexicalmente inválida: [{exc.code}] {exc.message}"
        ) from exc
    return res.drive, res.components


def validate_path_lexical(
    raw_path: Any,
    purpose: str,
    anchor: str | None = None,
    expected_uuid: str | None = None,
) -> LexicalValidationResult:
    """Aplica os 16 passos ordenados do perfil COOPERA-LEX-01 sobre a entrada bruta.

    A validação é puramente lógica/lexical, não realiza consultas ao filesystem e
    interrompe-se estritamente na primeira falha detectada.
    """
    # =========================================================================
    # PASSOS 1 A 15: Validação Lexical do Caminho Candidato
    # =========================================================================

    # Passo 1: LEX_TIPO (aceita estritamente type(raw_path) is str; sem repr/conversão)
    if type(raw_path) is not str:
        raise LexicalValidationError(
            code="LEX_TIPO",
            message="Entrada inválida: caminho deve ser estritamente do tipo str.",
            raw_input=raw_path,
        )

    # Passo 2: LEX_VAZIO
    if len(raw_path) == 0:
        raise LexicalValidationError(
            code="LEX_VAZIO",
            message="Entrada inválida: caminho não pode ser string vazia.",
            raw_input=raw_path,
        )

    # Passo 3: LEX_WHITESPACE_EXTREMO (29 pontos de código B38-02 nos extremos)
    if (
        ord(raw_path[0]) in WHITESPACE_CODEPOINTS
        or ord(raw_path[-1]) in WHITESPACE_CODEPOINTS
    ):
        raise LexicalValidationError(
            code="LEX_WHITESPACE_EXTREMO",
            message="Entrada inválida: caminho contém whitespace nos extremos (conjunto B38-02).",
            raw_input=raw_path,
        )

    # Passo 4: LEX_BARRA
    if "/" in raw_path:
        raise LexicalValidationError(
            code="LEX_BARRA",
            message="Entrada inválida: caractere '/' é proibido em qualquer posição.",
            raw_input=raw_path,
        )

    # Passo 5: LEX_UNIDADE
    if len(raw_path) < 3 or not (
        raw_path[0].isascii()
        and raw_path[0].isalpha()
        and raw_path[1] == ":"
        and raw_path[2] == "\\"
    ):
        raise LexicalValidationError(
            code="LEX_UNIDADE",
            message="Entrada inválida: caminho deve iniciar com unidade ASCII '[A-Za-z]:\\'.",
            raw_input=raw_path,
        )

    # Passo 6: LEX_NAMESPACE (redundância de defesa B38-05; inalcançável sob COOPERA-LEX-01)
    if raw_path.startswith(("\\\\", "\\\\?\\", "\\\\.\\")):
        raise LexicalValidationError(
            code="LEX_NAMESPACE",
            message="Entrada inválida: caminhos UNC ou namespaces especiais são proibidos.",
            raw_input=raw_path,
        )

    # Passo 7: LEX_DOIS_PONTOS (após o delimitador da unidade)
    if ":" in raw_path[2:]:
        raise LexicalValidationError(
            code="LEX_DOIS_PONTOS",
            message="Entrada inválida: caractere ':' após o delimitador de unidade é proibido (bloqueio de ADS).",
            raw_input=raw_path,
        )

    # Passo 8: Decomposição preservando componentes vazios
    drive = raw_path[:3]
    remainder = raw_path[3:]
    raw_components = remainder.split("\\") if remainder else []

    # Passo 9: LEX_SEPARADOR (separador duplicado ou final indevido)
    if raw_path != drive:
        if raw_path.endswith("\\") or "\\\\" in raw_path:
            raise LexicalValidationError(
                code="LEX_SEPARADOR",
                message="Entrada inválida: separador duplicado ou final indevido.",
                raw_input=raw_path,
            )

    # Passo 10: LEX_TRAVESSIA ('.' ou '..')
    for comp in raw_components:
        if comp in (".", ".."):
            raise LexicalValidationError(
                code="LEX_TRAVESSIA",
                message="Entrada inválida: componente '.' ou '..' de travessia é proibido.",
                raw_input=raw_path,
            )

    # Passo 11: LEX_TERMINACAO (terminação em espaço ou ponto)
    for comp in raw_components:
        if comp.endswith((" ", ".")):
            raise LexicalValidationError(
                code="LEX_TERMINACAO",
                message="Entrada inválida: componente terminado em espaço ou ponto é proibido.",
                raw_input=raw_path,
            )

    # Passo 12: LEX_CARACTERE_PROIBIDO (avaliado exclusivamente nos componentes, excluindo a unidade)
    for comp in raw_components:
        for ch in comp:
            cp = ord(ch)
            if cp <= 0x001F or ch in PROHIBITED_CHARS:
                raise LexicalValidationError(
                    code="LEX_CARACTERE_PROIBIDO",
                    message=f"Entrada inválida: componente '{comp}' contém caractere proibido (U+{cp:04X}).",
                    raw_input=raw_path,
                )

    # Passo 13: LEX_DISPOSITIVO (dispositivos DOS reservados, com/sem extensão)
    for comp in raw_components:
        stem = comp.split(".")[0].upper()
        if stem in DOS_DEVICES or comp.upper() in DOS_DEVICES:
            raise LexicalValidationError(
                code="LEX_DISPOSITIVO",
                message=f"Entrada inválida: componente '{comp}' referencia dispositivo DOS reservado.",
                raw_input=raw_path,
            )

    # Passo 14: Verificações ordenadas (Unicode e Alfabeto)
    # 14.1 LEX_UNICODE: surrogates UTF-16 isolados ou sequências malformadas
    has_unicode_malformation = False
    for ch in raw_path:
        cp = ord(ch)
        if 0xD800 <= cp <= 0xDFFF:
            has_unicode_malformation = True
            break

    if not has_unicode_malformation:
        try:
            raw_path.encode("utf-16-le", errors="strict")
        except UnicodeError:
            has_unicode_malformation = True

    if has_unicode_malformation:
        raise LexicalValidationError(
            code="LEX_UNICODE",
            message="Entrada inválida: sequência de surrogates UTF-16 malformada ou surrogate isolado.",
            raw_input=raw_path,
        )

    # 14.2 LEX_ALFABETO: componente contém caractere fora de [A-Za-z0-9_.-]
    for comp in raw_components:
        for ch in comp:
            if ch not in ALLOWED_COMPONENT_CHARS:
                raise LexicalValidationError(
                    code="LEX_ALFABETO",
                    message=f"Entrada inválida: caractere '{ch}' fora do alfabeto permitido [A-Za-z0-9_.-].",
                    raw_input=raw_path,
                )

    # Passo 15: LEX_COMPRIMENTO (unidades UTF-16; confirma type(purpose) is str antes da comparação)
    utf16_total_len = len(raw_path.encode("utf-16-le")) // 2
    is_banco_teste = (type(purpose) is str) and (purpose == "BANCO_TESTE")
    max_total_len = 236 if is_banco_teste else 240

    if utf16_total_len > max_total_len:
        raise LexicalValidationError(
            code="LEX_COMPRIMENTO",
            message=f"Comprimento total ({utf16_total_len} UTF-16) excede o limite permitido ({max_total_len}).",
            raw_input=raw_path,
        )

    for comp in raw_components:
        comp_utf16_len = len(comp.encode("utf-16-le")) // 2
        if comp_utf16_len > 64:
            raise LexicalValidationError(
                code="LEX_COMPRIMENTO",
                message=f"Componente '{comp}' ({comp_utf16_len} UTF-16) excede o limite de 64.",
                raw_input=raw_path,
            )

    # =========================================================================
    # PASSO 16: Finalidade, Configuração e Conformidade Estrutural
    # =========================================================================

    # 16.1 Finalidade desconhecida emite LEX_FINALIDADE com mensagem fixa sem formatação do objeto
    if type(purpose) is not str or purpose not in KNOWN_PURPOSES:
        raise LexicalValidationError(
            code="LEX_FINALIDADE",
            message="Finalidade desconhecida ou inválida.",
            raw_input=raw_path,
        )

    # 16.2 Referências auxiliares inválidas na configuração lançam ConfigurationError
    anchor_drive: str | None = None
    anchor_components: tuple[str, ...] | None = None

    if purpose in SESSION_PURPOSES:
        if anchor is None:
            raise ConfigurationError(
                f"Configuração rejeitada: finalidade '{purpose}' exige parâmetro 'anchor'."
            )
        if expected_uuid is None:
            raise ConfigurationError(
                f"Configuração rejeitada: finalidade '{purpose}' exige parâmetro 'expected_uuid'."
            )

        anchor_drive, anchor_components = _validate_anchor_config(anchor)
        _validate_canonical_uuid_v4(expected_uuid)

    # 16.3 Conformidade estrutural com a finalidade declarada
    components_tuple = tuple(raw_components)

    if purpose == "VOLUME":
        if len(components_tuple) != 0:
            raise LexicalValidationError(
                code="LEX_FINALIDADE",
                message="Finalidade VOLUME exige exatamente a raiz da unidade (ex: 'C:\\').",
                raw_input=raw_path,
            )
    elif purpose in ("ANCORA", "REFERENCIA_PROTEGIDA"):
        if len(components_tuple) == 0:
            raise LexicalValidationError(
                code="LEX_FINALIDADE",
                message=f"Finalidade {purpose} exige caminho absoluto com pelo menos um componente.",
                raw_input=raw_path,
            )
    elif purpose in SESSION_PURPOSES:
        assert anchor_drive is not None  # noqa: S101 - estreitamento de tipo; garantido pelo propósito de sessão
        assert anchor_components is not None  # noqa: S101 - idem
        assert expected_uuid is not None  # noqa: S101 - idem

        # Unidade deve coincidir com a da âncora
        if drive.upper() != anchor_drive.upper():
            raise LexicalValidationError(
                code="LEX_FINALIDADE",
                message=f"Unidade '{drive}' diverge da unidade da âncora '{anchor_drive}'.",
                raw_input=raw_path,
            )

        # Prefixos devem coincidir com os componentes da âncora
        anc_len = len(anchor_components)
        if len(components_tuple) < anc_len:
            raise LexicalValidationError(
                code="LEX_FINALIDADE",
                message="Caminho não está contido sob a âncora configurada.",
                raw_input=raw_path,
            )

        if tuple(c.lower() for c in components_tuple[:anc_len]) != tuple(
            c.lower() for c in anchor_components
        ):
            raise LexicalValidationError(
                code="LEX_FINALIDADE",
                message="Prefixos do caminho divergem dos componentes da âncora configurada.",
                raw_input=raw_path,
            )

        sub_components = components_tuple[anc_len:]
        session_folder_name = f"coopera_test_{expected_uuid}"
        data_folder_name = f"data_{expected_uuid}"

        if purpose == "SESSAO":
            if sub_components != (session_folder_name,):
                raise LexicalValidationError(
                    code="LEX_FINALIDADE",
                    message=f"Finalidade SESSAO exige exatamente 'A\\{session_folder_name}'.",
                    raw_input=raw_path,
                )
        elif purpose == "DADOS":
            if sub_components != (session_folder_name, data_folder_name):
                raise LexicalValidationError(
                    code="LEX_FINALIDADE",
                    message=f"Finalidade DADOS exige exatamente 'A\\{session_folder_name}\\{data_folder_name}'.",
                    raw_input=raw_path,
                )
        elif purpose == "BANCO_TESTE":
            if sub_components != (session_folder_name, data_folder_name, "test.db"):
                raise LexicalValidationError(
                    code="LEX_FINALIDADE",
                    message=f"Finalidade BANCO_TESTE exige exatamente 'A\\{session_folder_name}\\{data_folder_name}\\test.db'.",
                    raw_input=raw_path,
                )
        elif purpose == "WAL_TESTE":
            if sub_components != (
                session_folder_name,
                data_folder_name,
                "test.db-wal",
            ):
                raise LexicalValidationError(
                    code="LEX_FINALIDADE",
                    message=f"Finalidade WAL_TESTE exige exatamente 'A\\{session_folder_name}\\{data_folder_name}\\test.db-wal'.",
                    raw_input=raw_path,
                )
        elif purpose == "SHM_TESTE":
            if sub_components != (
                session_folder_name,
                data_folder_name,
                "test.db-shm",
            ):
                raise LexicalValidationError(
                    code="LEX_FINALIDADE",
                    message=f"Finalidade SHM_TESTE exige exatamente 'A\\{session_folder_name}\\{data_folder_name}\\test.db-shm'.",
                    raw_input=raw_path,
                )
        elif purpose == "LOGS":
            if sub_components != (session_folder_name, "audit_logs"):
                raise LexicalValidationError(
                    code="LEX_FINALIDADE",
                    message=f"Finalidade LOGS exige exatamente 'A\\{session_folder_name}\\audit_logs'.",
                    raw_input=raw_path,
                )
        elif purpose == "TEMP":
            if sub_components != (session_folder_name, "temp"):
                raise LexicalValidationError(
                    code="LEX_FINALIDADE",
                    message=f"Finalidade TEMP exige exatamente 'A\\{session_folder_name}\\temp'.",
                    raw_input=raw_path,
                )
        elif purpose == "BASETEMP":
            if sub_components != (session_folder_name, "pytest_basetemp"):
                raise LexicalValidationError(
                    code="LEX_FINALIDADE",
                    message=f"Finalidade BASETEMP exige exatamente 'A\\{session_folder_name}\\pytest_basetemp'.",
                    raw_input=raw_path,
                )
        elif purpose == "CACHE":
            if sub_components != (session_folder_name, "pytest_cache"):
                raise LexicalValidationError(
                    code="LEX_FINALIDADE",
                    message=f"Finalidade CACHE exige exatamente 'A\\{session_folder_name}\\pytest_cache'.",
                    raw_input=raw_path,
                )

    # Composição da comparison_key (unidade minúscula + componentes minúsculos)
    comparison_key = (drive[:2].lower(),) + tuple(c.lower() for c in components_tuple)

    return LexicalValidationResult(
        raw_input=raw_path,
        drive=drive,
        components=components_tuple,
        comparison_key=comparison_key,
        purpose=purpose,
        extracted_uuid=expected_uuid if purpose in SESSION_PURPOSES else None,
    )


def validate_sqlite_triad_lexical(
    raw_db_path: Any,
    anchor: str,
    expected_uuid: str,
) -> tuple[
    LexicalValidationResult, LexicalValidationResult, LexicalValidationResult
]:
    """Valida conjuntamente a tríade SQLite (banco, WAL e SHM).

    Garante admissão conjunta sem retorno parcial: a falha em qualquer um dos três
    caminhos rejeita a tríade inteira.

    AVISO NORMATIVO (B38-07):
    Esta admissão conjunta é puramente lógica/lexical e NÃO implica, garante ou alega
    atomicidade física das operações subsequentes no sistema de arquivos ou no banco de dados.
    """
    # 1. Validação estrita do banco (BANCO_TESTE, limite efetivo de 236 unidades UTF-16)
    res_db = validate_path_lexical(
        raw_db_path,
        purpose="BANCO_TESTE",
        anchor=anchor,
        expected_uuid=expected_uuid,
    )

    # 2. Derivação e validação do arquivo de log WAL (WAL_TESTE, limite 240 unidades UTF-16)
    raw_wal = raw_db_path + "-wal"
    res_wal = validate_path_lexical(
        raw_wal,
        purpose="WAL_TESTE",
        anchor=anchor,
        expected_uuid=expected_uuid,
    )

    # 3. Derivação e validação da memória compartilhada SHM (SHM_TESTE, limite 240 unidades UTF-16)
    raw_shm = raw_db_path + "-shm"
    res_shm = validate_path_lexical(
        raw_shm,
        purpose="SHM_TESTE",
        anchor=anchor,
        expected_uuid=expected_uuid,
    )

    return (res_db, res_wal, res_shm)
