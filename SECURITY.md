# Política de Segurança e SSDLC — Nexotiva

O **Nexotiva** é desenvolvido seguindo princípios e práticas de **Secure Software Development Life Cycle (SSDLC)** voltados para software desktop *offline-first* com dados econômico-financeiros e cadastrais sensíveis de cooperativas rurais.

> **Transparência de escopo:** este documento descreve os controles técnicos efetivamente implementados e verificados no código-fonte. Ele **não** constitui certificação formal por entidade externa nem substitui boas práticas de segurança operacional da estação Windows onde o software é instalado.

---

## 1. Referências e Padrões Adotados

As decisões de arquitetura, implementação e revisão do Nexotiva são orientadas pelas seguintes referências técnicas:

| Referência | Aplicação concreta no Nexotiva |
| :--- | :--- |
| **NIST SP 800-218 (SSDF — Secure Software Development Framework)** | Separação de camadas e revisão de arquitetura (**PO/PW**), proteção de integridade de backups e pacotes (**PS**), análise estática automatizada (`ruff`), suíte de testes adversariais e **Revisão Final de Segurança (FSR)** independente antes do empacotamento (**RV**). |
| **OWASP ASVS & OWASP Cheat Sheet Series** | Derivação de senhas com `scrypt` (`N=32768`, `r=8`, `p=1`, 32 MiB — mínimo OWASP para hardware modesto), validação defensiva de parâmetros contra DoS, equalização de latência no login, controle de acesso *deny-by-default*, sanitização contra *HTML Injection* e *CSV/Excel Formula Injection*. |
| **MITRE CWE (Common Weakness Enumeration)** | Controles dedicados e testados contra **CWE-22** (*Path Traversal* / *Zip Slip*), **CWE-79 / CWE-80** (*HTML Injection* em relatórios PDF), **CWE-89** (*SQL Injection* via ORM/parâmetros vinculados), **CWE-208** (*Timing Side-Channel* na autenticação), **CWE-284 / CWE-862** (bypass de autorização RBAC), **CWE-400 / CWE-409** (*Zip Bomb* e DoS em `scrypt`) e **CWE-1236** (*Formula Injection* em planilhas). |
| **RFC 8785 (JCS) & RFC 2104 (HMAC-SHA256)** | Serialização JSON canônica determinística e autenticação criptográfica (HMAC-SHA256 com separação de domínio e verificação em tempo constante via `hmac.compare_digest`) nos pacotes `.coopera-data` e nos manifestos `.coopera-backup` (restauração de cópias externas/legadas sem chave local exige autorização explícita via `allow_unverified_origin=True`). |
| **Microsoft Windows DPAPI (`crypt32.dll`)** | Proteção em repouso de chaves criptográficas locais (`WindowsDpapiChannelKeyStore`) vinculadas à conta do usuário Windows via `CryptProtectData` / `CryptUnprotectData` com `CRYPTPROTECT_UI_FORBIDDEN`, escrita atômica e validação contra *Path Traversal*, ADS e nomes reservados de dispositivo Windows. |
| **LGPD (Lei nº 13.709/2018)** | Minimização e pseudonimização por exportação (`PseudonymizationService` com salt aleatório por extração), *soft delete* para preservação de integridade histórica e trilha de auditoria (`audit_logs`) para mutações de estado. |
| **SQLite Integrity & Disk Hygiene** | Execução com `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=10000`, `PRAGMA secure_delete=ON`, `PRAGMA temp_store=MEMORY` e portão de compatibilidade de esquema (*read-only schema gate*) via Alembic. |

---

## 2. Fases do SSDLC Aplicadas no Projeto

1. **Requisitos e Modelagem de Ameaças**:
   - Definição explícita de ativos críticos (banco SQLite local, credenciais, chaves DPAPI, backups `.coopera-backup`, pacotes `.coopera-data`, relatórios e `audit_logs`) e invariantes arquiteturais documentados em [AGENTS.md](AGENTS.md) e [docs/architecture.md](docs/architecture.md).
2. **Design Seguro (Defense in Depth)**:
   - Separação estrita entre `Presentation (PySide6)` → `Application (Services & DTOs)` → `Domain` → `Repositories` → `SQLite`.
   - Matriz RBAC *deny-by-default* com 22 permissões atômicas distribuídas em 5 perfis (`Administrador`, `Gestor`, `Financeiro`, `Técnico`, `Consulta`).
   - Precisão monetária com `Decimal` (`Numeric(12, 2)`, `ROUND_HALF_UP`) em todo o domínio, persistência e relatórios (com conversão restrita à borda de serialização numérica OOXML em `.xlsx`).
3. **Codificação Segura**:
   - Proibição de `eval`, `exec`, `pickle`, `shell=True` e SQL concatenado com entrada externa no núcleo da aplicação (as consultas SQL diretas usam parâmetros vinculados ou lista fixa de tabelas internas).
   - Escrita atômica (`tempfile` + `os.replace`) na publicação de backups, pacotes de sincronização, chaves DPAPI, relatórios PDF e exportações CSV/XLSX.
   - Proteção contra sobrescrita do diretório de dados internos (`config.data_dir`) e do banco SQLite ativo (`config.database_path` e sidecars WAL/SHM) em relatórios e exportações de auditoria.
4. **Verificação, Testes Adversariais e Isolamento**:
   - Suíte automatizada de testes unitários, de integração e de segurança adversarial cobrindo HTML Injection, Formula Injection, Zip Bomb por streaming real, DPAPI KeyStore, limites `scrypt`, RBAC e resolução congelada (`sys._MEIPASS`).
   - Ambiente de testes isolado em diretórios descartáveis (*fail-closed*), impedindo acesso acidental a bancos reais de produção.
5. **Revisão Final de Segurança (FSR) Independente**:
   - Antes do empacotamento Windows (`Nexotiva.exe`), o código-fonte passa por revisões estáticas independentes focadas em segurança, arquitetura, licenciamento e privacidade.

---

## 3. Limitações Conhecidas e Responsabilidade Compartilhada

- **Segurança da estação local:** o Nexotiva é um aplicativo desktop local. A proteção física da máquina, conta Windows individual com senha forte, criptografia de disco (ex.: BitLocker) e guarda segura de mídias removíveis de backup permanecem sob responsabilidade da cooperativa.
- **Confidencialidade de arquivos exportados:** os formatos .coopera-data e .coopera-backup podem conter dados cadastrais e financeiros legíveis por quem tiver acesso ao arquivo. A autenticação por HMAC verifica integridade e origem conforme o formato. Guarde e transfira esses arquivos por canais e mídias com proteção de acesso adequada.
- **Assinatura de código Windows:** builds locais gerados via `scripts/build_exe.py` não possuem assinatura digital Authenticode por padrão.
- **Exportação pseudonimizada (LGPD):** a extração analítica substitui identificadores civis diretos por pseudônimos exclusivos daquela exportação; ainda assim, combinações raras de datas/volumes podem permitir reidentificação por terceiros com conhecimento prévio, devendo o compartilhamento observar governança adequada.

---

## 4. Como Reportar uma Vulnerabilidade

Se você identificar uma vulnerabilidade de segurança no Nexotiva:

1. **Não** abra uma *issue* pública descrevendo passos de exploração antes da correção.
2. Envie um relato privado pelo GitHub, em [Report a vulnerability](https://github.com/leonardopequenoreis-wq/nexotiva/security/advisories/new) (aba **Security** deste repositório), com:
   - Versão/commit afetado;
   - Descrição técnica do problema e impacto estimado;
   - Passos mínimos para reprodução (se aplicável).
3. A primeira resposta ao relato é dada em até **14 dias**, confirmando o recebimento e indicando os próximos passos. Relatos em português ou em inglês são aceitos.
4. As correções confirmadas serão tratadas com prioridade e documentadas de forma transparente no histórico do repositório e nas [notas de versão](CHANGELOG.md) após a publicação do patch.
