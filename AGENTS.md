# AGENTS.md — Diretrizes para Agentes de IA e Desenvolvedores

Este documento estabelece os padrões e regras inegociáveis para agentes autônomos e desenvolvedores que trabalham no projeto **Nexotiva**.

---

## 1. Princípios Arquiteturais Inegociáveis

1. **Separação Rigorosa de Camadas**:
   $$\text{Apresentação (PySide6)} \longrightarrow \text{Aplicação (Serviços e DTOs)} \longrightarrow \text{Domínio (Entidades e Regras)} \longrightarrow \text{Repositórios} \longrightarrow \text{SQLite}$$
   * **Nunca** coloque consultas SQL, chamadas ao SQLAlchemy ou lógica de banco de dados diretamente em componentes visuais (Views, Dialogs, Widgets).
   * A camada de apresentação deve comunicar-se exclusivamente com os **Serviços de Aplicação** através de **DTOs**.

2. **Precisão Monetária com `Decimal`**:
   * **Nunca** use tipos `float` para cálculos monetários ou armazenamento de valores em moeda.
   * Use sempre `Decimal` do módulo `decimal` padrão do Python, formatado com 2 casas decimais.
   * No banco de dados, utilize `Numeric(12, 2, asdecimal=True)`.

3. **Arquitetura Offline-First e Sync-Ready**:
   * Toda entidade persistente deve conter UUID v4 como chave primária, campos de timestamp UTC (`created_at`, `updated_at`), suporte a *soft delete* (`deleted_at`), `version`, `device_id` e `sync_status`.
   * Registros financeiros e dados de cooperados não devem sofrer *hard delete* (exclusão física) sem justificativa estrita, para preservar a rastreabilidade e integridade de sincronização com o futuro aplicativo Android de Diário de Campo.

4. **Trilha de Auditoria**:
   * Toda alteração de estado (criação, edição, inativação) deve ser registrada na tabela `audit_logs` através do repositório correspondente.

---

## 2. Padrões de Código e Qualidade

1. **Testes Automatizados**:
   * Toda nova funcionalidade deve ser acompanhada de testes unitários ou de integração no diretório `tests/`.
   * Todos os cálculos econômico-financeiros devem possuir fórmulas documentadas em docstrings e testes de borda.
   * Antes de concluir qualquer tarefa, execute:
     ```powershell
     .\.venv\Scripts\python.exe -B scripts\run_synthetic_tests.py
     ```

2. **Linting e Formatação**:
   * O código deve estar 100% em conformidade com o Ruff.
   * Execute antes de finalizar:
     ```powershell
     ruff check .
     ```

3. **Validação de Entrada**:
   * Dados sensíveis ou estruturados (como CPF e valores em moeda) devem ser validados na camada de domínio e formatados na camada utilitária.

4. **Idiomas**:
   * A interface com o usuário (telas, mensagens de erro, botões, relatórios) deve ser redigida em **português brasileiro (pt-BR)** claro e acessível a produtores rurais.
   * O código-fonte interno (nomes de classes, métodos, atributos e docstrings técnicas) pode ser em português ou inglês, mantendo a consistência dos módulos existentes.

---

## 3. Decisões Técnicas e Extensibilidade

* Se encontrar uma regra de negócio que ainda não foi especificada pelos mantenedores ou equipe de negócio, registre explicitamente a marcação `DECISÃO PENDENTE:` no código e implemente a alternativa mais simples e reversível.
* Não adicione frameworks pesados ou tecnologias cloud/web sem necessidade estrita.
* Mantenha o sistema focado no contexto de cooperativas rurais agroextrativistas amazônicas.
