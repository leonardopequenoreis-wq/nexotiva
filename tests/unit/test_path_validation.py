# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Suíte de verificação autônoma do módulo de validação lexical (Entrega 1).

Executável autônomo baseado estritamente em unittest da biblioteca padrão.
Não importa tests, coopera ou conftest.py. Opera sob perfil -I -S -B.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from typing import Any

if __name__ != "__main__":
    from tests.path_validation import (
        ConfigurationError,
        LexicalValidationError,
        LexicalValidationResult,
        validate_path_lexical,
        validate_sqlite_triad_lexical,
    )

# Constantes de saída do processo
EXIT_SUCCESS = 0
EXIT_FUNCTIONAL_FAILURE = 1
EXIT_TEST_EXECUTION_ERROR = 2
EXIT_INFRASTRUCTURE = 3
EXIT_INTERRUPTED = 4

EXPECTED_TEST_CASES = 33

# UUID v4 canônico válido para uso nos cenários de teste de sessão
TEST_VALID_UUID = "d3c3a6d4-a23e-4895-b4f7-91f25a713dcf"
TEST_VALID_ANCHOR = "C:\\coopera_test_anchor"

# Categorias contratuais de finalidade para conferência de extração de UUID
STRUCTURAL_PURPOSES = frozenset({"VOLUME", "ANCORA", "REFERENCIA_PROTEGIDA"})
SESSION_PURPOSES = frozenset(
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


class OpaqueAnchorTestObject:
    """Objeto instrumentado para detectar chamadas indevidas de conversão de string."""

    def __init__(self) -> None:
        self.str_called = False
        self.repr_called = False
        self.format_called = False

    def __str__(self) -> str:
        self.str_called = True
        return "C:\\coopera_test_anchor"

    def __repr__(self) -> str:
        self.repr_called = True
        return "<OpaqueAnchorTestObject>"

    def __format__(self, format_spec: str) -> str:
        self.format_called = True
        return "C:\\coopera_test_anchor"


def assert_item04_contract(
    tc: unittest.TestCase,
    res: Any,
    expected_raw_input: str,
    expected_purpose: str,
    expected_uuid: str | None = None,
) -> None:
    """Helper compartilhado para validação estrita do contrato ITEM-04.

    Verifica tipo exato, dataclass frozen, tipos nativos dos seis campos,
    elementos de tuplas, valores esperados, reconstrução e comparison_key.
    Não possui prefixo test_* para não ser descoberto como método de teste.
    """
    # 1. Classe exata e dataclass frozen
    tc.assertIs(type(res), LexicalValidationResult)
    tc.assertTrue(dataclasses.is_dataclass(res))
    tc.assertTrue(type(res).__dataclass_params__.frozen)

    # 2. Tipos nativos exatos dos seis campos
    tc.assertIs(type(res.raw_input), str)
    tc.assertIs(type(res.drive), str)
    tc.assertIs(type(res.components), tuple)
    tc.assertIs(type(res.comparison_key), tuple)
    tc.assertIs(type(res.purpose), str)

    # 3. Tipos nativos dos elementos das tuplas
    tc.assertTrue(all(type(c) is str for c in res.components))
    tc.assertTrue(all(type(c) is str for c in res.comparison_key))

    # 4. Valores esperados de entrada e finalidade
    tc.assertEqual(res.raw_input, expected_raw_input)
    tc.assertEqual(res.purpose, expected_purpose)

    # 5. UUID conforme categoria de finalidade
    if expected_purpose in STRUCTURAL_PURPOSES:
        tc.assertIsNone(
            expected_uuid,
            f"Finalidade estrutural {expected_purpose} exige expected_uuid=None.",
        )
        tc.assertIsNone(res.extracted_uuid)
    elif expected_purpose in SESSION_PURPOSES:
        tc.assertIsNotNone(
            expected_uuid,
            f"Finalidade de sessão {expected_purpose} exige expected_uuid especificado.",
        )
        tc.assertIs(type(res.extracted_uuid), str)
        tc.assertEqual(res.extracted_uuid, expected_uuid)
    else:
        tc.fail(f"Finalidade não reconhecida no contrato do teste: {expected_purpose}")

    # 6. Reconstrução exata do caminho a partir de drive e components
    tc.assertEqual(res.drive + "\\".join(res.components), res.raw_input)

    # 7. Cálculo independente e conferência de drive, components e comparison_key
    expected_drive = expected_raw_input[:3]
    tc.assertEqual(res.drive, expected_drive)

    rest = expected_raw_input[3:]
    expected_components = tuple(rest.split("\\")) if rest else ()
    tc.assertEqual(res.components, expected_components)

    expected_drive_prefix = expected_raw_input[:2].lower()
    expected_comparison_key = (expected_drive_prefix,) + tuple(
        c.lower() for c in expected_components
    )
    tc.assertEqual(res.comparison_key, expected_comparison_key)


# =============================================================================
# 11 CLASSES DE TESTE E 33 MÉTODOS NOMINAIS
# =============================================================================


class TestPathValidationTypes(unittest.TestCase):
    """Classe 1: Validação de tipagem e nulos."""

    def test_rejeicao_tipo_nao_str(self) -> None:
        """Passo 1: Rejeição de tipos não-str preservando identidade de instância."""
        entradas: list[Any] = [123, b"C:\\anchor", object()]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_TIPO")
                self.assertIs(ctx.exception.raw_input, entrada)

    def test_rejeicao_string_vazia(self) -> None:
        """Passo 2: Rejeição de string vazia."""
        with self.assertRaises(LexicalValidationError) as ctx:
            validate_path_lexical("", purpose="ANCORA")
        self.assertEqual(ctx.exception.code, "LEX_VAZIO")
        self.assertEqual(ctx.exception.raw_input, "")


class TestPathValidationWhitespace(unittest.TestCase):
    """Classe 2: Validação de whitespace nos extremos."""

    def test_rejeicao_whitespace_extremos_ascii(self) -> None:
        """Passo 3: Rejeição de whitespace ASCII nos extremos."""
        entradas = ["\tC:\\anchor", "C:\\anchor\n", " C:\\anchor "]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_WHITESPACE_EXTREMO")

    def test_rejeicao_whitespace_extremos_unicode(self) -> None:
        """Passo 3: Rejeição de whitespace Unicode nos extremos (29 codepoints B38-02)."""
        entradas = ["C:\\anchor\u3000", "\u00A0C:\\anchor"]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_WHITESPACE_EXTREMO")


class TestPathValidationSeparators(unittest.TestCase):
    """Classe 3: Validação de barras e separadores."""

    def test_rejeicao_barra_normal(self) -> None:
        """Passo 4: Proibição estrita de '/' em qualquer posição."""
        entradas = ["C:/anchor", "C:\\dir/file", "C:\\anchor/"]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_BARRA")

    def test_rejeicao_unc_barras_invertidas(self) -> None:
        """Passo 5: Rejeição de UNC com barras invertidas por unidade inválida."""
        with self.assertRaises(LexicalValidationError) as ctx:
            validate_path_lexical("\\\\host\\share\\path", purpose="ANCORA")
        self.assertEqual(ctx.exception.code, "LEX_UNIDADE")

    def test_rejeicao_unc_barras_normais(self) -> None:
        """Passo 4: Rejeição de UNC com barras normais por presença de '/'."""
        with self.assertRaises(LexicalValidationError) as ctx:
            validate_path_lexical("//host/share", purpose="ANCORA")
        self.assertEqual(ctx.exception.code, "LEX_BARRA")

    def test_rejeicao_separadores_duplos(self) -> None:
        """Passo 9: Rejeição de separadores consecutivos '\\\\'."""
        entradas = ["C:\\\\anchor", "C:\\dir\\\\file"]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_SEPARADOR")

    def test_rejeicao_separador_final(self) -> None:
        """Passo 9: Rejeição de separador final indevido."""
        with self.assertRaises(LexicalValidationError) as ctx:
            validate_path_lexical("C:\\anchor\\", purpose="ANCORA")
        self.assertEqual(ctx.exception.code, "LEX_SEPARADOR")

    def test_rejeicao_ads_dois_pontos(self) -> None:
        """Passo 7: Rejeição de ':' após a unidade (Alternate Data Streams)."""
        with self.assertRaises(LexicalValidationError) as ctx:
            validate_path_lexical("C:\\test.db:stream", purpose="ANCORA")
        self.assertEqual(ctx.exception.code, "LEX_DOIS_PONTOS")


class TestPathValidationDosAndTraversing(unittest.TestCase):
    """Classe 4: Travessia, terminação, caracteres proibidos e dispositivos DOS."""

    def test_rejeicao_travessia(self) -> None:
        """Passo 10: Rejeição de componentes '.' e '..' de travessia."""
        entradas = ["C:\\a\\..\\b", "C:\\.\\file"]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_TRAVESSIA")

    def test_rejeicao_terminacao_invalida(self) -> None:
        """Passo 11: Rejeição de componentes terminados em espaço ou ponto."""
        entradas = ["C:\\dir.\\file", "C:\\dir \\file"]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_TERMINACAO")

    def test_rejeicao_caracteres_proibidos(self) -> None:
        """Passo 12: Rejeição de caracteres proibidos no Windows."""
        entradas = ["C:\\dir\\file<1>.txt", "C:\\dir|aux"]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_CARACTERE_PROIBIDO")

    def test_rejeicao_dispositivos_dos(self) -> None:
        """Passo 13: Rejeição de nomes DOS reservados (básicos, extensões, expoentes)."""
        entradas = ["C:\\NUL", "C:\\CON.txt", "C:\\dir\\COM1.dat", "C:\\COM¹\\file", "C:\\LPT9"]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_DISPOSITIVO")


class TestPathValidationUnicodeAndAlphabet(unittest.TestCase):
    """Classe 5: Validação Unicode e alfabeto estrito."""

    def test_rejeicao_surrogates_isolados(self) -> None:
        """Passo 14.1: Rejeição de surrogates UTF-16 isolados."""
        entradas = ["C:\\dir\\\uD800file", "C:\\dir\\\uDFFF"]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_UNICODE")

    def test_rejeicao_alfabeto_fora_padrao(self) -> None:
        """Passo 14.2: Rejeição de caracteres fora de [A-Za-z0-9_.-]."""
        entradas = ["C:\\dir\\relatório", "C:\\dir\\ção.txt"]
        for entrada in entradas:
            with self.subTest(entrada=entrada):
                with self.assertRaises(LexicalValidationError) as ctx:
                    validate_path_lexical(entrada, purpose="ANCORA")
                self.assertEqual(ctx.exception.code, "LEX_ALFABETO")

    def test_aceite_alfabeto_estrito(self) -> None:
        """Passo 14.2: Aceitação de componentes no alfabeto estrito."""
        caminho = "C:\\dir_01\\sub-02\\file.test.db"
        res = validate_path_lexical(caminho, purpose="ANCORA")
        assert_item04_contract(self, res, caminho, "ANCORA", None)


class TestPathValidationLengths(unittest.TestCase):
    """Classe 6: Limites de comprimento total e de componentes."""

    def test_limite_positivo_maximo_total(self) -> None:
        """Passo 15: Aceitação positiva de caminho com exatamente 240 unidades UTF-16."""
        # 'C:\' (3) + 'a'*64 (64) + '\' (1) + 'b'*64 (64) + '\' (1) + 'c'*64 (64) + '\' (1) + 'd'*42 (42) = 240
        caminho_240 = "C:\\" + ("a" * 64) + "\\" + ("b" * 64) + "\\" + ("c" * 64) + "\\" + ("d" * 42)
        self.assertEqual(len(caminho_240.encode("utf-16-le")) // 2, 240)
        res = validate_path_lexical(caminho_240, purpose="ANCORA")
        assert_item04_contract(self, res, caminho_240, "ANCORA", None)

    def test_limite_positivo_maximo_banco(self) -> None:
        """Passo 15: Aceitação positiva de banco com exatamente 236 unidades UTF-16."""
        # Âncora de 136 unidades: 'C:\' (3) + 'a'*64 (64) + '\' (1) + 'b'*64 (64) + '\' (1) + 'c'*3 (3) = 136
        anchor_136 = "C:\\" + ("a" * 64) + "\\" + ("b" * 64) + "\\" + ("c" * 3)
        self.assertEqual(len(anchor_136.encode("utf-16-le")) // 2, 136)
        # Sufixos de 100 unidades: '\coopera_test_<uuid>' (50) + '\data_<uuid>' (42) + '\test.db' (8) = 100
        caminho_banco_236 = (
            f"{anchor_136}\\coopera_test_{TEST_VALID_UUID}\\data_{TEST_VALID_UUID}\\test.db"
        )
        self.assertEqual(len(caminho_banco_236.encode("utf-16-le")) // 2, 236)
        res = validate_path_lexical(
            caminho_banco_236,
            purpose="BANCO_TESTE",
            anchor=anchor_136,
            expected_uuid=TEST_VALID_UUID,
        )
        assert_item04_contract(self, res, caminho_banco_236, "BANCO_TESTE", TEST_VALID_UUID)

    def test_rejeicao_comprimentos_excedentes(self) -> None:
        """Passo 15: Rejeição de caminhos que excedem os limites UTF-16."""
        # 1. Total 241 UTF-16
        caminho_241 = "C:\\" + ("a" * 64) + "\\" + ("b" * 64) + "\\" + ("c" * 64) + "\\" + ("d" * 43)
        self.assertEqual(len(caminho_241.encode("utf-16-le")) // 2, 241)
        with self.assertRaises(LexicalValidationError) as ctx1:
            validate_path_lexical(caminho_241, purpose="ANCORA")
        self.assertEqual(ctx1.exception.code, "LEX_COMPRIMENTO")

        # 2. Banco 237 UTF-16 (excede limite específico de 236 do BANCO_TESTE)
        anchor_137 = "C:\\" + ("a" * 64) + "\\" + ("b" * 64) + "\\" + ("c" * 4)
        caminho_banco_237 = (
            f"{anchor_137}\\coopera_test_{TEST_VALID_UUID}\\data_{TEST_VALID_UUID}\\test.db"
        )
        self.assertEqual(len(caminho_banco_237.encode("utf-16-le")) // 2, 237)
        with self.assertRaises(LexicalValidationError) as ctx2:
            validate_path_lexical(
                caminho_banco_237,
                purpose="BANCO_TESTE",
                anchor=anchor_137,
                expected_uuid=TEST_VALID_UUID,
            )
        self.assertEqual(ctx2.exception.code, "LEX_COMPRIMENTO")

        # 3. Componente individual com 65 UTF-16
        caminho_comp_65 = "C:\\" + ("a" * 65)
        with self.assertRaises(LexicalValidationError) as ctx3:
            validate_path_lexical(caminho_comp_65, purpose="ANCORA")
        self.assertEqual(ctx3.exception.code, "LEX_COMPRIMENTO")


class TestPathValidationPurposes(unittest.TestCase):
    """Classe 7: Validação de todas as 12 finalidades e conformidade estrutural."""

    def test_finalidade_volume_aceite(self) -> None:
        """Passo 16.3: Aceitação estrita da raiz pura em finalidade VOLUME."""
        res = validate_path_lexical("C:\\", purpose="VOLUME")
        assert_item04_contract(self, res, "C:\\", "VOLUME", None)

    def test_finalidade_volume_rejeicoes(self) -> None:
        """Passos 5 e 16.3: Rejeição de desvios na finalidade VOLUME."""
        with self.assertRaises(LexicalValidationError) as ctx1:
            validate_path_lexical("C:", purpose="VOLUME")
        self.assertEqual(ctx1.exception.code, "LEX_UNIDADE")

        with self.assertRaises(LexicalValidationError) as ctx2:
            validate_path_lexical("C:\\dir", purpose="VOLUME")
        self.assertEqual(ctx2.exception.code, "LEX_FINALIDADE")

    def test_finalidades_absolutas_independentes(self) -> None:
        """Passo 16.3: Validação das finalidades ANCORA e REFERENCIA_PROTEGIDA."""
        res_anc = validate_path_lexical("C:\\coopera_test_anchor", purpose="ANCORA")
        assert_item04_contract(self, res_anc, "C:\\coopera_test_anchor", "ANCORA", None)

        res_ref = validate_path_lexical("C:\\Coopera\\Prod", purpose="REFERENCIA_PROTEGIDA")
        assert_item04_contract(self, res_ref, "C:\\Coopera\\Prod", "REFERENCIA_PROTEGIDA", None)

        # Raiz pura C:\ é rejeitada nessas finalidades (exigem componentes)
        with self.assertRaises(LexicalValidationError) as ctx1:
            validate_path_lexical("C:\\", purpose="ANCORA")
        self.assertEqual(ctx1.exception.code, "LEX_FINALIDADE")

        with self.assertRaises(LexicalValidationError) as ctx2:
            validate_path_lexical("C:\\", purpose="REFERENCIA_PROTEGIDA")
        self.assertEqual(ctx2.exception.code, "LEX_FINALIDADE")

    def test_todas_as_9_finalidades_sessao_separadas(self) -> None:
        """Passo 16.3: Aceitação nominal das 9 finalidades de sessão estruturadas."""
        anchor = TEST_VALID_ANCHOR
        uuid_val = TEST_VALID_UUID
        session_root = f"{anchor}\\coopera_test_{uuid_val}"
        data_root = f"{session_root}\\data_{uuid_val}"

        cases = [
            ("SESSAO", session_root),
            ("DADOS", data_root),
            ("BANCO_TESTE", f"{data_root}\\test.db"),
            ("WAL_TESTE", f"{data_root}\\test.db-wal"),
            ("SHM_TESTE", f"{data_root}\\test.db-shm"),
            ("LOGS", f"{session_root}\\audit_logs"),
            ("TEMP", f"{session_root}\\temp"),
            ("BASETEMP", f"{session_root}\\pytest_basetemp"),
            ("CACHE", f"{session_root}\\pytest_cache"),
        ]

        for purpose, path in cases:
            with self.subTest(purpose=purpose, path=path):
                res = validate_path_lexical(
                    path, purpose=purpose, anchor=anchor, expected_uuid=uuid_val
                )
                assert_item04_contract(self, res, path, purpose, uuid_val)

    def test_rejeicao_desvios_estruturais_sessao(self) -> None:
        """Passo 16.3: Rejeição de desvios estruturais em caminhos de sessão."""
        anchor = TEST_VALID_ANCHOR
        uuid_val = TEST_VALID_UUID
        session_root = f"{anchor}\\coopera_test_{uuid_val}"
        data_root = f"{session_root}\\data_{uuid_val}"

        # LOGS colocado indevidamente dentro de dados
        caminho_logs_em_dados = f"{data_root}\\audit_logs"
        with self.assertRaises(LexicalValidationError) as ctx1:
            validate_path_lexical(
                caminho_logs_em_dados,
                purpose="LOGS",
                anchor=anchor,
                expected_uuid=uuid_val,
            )
        self.assertEqual(ctx1.exception.code, "LEX_FINALIDADE")

        # BANCO colocado indevidamente fora de dados
        caminho_banco_fora_dados = f"{session_root}\\test.db"
        with self.assertRaises(LexicalValidationError) as ctx2:
            validate_path_lexical(
                caminho_banco_fora_dados,
                purpose="BANCO_TESTE",
                anchor=anchor,
                expected_uuid=uuid_val,
            )
        self.assertEqual(ctx2.exception.code, "LEX_FINALIDADE")


class TestPathValidationAnchorConfig(unittest.TestCase):
    """Classe 8: Validação dos parâmetros de configuração de âncora e UUID."""

    def test_ancora_configuracao_cenarios(self) -> None:
        """Passo 16.2: Cenários de erro na configuração da âncora."""
        session_path = f"{TEST_VALID_ANCHOR}\\coopera_test_{TEST_VALID_UUID}"

        # 1. Âncora ausente: strict_none, __cause__ is None
        with self.assertRaises(ConfigurationError) as ctx1:
            validate_path_lexical(
                session_path,
                purpose="SESSAO",
                anchor=None,
                expected_uuid=TEST_VALID_UUID,
            )
        self.assertIsNone(ctx1.exception.__cause__)

        # 2. Âncora de tipo inválido: causa LEX_TIPO
        with self.assertRaises(ConfigurationError) as ctx2:
            validate_path_lexical(
                session_path,
                purpose="SESSAO",
                anchor=123,
                expected_uuid=TEST_VALID_UUID,
            )
        self.assertIsInstance(ctx2.exception.__cause__, LexicalValidationError)
        self.assertEqual(ctx2.exception.__cause__.code, "LEX_TIPO")

        # 3. Âncora contendo '/': causa LEX_BARRA
        with self.assertRaises(ConfigurationError) as ctx3:
            validate_path_lexical(
                session_path,
                purpose="SESSAO",
                anchor="C:/coopera_test_anchor",
                expected_uuid=TEST_VALID_UUID,
            )
        self.assertIsInstance(ctx3.exception.__cause__, LexicalValidationError)
        self.assertEqual(ctx3.exception.__cause__.code, "LEX_BARRA")

    def test_expected_uuid_configuracao_cenarios(self) -> None:
        """Passo 16.2: Cenários de expected_uuid ausente ou inválido sob oráculo legacy_null."""
        session_path = f"{TEST_VALID_ANCHOR}\\coopera_test_{TEST_VALID_UUID}"
        invalid_uuids = [
            None,
            123,
            "12345",
            "D3C3A6D4-A23E-4895-B4F7-91F25A713DCF",  # Maiúsculo
            "d3c3a6d4-a23e-1895-b4f7-91f25a713dcf",  # Versão 1
        ]

        for inv_uuid in invalid_uuids:
            with self.subTest(inv_uuid=inv_uuid):
                with self.assertRaises(ConfigurationError) as ctx:
                    validate_path_lexical(
                        session_path,
                        purpose="SESSAO",
                        anchor=TEST_VALID_ANCHOR,
                        expected_uuid=inv_uuid,
                    )
                # Oráculo legacy_null exato: rejeição não apresenta causa LexicalValidationError com code str
                self.assertTrue(
                    not (
                        isinstance(ctx.exception.__cause__, LexicalValidationError)
                        and type(getattr(ctx.exception.__cause__, "code", None)) is str
                    )
                )

    def test_objeto_opaco_instrumentado_em_ancora(self) -> None:
        """Passo 16.2: Objeto opaco comprova ausência de chamadas a __str__, __repr__ e __format__."""
        session_path = f"{TEST_VALID_ANCHOR}\\coopera_test_{TEST_VALID_UUID}"
        opaque = OpaqueAnchorTestObject()

        with self.assertRaises(ConfigurationError) as ctx:
            validate_path_lexical(
                session_path,
                purpose="SESSAO",
                anchor=opaque,
                expected_uuid=TEST_VALID_UUID,
            )
        self.assertIsInstance(ctx.exception.__cause__, LexicalValidationError)
        self.assertEqual(ctx.exception.__cause__.code, "LEX_TIPO")
        self.assertFalse(opaque.str_called)
        self.assertFalse(opaque.repr_called)
        self.assertFalse(opaque.format_called)


class TestPathValidationResultContract(unittest.TestCase):
    """Classe 9: Contrato estrutural ITEM-04 de LexicalValidationResult."""

    def test_resultado_item04_tipos_e_campos(self) -> None:
        """ITEM-04: Tipos nativos exatos, reconstrução e comparison_key em minúsculas."""
        entrada = "C:\\DirA\\SubB"
        res = validate_path_lexical(entrada, purpose="ANCORA")
        assert_item04_contract(self, res, entrada, "ANCORA", None)

    def test_resultado_item04_mutacao_frozen(self) -> None:
        """ITEM-04: Imutabilidade frozen em todos os seis campos para as 12 finalidades."""
        anchor = TEST_VALID_ANCHOR
        uuid_val = TEST_VALID_UUID
        session_root = f"{anchor}\\coopera_test_{uuid_val}"
        data_root = f"{session_root}\\data_{uuid_val}"

        # 12 finalidades contratuais (3 estruturais + 9 de sessão)
        casos_12_finalidades: list[tuple[str, str, dict[str, Any]]] = [
            ("VOLUME", "C:\\", {}),
            ("ANCORA", "C:\\coopera_test_anchor", {}),
            ("REFERENCIA_PROTEGIDA", "C:\\Coopera\\Prod", {}),
            ("SESSAO", session_root, {"anchor": anchor, "expected_uuid": uuid_val}),
            ("DADOS", data_root, {"anchor": anchor, "expected_uuid": uuid_val}),
            ("BANCO_TESTE", f"{data_root}\\test.db", {"anchor": anchor, "expected_uuid": uuid_val}),
            ("WAL_TESTE", f"{data_root}\\test.db-wal", {"anchor": anchor, "expected_uuid": uuid_val}),
            ("SHM_TESTE", f"{data_root}\\test.db-shm", {"anchor": anchor, "expected_uuid": uuid_val}),
            ("LOGS", f"{session_root}\\audit_logs", {"anchor": anchor, "expected_uuid": uuid_val}),
            ("TEMP", f"{session_root}\\temp", {"anchor": anchor, "expected_uuid": uuid_val}),
            ("BASETEMP", f"{session_root}\\pytest_basetemp", {"anchor": anchor, "expected_uuid": uuid_val}),
            ("CACHE", f"{session_root}\\pytest_cache", {"anchor": anchor, "expected_uuid": uuid_val}),
        ]

        tentativas_mutacao = [
            ("raw_input", "outro_caminho"),
            ("drive", "D:\\"),
            ("components", ("modificado",)),
            ("comparison_key", ("d:", "modificado")),
            ("purpose", "OUTRA_FINALIDADE"),
            ("extracted_uuid", "00000000-0000-4000-8000-000000000000"),
        ]

        campos_seis = (
            "raw_input",
            "drive",
            "components",
            "comparison_key",
            "purpose",
            "extracted_uuid",
        )

        for purpose, path, kwargs in casos_12_finalidades:
            res = validate_path_lexical(path, purpose=purpose, **kwargs)

            # Snapshot estrito de tipos e valores dos seis campos antes das tentativas
            snapshot_valores = {c: getattr(res, c) for c in campos_seis}
            snapshot_tipos = {c: type(getattr(res, c)) for c in campos_seis}

            for campo, val in tentativas_mutacao:
                with self.subTest(purpose=purpose, campo=campo):
                    with self.assertRaises(dataclasses.FrozenInstanceError):
                        setattr(res, campo, val)

                    # Após CADA tentativa, confere que todos os seis campos preservam tipos e valores
                    for c in campos_seis:
                        atual = getattr(res, c)
                        self.assertIs(type(atual), snapshot_tipos[c])
                        self.assertEqual(atual, snapshot_valores[c])


class TestPathValidationSqliteTriad(unittest.TestCase):
    """Classe 10: Validação conjunta da tríade SQLite."""

    def test_triade_sucesso_conjunto(self) -> None:
        """Admissão conjunta bem-sucedida de banco, WAL e SHM."""
        data_dir = f"{TEST_VALID_ANCHOR}\\coopera_test_{TEST_VALID_UUID}\\data_{TEST_VALID_UUID}"
        db_path = f"{data_dir}\\test.db"
        wal_path = f"{db_path}-wal"
        shm_path = f"{db_path}-shm"

        retorno = validate_sqlite_triad_lexical(
            db_path, anchor=TEST_VALID_ANCHOR, expected_uuid=TEST_VALID_UUID
        )

        # Exige type(retorno) is tuple e len(retorno) == 3 antes do desempacotamento
        self.assertIs(type(retorno), tuple)
        self.assertEqual(len(retorno), 3)

        res_db, res_wal, res_shm = retorno

        # Validação completa via helper ITEM-04 cobrindo caminhos e finalidades esperadas
        assert_item04_contract(self, res_db, db_path, "BANCO_TESTE", TEST_VALID_UUID)
        assert_item04_contract(self, res_wal, wal_path, "WAL_TESTE", TEST_VALID_UUID)
        assert_item04_contract(self, res_shm, shm_path, "SHM_TESTE", TEST_VALID_UUID)

    def test_triade_rejeicao_atomica(self) -> None:
        """Falha lógica em qualquer componente rejeita a tríade sem retorno parcial."""
        # Âncora de 137 unidades: 137 + 100 = 237 unidades (excede 236 do BANCO_TESTE)
        anchor_137 = "C:\\" + ("a" * 64) + "\\" + ("b" * 64) + "\\" + ("c" * 4)
        caminho_banco_237 = (
            f"{anchor_137}\\coopera_test_{TEST_VALID_UUID}\\data_{TEST_VALID_UUID}\\test.db"
        )
        self.assertEqual(len(caminho_banco_237.encode("utf-16-le")) // 2, 237)

        with self.assertRaises(LexicalValidationError) as ctx:
            validate_sqlite_triad_lexical(
                caminho_banco_237,
                anchor=anchor_137,
                expected_uuid=TEST_VALID_UUID,
            )
        self.assertEqual(ctx.exception.code, "LEX_COMPRIMENTO")


class TestPathValidationDeterminism(unittest.TestCase):
    """Classe 11: Estabilidade dos resultados observados em memória."""

    def test_estabilidade_resultados_observados(self) -> None:
        """Invocação repetida em 50 repetições comprova estabilidade dos resultados e exceções."""
        caminho_valido = "C:\\coopera_test_anchor"
        caminho_invalido = "C:/coopera_test_anchor"

        for _ in range(50):
            res = validate_path_lexical(caminho_valido, purpose="ANCORA")
            assert_item04_contract(self, res, caminho_valido, "ANCORA", None)

            with self.assertRaises(LexicalValidationError) as ctx:
                validate_path_lexical(caminho_invalido, purpose="ANCORA")
            self.assertEqual(ctx.exception.code, "LEX_BARRA")


# =============================================================================
# RUNNER E CARREGADOR AUTÔNOMO
# =============================================================================


def _check_prohibited_modules() -> tuple[bool, set[str]]:
    prohibited_prefixes = ("tests.", "coopera.")
    prohibited_roots = {"tests", "coopera"}
    loaded = set(sys.modules.keys())
    violations = set()
    for mod in loaded:
        if mod in prohibited_roots or any(mod.startswith(p) for p in prohibited_prefixes):
            violations.add(mod)
    return len(violations) == 0, violations


def run_suite() -> int:
    # 1. Configuração dos canais UTF-8
    try:
        if not hasattr(sys.stdout, "reconfigure") or not hasattr(sys.stderr, "reconfigure"):
            sys.stderr.write(
                "[ERRO_INFRAESTRUTURA] Canais padrão não suportam reconfigure UTF-8.\n"
            )
            return EXIT_INFRASTRUCTURE
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception as exc:
        try:
            sys.stderr.write(
                f"[ERRO_INFRAESTRUTURA] Falha na configuração UTF-8 dos canais: {exc}\n"
            )
        except Exception:
            pass
        return EXIT_INFRASTRUCTURE

    # 2. Verificação estrita das flags do interpretador Python (-I -S -B e sem -O)
    if not (
        sys.flags.isolated == 1
        and sys.flags.no_site == 1
        and sys.flags.dont_write_bytecode == 1
        and sys.flags.optimize == 0
    ):
        sys.stderr.write(
            f"[ERRO_INFRAESTRUTURA] Flags do Python inválidas: isolated={sys.flags.isolated}, "
            f"no_site={sys.flags.no_site}, dont_write_bytecode={sys.flags.dont_write_bytecode}, "
            f"optimize={sys.flags.optimize}. Exige-se -I -S -B sem -O.\n"
        )
        return EXIT_INFRASTRUCTURE

    # 3. Conferência retrospectiva de módulos proibidos ANTES do carregamento
    ok_pre, violations_pre = _check_prohibited_modules()
    if not ok_pre:
        sys.stderr.write(
            f"[ERRO_ISOLAMENTO] Módulos proibidos pré-existentes em sys.modules: {violations_pre}\n"
        )
        return EXIT_INFRASTRUCTURE

    # 4. Carregamento explícito do módulo por caminho relativo
    target_path = Path(__file__).resolve().parent.parent / "path_validation.py"
    if not target_path.is_file():
        sys.stderr.write(f"[ERRO_INFRAESTRUTURA] Módulo alvo não localizado: {target_path}\n")
        return EXIT_INFRASTRUCTURE

    spec = importlib.util.spec_from_file_location("_coopera_path_validation_e1", str(target_path))
    if spec is None or spec.loader is None:
        sys.stderr.write("[ERRO_INFRAESTRUTURA] Falha ao construir spec do módulo.\n")
        return EXIT_INFRASTRUCTURE

    mod = importlib.util.module_from_spec(spec)
    sys.modules["_coopera_path_validation_e1"] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        sys.stderr.write(f"[ERRO_INFRAESTRUTURA] Exceção ao executar exec_module: {exc}\n")
        return EXIT_INFRASTRUCTURE

    # Disponibiliza classes e funções no namespace global
    globals()["validate_path_lexical"] = mod.validate_path_lexical
    globals()["validate_sqlite_triad_lexical"] = mod.validate_sqlite_triad_lexical
    globals()["LexicalValidationError"] = mod.LexicalValidationError
    globals()["ConfigurationError"] = mod.ConfigurationError
    globals()["LexicalValidationResult"] = mod.LexicalValidationResult

    # 5. Montagem explícita da suíte (33 métodos nominais)
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    test_classes = [
        TestPathValidationTypes,
        TestPathValidationWhitespace,
        TestPathValidationSeparators,
        TestPathValidationDosAndTraversing,
        TestPathValidationUnicodeAndAlphabet,
        TestPathValidationLengths,
        TestPathValidationPurposes,
        TestPathValidationAnchorConfig,
        TestPathValidationResultContract,
        TestPathValidationSqliteTriad,
        TestPathValidationDeterminism,
    ]
    for cls in test_classes:
        suite.addTests(loader.loadTestsFromTestCase(cls))

    if suite.countTestCases() != EXPECTED_TEST_CASES:
        sys.stderr.write(
            f"[ERRO_INFRAESTRUTURA] Contagem de testes na suíte diverge do planejado: "
            f"planejado={EXPECTED_TEST_CASES}, obtido={suite.countTestCases()}\n"
        )
        return EXIT_INFRASTRUCTURE

    # 6. Execução pelo TextTestRunner
    runner = unittest.TextTestRunner(stream=sys.stderr, verbosity=2)
    result = runner.run(suite)

    # 7. Conferência retrospectiva de módulos proibidos DEPOIS da suíte
    ok_post, violations_post = _check_prohibited_modules()
    if not ok_post:
        sys.stderr.write(
            f"[ERRO_ISOLAMENTO] Módulos proibidos detectados em sys.modules após a suíte: {violations_post}\n"
        )
        return EXIT_INFRASTRUCTURE

    # 8. Avaliação dos critérios cumulativos de término com código 0
    failures_count = len(result.failures)
    errors_count = len(result.errors)
    skipped_count = len(result.skipped)
    expected_failures_count = len(result.expectedFailures)
    unexpected_successes_count = len(result.unexpectedSuccesses)

    success = (
        result.testsRun == EXPECTED_TEST_CASES
        and failures_count == 0
        and errors_count == 0
        and skipped_count == 0
        and expected_failures_count == 0
        and unexpected_successes_count == 0
        and result.wasSuccessful()
    )

    exit_code = (
        EXIT_SUCCESS
        if success
        else (EXIT_FUNCTIONAL_FAILURE if failures_count > 0 else EXIT_TEST_EXECUTION_ERROR)
    )

    summary = {
        "status": "TESTS_COMPLETED" if success else "TESTS_FAILED",
        "tests_planned": EXPECTED_TEST_CASES,
        "tests_run": result.testsRun,
        "failures": failures_count,
        "errors": errors_count,
        "skipped": skipped_count,
        "exit_code": exit_code,
    }
    sys.stdout.write(json.dumps(summary, indent=2) + "\n")
    sys.stdout.flush()

    return exit_code


if __name__ == "__main__":
    exit_code = EXIT_INFRASTRUCTURE
    try:
        exit_code = run_suite()
    except SystemExit:
        exit_code = EXIT_INTERRUPTED
    except KeyboardInterrupt:
        exit_code = EXIT_INTERRUPTED
    except BaseException as exc:
        sys.stderr.write(f"[ERRO_FATAL_INFRAESTRUTURA] Exceção não tratada: {exc}\n")
        exit_code = EXIT_INFRASTRUCTURE

    sys.exit(exit_code)
