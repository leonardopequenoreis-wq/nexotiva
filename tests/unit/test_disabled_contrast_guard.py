# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Botão desativado precisa se distinguir do ativo no tema em uso (B13, 7/12/2026).

Decisão do responsável pelo produto, "Corrigir só ao ativar o tema": o tema de alto contraste existe
mas não está ativo; nele o texto desativado (``text_muted``) fica quase igual ao ativo
(``text_primary``), contraste 1,44:1 entre os dois. Nada muda agora. Este guarda falha se um tema
com essa falha for ativado: antes de ativar, distinga o botão desativado (texto mais claro e borda
tracejada, por exemplo).
"""

import pytest

from coopera.presentation.styles import tokens
from coopera.presentation.styles.tokens import THEMES, contrast_ratio

# Contraste mínimo entre o texto ativo e o desativado para a diferença ser visível. O tema claro em
# uso tem 2,36:1; o escuro, 2,45:1.
MIN_ENABLED_VS_DISABLED = 2.0


def _enabled_vs_disabled(theme) -> float:
    return contrast_ratio(theme.colors.text_primary, theme.colors.text_muted)


def test_theme_in_use_shows_disabled_buttons_apart():
    assert _enabled_vs_disabled(tokens.ACTIVE_THEME) >= MIN_ENABLED_VS_DISABLED


@pytest.mark.parametrize("name", sorted(THEMES))
def test_a_theme_that_hides_disabled_buttons_is_not_active(name):
    theme = THEMES[name]
    if _enabled_vs_disabled(theme) < MIN_ENABLED_VS_DISABLED:
        assert theme is not tokens.ACTIVE_THEME, (
            f"O tema {name!r} está ativo, mas o botão desativado não se distingue do ativo "
            f"({_enabled_vs_disabled(theme):.2f}:1). Corrija antes de ativar (B13)."
        )


def test_known_gap_in_the_high_contrast_theme_is_still_recorded():
    # Se o tema for corrigido, este teste avisa para atualizar o registro da decisão B13.
    assert round(_enabled_vs_disabled(THEMES["high_contrast"]), 2) == 1.44
