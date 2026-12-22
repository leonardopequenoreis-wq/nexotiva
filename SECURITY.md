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
- **Confidencialidade dos arquivos que saem do computador:** a proteção depende do tipo de arquivo.
  - **Pacotes de sincronização (`.coopera-data`) e de adesão (`.coopera-join`):** o conteúdo vai cifrado com AES-256-GCM (seção 5). Ficam legíveis só os dados técnicos do manifesto, como identificadores das estações, datas e, no pacote de adesão, os nomes das estações.
  - **Cópias de segurança (`.coopera-backup`):** a proteção é opcional e **vem desligada**. Desligada, quem tiver o arquivo consegue ler o banco completo, com CPF, contatos, produção e caixa; a autenticação por HMAC mostra se a cópia foi alterada e se veio deste computador, mas não esconde o conteúdo. Ligada, a cópia inteira sai cifrada (seção 5) e só o cabeçalho técnico fica legível. Trocar a frase-senha não tira o acesso às cópias antigas de quem conhece a frase antiga. Perder a folha de recuperação e o computador original torna a cópia irrecuperável.
  - **Relatórios e planilhas (PDF, XLSX e CSV):** também não são cifrados. Compartilhe só com quem precisa dos dados.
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

---

## 5. Mecanismos de Reforço (Hardening)

> *English summary: hardening mechanisms that make defects less likely to become vulnerabilities, with the file that implements each one.*

O Nexotiva é escrito em Python, que gerencia a memória sozinho. Isso já elimina estouro de buffer e uso de memória liberada no código do projeto. Além disso, o código aplica os mecanismos abaixo:

| Mecanismo | O que evita | Onde está |
|---|---|---|
| `PRAGMA secure_delete=ON` no SQLite | Dados apagados continuarem legíveis no arquivo do banco | `src/coopera/infrastructure/database/connection.py` |
| `PRAGMA trusted_schema=OFF` ao validar cópias de segurança | Gatilhos e visões de uma cópia adulterada executarem funções ao serem lidos | `src/coopera/infrastructure/backup/validator.py` |
| Limites estruturais de ZIP (quantidade de entradas, tamanho do diretório e leitura em fluxo) | *Zip bomb* e arquivos malformados em cópias e pacotes | `src/coopera/infrastructure/zip_layout.py` |
| Autenticação HMAC de cópias de segurança e pacotes de sincronização | Aceitar arquivo alterado ou de origem desconhecida | `src/coopera/application/backup_service.py`, `src/coopera/application/sync/` |
| Conteúdo dos pacotes de sincronização cifrado com AES-256-GCM, com chave separada da chave de autenticação | Leitura dos dados por quem intercepta o arquivo | `src/coopera/application/sync/payload_crypto.py` |
| Cópia de segurança cifrada, quando o Administrador liga a proteção: AES-256-GCM em blocos (construção STREAM), chave por arquivo protegida por `scrypt` da frase-senha sorteada pelo programa | Leitura dos dados por quem encontra o pendrive; troca, corte ou repetição de partes do arquivo | `src/coopera/infrastructure/backup/encrypted_file.py`, `src/coopera/application/backup_encryption_service.py` |
| Chaves guardadas com DPAPI do Windows | Chaves legíveis em texto puro no disco | `src/coopera/application/sync/keystore.py` |
| Comparações em tempo constante (`hmac.compare_digest`) | Descoberta de valores secretos pelo tempo de resposta | autenticação, restauração e pacotes |
| `scrypt` com parâmetros limitados, senha mínima de 10 caracteres e bloqueio após 5 tentativas | Quebra de senha por força bruta e consumo abusivo de memória | `src/coopera/infrastructure/security/password_hasher.py`, `src/coopera/application/auth_service.py` |
| Criação exclusiva de arquivos (`O_CREAT | O_EXCL`) e escrita atômica (`os.replace`) | Corrida entre processos e arquivos pela metade após queda de energia | `src/coopera/utils/atomic_io.py` |
| Validação léxica de caminhos e contenção em diretório | Gravar fora da pasta prevista (*path traversal*) ou sobre o banco ativo | `src/coopera/utils/path_validation.py` |
| Neutralização de fórmulas em CSV e XLSX | *Formula injection* ao abrir exportações em planilhas | `src/coopera/application/export_service.py` |
| Escape de HTML nos relatórios em PDF | *HTML injection* com dados digitados | `src/coopera/application/report_service.py` |
| Toda gravação SQL, inclusive fora dos serviços, exige a trava entre processos e falha em vez de gravar durante restauração ou manutenção exclusiva (classificação por expressões regulares de tempo linear) | Gravação concorrente com uma restauração ou troca do banco ativo | `src/coopera/infrastructure/database/connection.py` |
| Log técnico higienizado: CPF, CNPJ, senhas e chaves são mascarados em toda linha, inclusive na pilha das exceções, que é gravada para permitir o diagnóstico sem acesso à máquina (decisão de 21/12/2026) | Dados pessoais e segredos no arquivo de log | `src/coopera/utils/logging.py` |
| Sem comunicação de rede | Toda a superfície de ataque remota | arquitetura *offline-first* |

A CI verifica esses pontos a cada pull request:

- **Análise estática:** Ruff com regras de segurança, Bandit, Semgrep e CodeQL proíbem `eval`, `exec`, `pickle`, `shell=True` e SQL montado com texto externo.
- **Fuzzing:** o Atheris exercita a validação de documentos, valores e caminhos, a leitura de extratos bancários OFX e CSV e o cabeçalho da cópia de segurança cifrada.
- **Dependências:** ficam fixadas com hash no `requirements.lock`.

---

## 6. Revisão de Segurança

> *English summary: the last security review took place in December 2026 (several rounds, 12–21 Dec 2026). It covered the security requirements and the security boundary described below. Confirmed findings were fixed or are tracked privately until fixed.*

**Quando e como.** A revisão mais recente foi feita entre 12 e 21 de dezembro de 2026, em várias rodadas sobre o código-fonte, os testes e os workflows de CI:

- **Quem participou:** o mantenedor, com o apoio de ferramentas de revisão assistida por IA e de análise estática e dinâmica. O mantenedor avaliou pessoalmente os requisitos e a fronteira de segurança descritos abaixo.
- **Como cada rodada terminou:** com um relatório de achados classificados por severidade, conferidos no código e com reprodução em dados sintéticos.
- **Depois da rodada:** cada achado confirmado virou um incremento de correção, com teste de regressão.
- **Rodada de 21 de dezembro:** as correções estão nos pull requests [#16](https://github.com/leonardopequenoreis-wq/nexotiva/pull/16), [#17](https://github.com/leonardopequenoreis-wq/nexotiva/pull/17) e [#18](https://github.com/leonardopequenoreis-wq/nexotiva/pull/18). O #18 traz também as decisões de projeto tomadas pelo mantenedor, como recusar o cancelamento de venda já recebida, compensar o estorno duplicado entre estações e o que o log técnico pode gravar.

**Requisitos de segurança considerados:**

- Confidencialidade dos dados cadastrais e financeiros dos cooperados, inclusive dos registros marcados como particulares, que só aparecem para perfis com permissão.
- Integridade dos valores financeiros e do estoque, e a trilha de auditoria (`audit_logs`) de toda alteração.
- Controle de acesso por perfil (RBAC), negando por padrão.
- Autenticidade e integridade de cópias de segurança e pacotes de sincronização, e restauração sem perder o acesso administrativo.
- Recuperação segura após queda de energia ou falha no meio de uma operação.

**Fronteira de segurança considerada:**

- **Confiável:** a conta do Windows que opera o Nexotiva, a pasta de dados privada e o executável identificado com o commit.
- **Não confiável:** tudo o que atravessa essa fronteira, como arquivos de cópia de segurança e pacotes de sincronização recebidos de outra estação, planilhas e CSV importados (por exemplo, extrato bancário) e todo texto digitado na interface.
- **Fora do escopo** (responsabilidade da cooperativa, ver a seção 3): o comprometimento do próprio Windows, o acesso físico à máquina e a guarda das mídias de cópia.

**Resultado.** A revisão encontrou falhas de média e baixa severidade em controle de acesso a registros particulares, restauração, sincronização entre estações e CI, e uma de alta severidade em pagamentos registrados entre estações, corrigida no incremento seguinte. Os achados confirmados foram corrigidos com teste de regressão ou seguem acompanhados em privado até a correção. Os detalhes dos que ainda estão em aberto ficam fora deste documento, como pede a seção 4.
