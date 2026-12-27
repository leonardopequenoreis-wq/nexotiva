# Roadmap de Desenvolvimento do Nexotiva

Planejamento evolutivo para o desenvolvimento progressivo do software, garantindo integridade de dados e adequação operacional às cooperativas rurais.

---

### [x] VERSÃO 0.1 — Fundação e Fluxos Centrais (Concluído)
* [x] Estrutura do projeto modular desacoplada em camadas (*Presentation → Application → Domain → Repository → SQLite*).
* [x] Ambiente de dependências (PySide6, SQLAlchemy 2.0, Alembic, pytest, ruff).
* [x] Banco de dados SQLite local no diretório do usuário Windows (`%LOCALAPPDATA%/Coopera/`).
* [x] Suporte a UUID v4, timestamps UTC, soft delete, versionamento otimista e trilha de auditoria.
* [x] Cálculos econômicos exatos com tipo `Decimal` (prevenção contra ponto flutuante).
* [x] Módulo **Cooperados** completo: cadastro, edição, busca em tempo real, inativação e detalhamento.
* [x] Módulo **Financeiro** básico: entradas (receitas), saídas (despesas), categorias padronizadas e saldo do período.
* [x] **Dashboard Operacional** com indicadores reais (cooperados ativos, entradas do mês, saídas do mês, saldo).
* [x] Suíte de testes automatizados com 100% de aprovação e conformidade com Ruff.
* [x] Script opcional de povoamento com dados sintéticos de demonstração (`scripts/seed_data.py`).

---

### [x] VERSÃO 0.2 — Produtos e Registro de Produção (Concluído)
* [x] Cadastro dinâmico de produtos florestais e agroflorestais (açaí, castanha-do-brasil, cacau de várzea, óleos vegetais, meliponicultura, sementes e mudas).
* [x] Catálogo integrado de produtos com unidades de medida regionais (lata de 14 kg, kg, litro, dúzia, muda).
* [x] Módulo de **Produção**: registro de colheitas e entregas por cooperado, data, produto, quantidade física, preço unitário e valor total calculado.
* [x] Rastreabilidade de lotes (`lot_or_location`) vinculada ao cooperado, comunidade e propriedade de origem.
* [x] Totais consolidados em tempo real no Dashboard (lotes do mês, volume e valor gerado).
* [x] Filtros combinados por período, cooperado e produto com cálculo automático de totais por unidade física.
* [x] Migração de banco Alembic (`002_production_module`) e suíte de testes com 40 testes aprovados.

---

### [x] VERSÃO 0.3 — Vendas e Controle de Estoque (Concluído)
* [x] Módulo de **Compradores**: cadastro de clientes institucionais (PAA/PNAE), agroindústrias, feirantes, atacadistas e privados, com validação de CPF/CNPJ.
* [x] Módulo de **Vendas**: contratos de fornecimento, múltiplos itens, cálculo rigoroso de subtotal e total com `Decimal`.
* [x] Módulo de **Estoque**: livro razão Kardex imutável com rastreabilidade de entradas (`ENTRY_PRODUCTION`, `ENTRY_INVENTORY_ADJUSTMENT`, `ENTRY_SALE_REVERSAL`) e saídas (`EXIT_SALE`, `EXIT_LOSS`, `EXIT_INVENTORY_ADJUSTMENT`).
* [x] Saldo de estoque físico calculado dinamicamente em tempo real: $\sum \text{Entradas} - \sum \text{Saídas}$.
* [x] Baixa automática no estoque ao confirmar venda e estorno compensatório ao cancelar.
* [x] Telas integradas no PySide6 (`SalesView` e `InventoryView`) com diálogos modais interativos.
* [x] Migração de banco Alembic (`003_sales_and_inventory_tables`) e 67 testes automatizados aprovados.

---

### [x] VERSÃO 0.4 — Custos de Produção e Indicadores Econômicos Avançados (Concluído)
* [x] Alocação de custos por produto, atividade e período (`INPUTS`, `PACKAGING`, `TRANSPORT`, `LABOR`, `OTHER_DIRECT`, `INDIRECT`).
* [x] Métodos de alocação: direta (`DIRECT`) e proporcional à receita (`PROPORTIONAL`).
* [x] Indicadores econômicos calculados sob demanda: Custo Unitário de Produção (CUP), Margem Bruta (R$ e %), Ponto de Equilíbrio (PE) e Receita Média por Cooperado.
* [x] Telas integradas no PySide6: `CostsView` (lançamento e filtros) e `EconomicView` (painel gerencial e indicadores).
* [x] Migração de banco Alembic (`004_production_costs`) e 100 testes automatizados aprovados com 100% de sucesso.

---

### [x] VERSÃO 0.5 — Relatórios Gerenciais e Exportações (Concluído)
* [x] Emissão de relatórios formais em formato **PDF** (A4) via motor nativo PySide6 para prestação de contas em assembleias gerais.
* [x] Tipos de relatórios: Demonstrativo Financeiro, Produção e Entregas por Cooperado e Boletim de Indicadores Econômicos & Viabilidade.
* [x] Exportação de dados financeiros, de produção e de indicadores em **XLSX** nativo com cabeçalhos institucionais via `openpyxl`; **CSV** (pt-BR com `;` e BOM) para a base de pesquisa pseudonimizada.
* [x] Extrator de base de dados pseudonimizada (`PseudonymizationService`) para análises socioeconômicas em conformidade com a LGPD.
* [x] Tela gráfica **`ReportsView`** integrada na navegação principal do sistema.
* [x] Suíte de testes com 111 testes automatizados aprovados com 100% de sucesso.

---

### [x] VERSÃO 0.6 — Backup Físico e Restauração Segura (Concluído)
* [x] Formato padronizado de arquivo **`.coopera-backup`** (ZIP estruturado defensivo com `metadata.json` e `database.sqlite`).
* [x] Validação rigorosa contra Zip Slip, path traversal, drive letters, nomes duplicados e limites de descompressão antes de qualquer extração.
* [x] Verificação de integridade física via **SHA-256**, `PRAGMA integrity_check` e `PRAGMA foreign_key_check`.
* [x] Manifesto `metadata.json` completo aferido diretamente a partir do snapshot físico isolado (contagens, hashes, cooperativa e versão).
* [x] Política estrita de compatibilidade de schema na v0.6 (`CURRENT_SCHEMA_VERSION == "004_production_costs"`).
* [x] Abstração **`DatabaseManager`** com máquina de estados de manutenção (`NORMAL`, `RESTORE_PREPARATION`, `RESTORING`, `VALIDATING`, `ROLLING_BACK`), drenagem controlada de escritas concorrentes e liberação de conexões.
* [x] Geração de **Safety Snapshot** automático pré-restauração com possibilidade de rollback integral e imediato.
* [x] Staging final no **mesmo filesystem e diretório** do banco ativo (`coopera.restore.tmp` -> `coopera.db`), substituição atômica com retentativa contra locks no Windows e limpeza profilática de arquivos `-wal` e `-shm`.
* [x] Validação completa pós-substituição executada diretamente sobre o banco reconectado e ativo antes da liberação do sistema.
* [x] Interface gráfica **`BackupView`** em PySide6 com execução em background via `QThread`, diálogo de confirmação com tabela de metadados e barreira de segurança exigindo digitação textual da palavra **`RESTAURAR`**.
* [x] Registro de auditoria de eventos `BACKUP_CREATED` e `BACKUP_RESTORED` com trilha de integridade.
* [x] 126 testes automatizados aprovados (100% de sucesso) e 100% em conformidade com o Ruff.

---

### [x] VERSÃO 0.7 — Controle de Acesso e Auditoria Visual (Concluído)
* [x] Perfis de usuário (Administrador, Gestor, Financeiro, Técnico, Consulta) com RBAC estrito e modelo *deny-by-default* aplicado em todos os serviços da camada de aplicação.
* [x] Matriz com 19 permissões atômicas granulares (`MEMBER_READ/WRITE`, `PRODUCTION_READ/WRITE`, `SALES_READ/WRITE`, `INVENTORY_READ/WRITE`, `FINANCE_READ/WRITE`, `COST_READ/WRITE`, `REPORT_VIEW/EXPORT`, `BACKUP_CREATE/RESTORE`, `AUDIT_VIEW/EXPORT`, `USER_MANAGE`).
* [x] `SessionContext` *thread-safe* com contexto de sistema (`system_scope`) para inicializações e tarefas internas.
* [x] Salvaguarda de invariantes essenciais: proteção do último Administrador ativo (proibição de inativação e rebaixamento de papel).
* [x] Bootstrap seguro e guiado do primeiro Administrador (`InitialSetupDialog`), liberado exclusivamente quando o banco não possui operadores (`count_all == 0`), bloqueando inicialização indevida em caso de inconsistência administrativa.
* [x] Criptografia de senhas com algoritmo `scrypt` em formato auto-descritivo (`scrypt$v=1$n=16384$...`), comparação *timing-safe*, benchmark automático e política de senhas fortes (mínimo de 10 caracteres, suporte recomendado a frases-senha com espaços).
* [x] Proteção contra ataques de força bruta com *cooldown* e bloqueio temporário de conta após 5 tentativas consecutivas falhas.
* [x] Fluxo compulsório de troca de senha no primeiro login (`must_change_password`) com diálogo modal bloqueante (`ForceChangePasswordDialog`).
* [x] Unicidade de nomes de usuário *case-insensitive* garantida no banco de dados com `COLLATE NOCASE` através da migration Alembic `005_users_and_access_control`.
* [x] Trilha de auditoria transacional atômica (executada na mesma transação SQLite da operação de negócio) e *append-only*, capturando `user`, `user_id`, timestamps e metadados estruturados com exclusão garantida de senhas e dados sensíveis.
* [x] Tela de visualização e busca avançada na auditoria (**`AuditLogView`**) com filtros por período, ação, operador e entidade, além de diálogo modal para visualização detalhada de JSON (**`AuditDetailsDialog`**).
* [x] Exportação de auditoria em CSV e XLSX com proteção rigorosa contra *Formula Injection* (CWE-1236) através de desarme automático de caracteres maliciosos (`=`, `+`, `-`, `@`, `\t`, `\r`).
* [x] Tela de gestão de operadores (**`UsersView`**) com listagem, cadastro (`UserFormDialog`), edição e redefinição administrativa de senha (`ResetPasswordDialog`).
* [x] Card de identificação do operador logado na barra lateral com opção de encerramento seguro de sessão (*Logout*).
* [x] Invalidação obrigatória de sessão ativa (`SessionContext.clear()`) pós-restauração da base de dados e recusa amigável de backups do schema `004`.
* [x] 168 testes automatizados aprovados (100% de sucesso) e código 100% em conformidade com o Ruff.

---

### [x] VERSÃO 0.8 — Core Hardening & Sync Protocol Foundation (Concluído)
* [x] **Headless Core & Protocolos**: desacoplamento dos serviços de aplicação da interface gráfica PySide6; abstração `PdfRendererProtocol` e exportação headless.
* [x] **Contratos de Sincronização**: especificação formal de `SyncEvent`, `SyncBatch`, `SyncOperation`, `SyncEntityProjection` e esquemas canônicos de payload.
* [x] **Serialização Canônica JSON**: `CooperaJsonSerializer` determinístico com normalização RFC 8259, ordenação de chaves, formatação de `Decimal` e preservação estrita de microssegundos em UTC.
* [x] **Hardening Temporal UTC**: tipo SQLAlchemy `UTCDateTime` com validação de fusos horários e rejeição a naive datetimes; auditoria e timestamps em UTC.
* [x] **Identidade de Dispositivo & Sequences**: persistência segura de UUID v4 para `device_id`; tabela `sync_sequence_counters` com alocação atômica e monotônica de sequence por dispositivo de origem (`source_device_id`).
* [x] **Outbox Transacional**: registro atômico de eventos na tabela `sync_events` acoplado à mesma transação das operações de negócio, com política de projeção *deny-by-default*.
* [x] **Concorrência Otimista**: campos `base_version` e `new_version` integrados na fundação do protocolo para detecção futura de conflitos.
* [x] **Isolamento de Sessão & Multi-threading**: `SessionContext` refatorado para `ContextVar`, com propagação explícita do usuário para workers QThread via `SessionContext.scope_user()`.
* [x] **Logging & Configuração Centralizada**: `LoggerSanitizer` com máscara profilática de credenciais (CWE-532); módulo `AppSettings` unificado em `config.py`.
* [x] **Evolução de Banco & Migrations**: migração Alembic `006_sync_tracking` com criação de `sync_events` e `sync_sequence_counters`; validação comprovada do caminho evolutivo `004` -> `005` -> `006` com testes permanentes de regressão para usuários legados e prevenção a colisões case-insensitive de login.
* [x] 210 testes automatizados aprovados (100% de sucesso) e 100% em conformidade com o Ruff.

---

### [x] VERSÃO 0.9 — Protocolo de Sincronização Local (Concluído — núcleo + transporte `.coopera-data`)
* [x] Fundação causal v0.9: migração `007_sync_v09_foundation`, JCS RFC 8785, `EventFingerprintV1`, CAS causal em `sync_entity_heads`, `sync_origin_state`, `sync_peer_stream_checkpoints`, `sync_inbox_events` e `sync_conflicts`.
* [x] Contratos imutáveis `SyncEventV1`, `SyncBatchV1`, `SyncAckV1` e exportação incremental por peer (`SyncBatchExportService`) com atualização atômica de `last_sent_sequence`.
* [x] Ingestão, custódia idempotente, tratamento de lacunas fora de ordem, detecção fail-closed de equívoco causal (`EQUIVOCATION_DETECTED`) e confirmação de entrega por ACK/Checkpoints (`SyncInboxService`).
* [x] Motor de reconciliação causal (`SyncReconciliationService`): fast-forward automático, abertura de fila de conflitos par-a-par (`sync_conflicts`) sem sobrescrita silenciosa e resolução determinística (`KEEP_LOCAL`, `KEEP_REMOTE`, `MANUAL_MERGE`) via `RESOLUTION_UPDATE` + auditoria.
* [x] Transporte autenticado por arquivos de intercâmbio `.coopera-data` (`SyncPackageTransport`): proteção ZIP contra Zip Slip/duplicatas/limites e autenticação HMAC-SHA256 vinculada às chaves direcionais (`tx_key`/`rx_key`) do `SecureChannelKeyStoreProtocol` e status do peer.
* [x] **Requisito Obrigatório — Device ID Recovery**: `DeviceRecoveryService` com bloqueio fail-closed contra geração silenciosa de novo UUID em nós já pareados/ativados e fluxos auditados de restauração ou revogação + repareamento.
* [x] Controle de acesso RBAC dedicado (`SYNC_EXECUTE`, `SYNC_RESOLVE_CONFLICT`, `SYNC_MANAGE_DEVICE`).
* [ ] Transporte adicional opcional em rede local Wi-Fi/HTTP (planejado para integração com o app Android de Diário de Campo).

---

### [x] VERSÃO 0.9.1 a 0.9.4 — Recuperação, Alternativa B, Trilhas A+B+C e auditorias
* [x] Recebimento rastreável em custódia, recuperação coordenada entre estações e UX rural (pré-releases `v0.9.1-rec.*`).
* [x] Alternativa B: títulos financeiros, contribuição livre, modalidades comerciais, custódia, reservas e entregas (`v0.9.3-altb.*`).
* [x] Trilhas A+B+C: documentos, conciliação bancária, contratos e oferta, pontos de coleta, fixação de preço e qualidade (`v0.9.4-ondas.114`).
* [x] Correções da auditoria independente de 09/12/2026 e da auditoria de segurança de 11/12/2026, esquema `020_cooperative_state_and_pairing_method` (tags `v0.9.4-seg.*`).
* [x] Novas rodadas de auditoria independente sobre a versão corrigida, tratadas na 0.10.0.

---

### [x] VERSÃO 0.10.0 — Correção de números, custódia e sincronização entre estações
Versão de testes, com o mesmo esquema da 0.9.4 (`024_sale_ledger_sync_metadata`). O detalhe está nas [notas de versão](../CHANGELOG.md).
* [x] **Conferir Números**: o programa refaz as contas a partir dos registros gravados e aponta o que não fecha.
* [x] Correção e anulação com motivo em produção, financeiro e custos; venda com entrega em partes, aceite e devolução.
* [x] Limites de custódia, estoque, origem do produto, preço e datas, conferidos por operações aleatórias contra um livro independente.
* [x] Sincronização entre três ou mais estações: repasse pela Sede, adesão de estação nova com a Sede em uso e preço fixado só na Sede.
* [x] Cópia de segurança protegida por frase-senha e aviso quando a cópia não guarda os dados atuais.
* [x] Auditorias independentes, exame duplo-cego e análise de QA de dezembro de 2026, com os achados tratados.

---

### [x] VERSÃO 0.10.1 — Correções da auditoria completa de 26/12/2026 (Atual)
Versão de testes, com o mesmo esquema da 0.10.0. O detalhe está nas [notas de versão](../CHANGELOG.md).
* [x] Recuperação a partir de um arquivo de dados danificado, com aviso ao abrir.
* [x] Mensagens que dizem a causa: disco cheio, arquivo preso ou sem permissão.
* [x] Planilhas que saem mesmo com caractere invisível no texto.
* [ ] Teste em campo com pessoas de uma cooperativa, em computadores separados.

---

### [ ] VERSÃO 1.0 — Versão de Produção
* Homologação operacional em campo com cooperativas e associações rurais.
* Manual do usuário ilustrado e guia de capacitação para equipes locais. O manual em texto já existe ([manual do usuário](manual_do_usuario.md)); faltam as ilustrações e o guia de capacitação.
* Empacotamento final do instalador para Windows.
