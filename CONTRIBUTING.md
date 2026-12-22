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

### Direitos autorais e licença em cada arquivo

Todo arquivo-fonte começa com o detentor dos direitos autorais e a licença:

```python
# Copyright 2026 Nome de quem escreveu
# SPDX-License-Identifier: Apache-2.0
```

Quem contribui mantém os direitos sobre o que escreveu e o licencia ao projeto pela Apache-2.0. Em arquivo novo, use o seu nome ou `Nexotiva contributors`. Em arquivo existente, preserve a linha que já está lá. O teste `tests/unit/test_license_headers.py` acusa o arquivo sem cabeçalho.

## Revisão de código

> *English summary: every change reaches `main` through a pull request. It is merged only after all required checks pass on a branch that is up to date with `main`, every review conversation is resolved, and a maintainer has reviewed it against the checklist below. Contributions from outside the maintainer team need an explicit approval.*

### Como a revisão acontece

1. Toda mudança chega à `main` por pull request. A `main` não aceita push direto, força de push nem exclusão.
2. Na primeira contribuição de uma pessoa, a CI só roda depois que um mantenedor lê o diff e aprova a execução. Isso evita rodar código desconhecido sem revisão.
3. Um mantenedor revisa o diff inteiro, comenta no próprio pull request e, quando necessário, pede mudanças. Quem propôs responde ou ajusta, e cada conversa precisa ser resolvida antes do merge.
4. Se a `main` avançar, a branch precisa ser atualizada e passar de novo pela CI, para que a versão testada seja exatamente a que entra.
5. O merge é feito por rebase, mantendo o histórico linear e a autoria original de cada commit.

### O que o revisor confere

- **Correção:** a mudança resolve o que a descrição promete e não altera outros comportamentos. Casos de borda e de erro têm tratamento.
- **Testes:** há teste novo ou ajustado que falharia sem a mudança. Os testes usam apenas dados sintéticos.
- **Arquitetura:** a interface fala só com serviços e DTOs, sem SQL ou SQLAlchemy em telas. Valores monetários usam `Decimal`. Entidades persistentes mantêm UUID, carimbos de data em UTC, exclusão lógica e registro em `audit_logs`.
- **Segurança:** entradas validadas na camada de domínio, SQL só por ORM ou parâmetros, nenhum segredo, caminho pessoal ou dado real no diff, e nenhum novo uso de rede, subprocesso ou desserialização sem justificativa.
- **Dependências:** dependência nova só com motivo explicado, versão fixada e hash no `requirements.lock`.
- **Banco de dados:** alteração de esquema só com migração Alembic reversível e teste de atualização a partir de uma base anterior.
- **Interface e textos:** mensagens em português claro, acessíveis a quem não é da área de tecnologia.
- **Documentação:** guias e `CHANGELOG.md` atualizados quando o comportamento visível muda.

### Quando um pull request é aceito

Um pull request só é mesclado quando todas as condições abaixo valem ao mesmo tempo:

- os checks obrigatórios passaram:
  - Ruff, Bandit e pip-audit;
  - Gitleaks e Semgrep;
  - testes unitários e de integração no Windows;
  - os quatro alvos de fuzzing do Atheris;
- a branch está atualizada com a `main`;
- todas as conversas da revisão estão resolvidas;
- o revisor conferiu os itens da lista acima;
- contribuições de fora da equipe de mantenedores têm aprovação explícita de um mantenedor.

As regras de merge, de pull request obrigatório e de checks obrigatórios são aplicadas pelo GitHub no conjunto de regras da `main`. O CodeQL também analisa cada pull request, e os alertas dele são tratados antes do merge.
