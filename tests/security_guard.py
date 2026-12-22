# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Guarda de segurança para validação estrita e fail-closed do ambiente de testes.

Impede categoricamente a execução de qualquer suíte de testes caso o ambiente não
esteja comprovadamente isolado em diretório temporário exclusivo por GUID, com
caminhos canônicos, ausência de links simbólicos/junções e sem colisão com caminhos
permanentes do sistema operacional ou da cooperativa.
"""

import os
import re
import stat
import tempfile
import uuid
from pathlib import Path

from tests.path_validation import LexicalValidationError, validate_path_lexical

GUID_PATTERN = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


class SecurityIsolationError(RuntimeError):
    """Lançada quando o ambiente de testes não atende aos requisitos inegociáveis de isolamento."""

    pass


def _is_symlink_or_reparse_point(path: Path) -> bool:
    """Verifica se um caminho é link simbólico ou ponto de nova análise (junction/reparse point no Windows)."""
    if path.is_symlink():
        return True
    try:
        st = os.lstat(str(path))
        if hasattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT") and hasattr(st, "st_file_attributes"):
            if bool(st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return True
    except (OSError, ValueError):
        pass
    return False


def _is_key_within(child_key: tuple[str, ...], parent_key: tuple[str, ...], *, strict: bool) -> bool:
    """Compara chaves lexicais normalizadas sem consultar o sistema de arquivos."""
    if strict and len(child_key) <= len(parent_key):
        return False
    if len(child_key) < len(parent_key):
        return False
    return child_key[: len(parent_key)] == parent_key


def _validate_lexical_and_confinement(
    data_dir_raw: str,
    db_path_raw: str,
    temp_root_raw: str,
):
    """Barreira 1: validação lexical pura (COOPERA-LEX-01) e confinamento lexical antes de qualquer I/O."""
    try:
        data_res = validate_path_lexical(data_dir_raw, purpose="ANCORA")
    except LexicalValidationError as exc:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: Caminho COOPERA_DATA_DIR lexicalmente inválido [{exc.code}]: {exc.message}"
        ) from exc

    try:
        db_res = validate_path_lexical(db_path_raw, purpose="ANCORA")
    except LexicalValidationError as exc:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: Caminho COOPERA_DB_PATH lexicalmente inválido [{exc.code}]: {exc.message}"
        ) from exc

    try:
        temp_res = validate_path_lexical(temp_root_raw, purpose="ANCORA")
    except LexicalValidationError as exc:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: Raiz temporária do sistema operacional lexicalmente inválida [{exc.code}]: {exc.message}"
        ) from exc

    if data_res.comparison_key == temp_res.comparison_key:
        raise SecurityIsolationError(
            "BLOQUEIO FAIL-CLOSED: O diretório de testes não pode ser a raiz temporária do sistema operacional. "
            "Exige-se subdiretório exclusivo identificado por GUID."
        )

    if not _is_key_within(data_res.comparison_key, temp_res.comparison_key, strict=True):
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O diretório de testes '{data_dir_raw}' está fora da raiz temporária "
            f"do sistema operacional ('{temp_root_raw}'). Acesso a caminhos permanentes é proibido."
        )

    if not _is_key_within(db_res.comparison_key, data_res.comparison_key, strict=True):
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O banco de testes '{db_path_raw}' não reside dentro "
            f"do diretório de dados exclusivo '{data_dir_raw}'."
        )

    dir_name = data_res.components[-1]
    guid_match = GUID_PATTERN.search(dir_name)
    if not guid_match:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O diretório de dados '{dir_name}' não possui um GUID/UUID v4 "
            "exclusivo em seu nome. Padrão exigido: conter [0-9a-fA-F]{8}-...-[0-9a-fA-F]{12}."
        )
    try:
        uuid.UUID(guid_match.group(0))
    except ValueError as exc:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O identificador '{guid_match.group(0)}' não é um UUID/GUID válido."
        ) from exc

    return data_res, db_res, temp_res


def _verify_authorized_scope(data_res, cwd_raw: str, home_raw: str) -> None:
    """Barreira 2: verifica autorização e exclusão de áreas protegidas antes de qualquer I/O nos alvos."""
    try:
        cwd_res = validate_path_lexical(cwd_raw, purpose="REFERENCIA_PROTEGIDA")
    except LexicalValidationError as exc:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: Referência protegida do repositório/workspace lexicalmente inválida "
            f"[{exc.code}]: {exc.message}"
        ) from exc

    if _is_key_within(data_res.comparison_key, cwd_res.comparison_key, strict=False):
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O diretório de testes '{data_res.raw_input}' reside dentro do repositório/workspace. "
            "Testes devem executar estritamente fora da árvore do projeto."
        )

    try:
        home_res = validate_path_lexical(home_raw, purpose="REFERENCIA_PROTEGIDA")
    except LexicalValidationError as exc:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: Referência protegida da pasta home do usuário lexicalmente inválida "
            f"[{exc.code}]: {exc.message}"
        ) from exc

    if data_res.comparison_key == home_res.comparison_key:
        raise SecurityIsolationError(
            "BLOQUEIO FAIL-CLOSED: O diretório de testes não pode ser a raiz da pasta home do usuário."
        )


def assert_disposable_test_environment(
    data_dir_override: str | Path | None = None,
    db_path_override: str | Path | None = None,
    temp_root_override: str | Path | None = None,
) -> None:
    """Valida que o ambiente de teste é estritamente isolado, canônico e descartável.

    Ordem obrigatória (E6 seção 7.1 / ACH-01):
    1. Validação lexical pura (COOPERA-LEX-01) e comprovação de confinamento lexical.
    2. Verificação de autorização e exclusão de escopos protegidos (workspace/home).
    3. Inspeção física no sistema de arquivos (existência, resolve estrito, reparse/junctions).
    """
    data_dir_raw = (
        str(data_dir_override)
        if data_dir_override is not None
        else os.environ.get("COOPERA_DATA_DIR", "").strip()
    )
    db_path_raw = (
        str(db_path_override)
        if db_path_override is not None
        else os.environ.get("COOPERA_DB_PATH", "").strip()
    )

    # 1. Presença obrigatória
    if not data_dir_raw:
        raise SecurityIsolationError(
            "BLOQUEIO FAIL-CLOSED: Variável COOPERA_DATA_DIR não está definida ou está vazia. "
            "A execução de testes requer diretório temporário exclusivo por GUID."
        )

    if not db_path_raw:
        raise SecurityIsolationError(
            "BLOQUEIO FAIL-CLOSED: Variável COOPERA_DB_PATH não está definida ou está vazia. "
            "A execução de testes requer caminho de banco isolado dentro de COOPERA_DATA_DIR."
        )

    # Barreira 1: Validação lexical pura e confinamento lexical (ZERO consultas físicas aos caminhos recebidos)
    temp_root_raw = (
        str(temp_root_override)
        if temp_root_override is not None
        else tempfile.gettempdir()
    )
    data_res, _db_res, _temp_res = _validate_lexical_and_confinement(
        data_dir_raw=data_dir_raw,
        db_path_raw=db_path_raw,
        temp_root_raw=temp_root_raw,
    )

    # Barreira 2: Verificação de autorização e exclusão de áreas protegidas (ZERO consultas físicas aos alvos)
    _verify_authorized_scope(
        data_res=data_res,
        cwd_raw=os.getcwd(),
        home_raw=os.path.expanduser("~"),
    )

    # Barreira 3: Inspeção física (somente após aprovação lexical e de autorização)
    data_dir_path = Path(data_dir_raw)
    db_path_path = Path(db_path_raw)

    # 3. Existência física do diretório de dados
    if not data_dir_path.exists():
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O diretório de dados isolado '{data_dir_path}' não existe no disco. "
            "O runner de testes deve criar o diretório exclusivo antes de iniciar a suíte."
        )

    if not data_dir_path.is_dir():
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O caminho '{data_dir_path}' não é um diretório."
        )

    # 4. Resolução canônica estrita
    try:
        canonical_data_dir = data_dir_path.resolve(strict=True)
    except Exception as exc:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: Falha ao resolver caminho canônico de '{data_dir_path}': {exc}"
        ) from exc

    try:
        canonical_temp_root = Path(temp_root_raw).resolve(strict=True)
    except Exception as exc:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: Falha ao resolver raiz temporária do sistema operacional: {exc}"
        ) from exc

    # 5. Confinamento estrutural dentro da raiz temporária
    try:
        is_inside_temp = canonical_data_dir.is_relative_to(canonical_temp_root)
    except AttributeError:
        # Fallback para versões mais antigas do Python se aplicável
        try:
            canonical_data_dir.relative_to(canonical_temp_root)
            is_inside_temp = True
        except ValueError:
            is_inside_temp = False

    if not is_inside_temp:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O diretório de testes '{canonical_data_dir}' está fora da raiz temporária "
            f"do sistema operacional ('{canonical_temp_root}'). Acesso a caminhos permanentes é proibido."
        )

    # 6. Proibição de uso da raiz temporária diretamente
    if canonical_data_dir == canonical_temp_root:
        raise SecurityIsolationError(
            "BLOQUEIO FAIL-CLOSED: O diretório de testes não pode ser a raiz temporária do sistema operacional. "
            "Exige-se subdiretório exclusivo identificado por GUID."
        )

    # 7. Bloqueio de caminhos relativos ao workspace ou à pasta de usuário permanente
    canonical_cwd = Path.cwd().resolve(strict=True)
    try:
        if canonical_data_dir == canonical_cwd or canonical_data_dir.is_relative_to(canonical_cwd):
            raise SecurityIsolationError(
                f"BLOQUEIO FAIL-CLOSED: O diretório de testes '{canonical_data_dir}' reside dentro do repositório/workspace. "
                "Testes devem executar estritamente fora da árvore do projeto."
            )
    except (ValueError, AttributeError):
        pass

    try:
        canonical_home = Path.home().resolve(strict=True)
        if canonical_data_dir == canonical_home:
            raise SecurityIsolationError(
                "BLOQUEIO FAIL-CLOSED: O diretório de testes não pode ser a raiz da pasta home do usuário."
            )
    except (ValueError, AttributeError):
        pass

    # 8. Verificação do banco de dados dentro do diretório de dados canônico
    db_parent = db_path_path.parent
    if not db_parent.exists():
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O diretório pai do banco de dados '{db_parent}' não existe."
        )

    try:
        canonical_db_parent = db_parent.resolve(strict=True)
    except Exception as exc:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: Falha ao resolver caminho canônico do pai do banco '{db_parent}': {exc}"
        ) from exc

    canonical_db_path = canonical_db_parent / db_path_path.name
    if db_path_path.exists():
        canonical_db_path = db_path_path.resolve(strict=True)

    try:
        is_db_inside_data = canonical_db_path.is_relative_to(canonical_data_dir)
    except AttributeError:
        try:
            canonical_db_path.relative_to(canonical_data_dir)
            is_db_inside_data = True
        except ValueError:
            is_db_inside_data = False

    if not is_db_inside_data:
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O banco de testes '{canonical_db_path}' não reside dentro "
            f"do diretório de dados exclusivo '{canonical_data_dir}'."
        )

    # 9. Bloqueio rigoroso de links simbólicos, junções (junctions) e reparse points
    # Inspeciona componentes desde o data_dir até a raiz temporária
    current = canonical_data_dir
    while current != canonical_temp_root and current != current.parent:
        if _is_symlink_or_reparse_point(current):
            raise SecurityIsolationError(
                f"BLOQUEIO FAIL-CLOSED: Link simbólico ou junção (junction) detectado no componente: '{current}'."
            )
        current = current.parent

    # Inspeciona também o diretório original fornecido antes de resolver
    if _is_symlink_or_reparse_point(data_dir_path):
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O diretório de dados fornecido '{data_dir_path}' é um link simbólico ou junção."
        )

    if _is_symlink_or_reparse_point(db_parent):
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O diretório do banco '{db_parent}' é um link simbólico ou junção."
        )

    if db_path_path.exists() and _is_symlink_or_reparse_point(db_path_path):
        raise SecurityIsolationError(
            f"BLOQUEIO FAIL-CLOSED: O arquivo do banco '{db_path_path}' é um link simbólico ou junção."
        )
