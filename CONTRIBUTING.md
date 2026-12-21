# Contribuir com o Nexotiva

O Nexotiva é um aplicativo desktop para gestão de cooperativas rurais. Antes de propor uma mudança, consulte o [guia de desenvolvimento](docs/development.md), a [arquitetura](docs/architecture.md) e a [política de segurança](SECURITY.md).

## Primeiras contribuições

Tarefas pequenas, boas para começar, ficam marcadas com a label [`good first issue`](https://github.com/leonardopequenoreis-wq/nexotiva/labels/good%20first%20issue). Cada uma diz o que fazer e como saber que terminou. Comente na issue antes de começar, para ninguém fazer a mesma tarefa em paralelo. Issues e pull requests em inglês também são bem-vindos.

## Relatos de defeitos

Informe a versão do Nexotiva, a versão do Windows, o fluxo afetado e o comportamento esperado. Use uma base de demonstração com dados sintéticos. Para problemas visuais, informe resolução, escala do Windows e o perfil do operador.

Use o canal da política de segurança para relatos sobre acesso indevido, credenciais ou exposição de dados. Exclua dados de cooperados, cópias de segurança, planilhas reais, chaves, caminhos pessoais e capturas com informações identificáveis de issues e pull requests.

## Alterações no código

1. Mantenha o escopo do pull request concentrado em uma mudança.
2. Preserve a separação entre interface, serviços, domínio e persistência. Use `Decimal` para valores monetários.
3. Acrescente uma regressão que exercite o fluxo afetado. Para interface, cubra também o estado após erro ou cancelamento quando aplicável.
4. Rode Ruff e a suíte sintética documentada no [guia de desenvolvimento](docs/development.md). Informe o ambiente, o resultado e os cenários pendentes no pull request.

Contribuições para o código devem ser compatíveis com a [licença Apache-2.0](LICENSE). Preserve os avisos de terceiros ao alterar o empacotamento.
