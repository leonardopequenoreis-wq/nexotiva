# Preparar uma publicação pública

## Origem do código

Use uma cópia verificada dos arquivos da revisão aprovada para inicializar um repositório independente. Mantenha o repositório de desenvolvimento privado. Um fork ou um espelho leva referências e histórico da origem.

Confira o conteúdo do snapshot, a revisão registrada e o SHA-256 do arquivo. Preserve `LICENSE`, `NOTICE` e os avisos de terceiros. Revise fixtures e imagens para garantir que usam dados sintéticos.

## Configuração no GitHub

- Configure a proteção de `main` para impedir force push, exigir pull request e exigir os checks de segurança e testes que aparecerem na primeira execução. Ajuste as exigências de revisão à equipe que poderá aprovar mudanças.
- Confira Dependency Graph, alertas do Dependabot, Secret Scanning e Push Protection conforme a disponibilidade do plano. Ative o canal privado de relatos descrito em [SECURITY.md](../SECURITY.md).
- Revise permissões do token de Actions, integrações instaladas e os arquivos que cada workflow publica. Confira a página de segurança e a primeira execução dos checks antes de anunciar o projeto.

[Proteções de branch](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets) · [Recursos de segurança](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-security-and-analysis-settings-for-your-repository)

## Distribuição Windows

Gere o executável, o ZIP, o inventário CycloneDX e o manifesto SHA-256 conforme o [README](../README.md#empacotamento-windows-exe). Valide a inicialização e uma atualização de banco em ambiente descartável no Windows. Organize a distribuição binária em GitHub Releases e associe os artefatos à revisão usada no build. Para uma distribuição assinada, use um certificado de assinatura protegido e publique a identidade do assinante.
