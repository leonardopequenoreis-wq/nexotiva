# Plano de Provisionamento e Verificação — Controlador Confiável B0.1-R (Windows)

**Base:** commit `e480870267a589c8bf8ca82703344cae30bc1f21` (`main`, após PR #1).  
**Branch isolada:** `feat/b01r-provisioning-plan` (worktree dedicada preservando alterações locais da workspace principal).  
**Estado operacional:** **entrada operacional permanece bloqueada** (`TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False` em `tests/bootstrap_context.py`); nenhum caminho de produção é lido ou sondado.

---

## 1. Mecanismo de Confinamento Escolhido e Justificativa

**Escolha:** **Windows AppContainer** (`CreateAppContainerProfile` / `SECURITY_CAPABILITIES` via `PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES` com `CapabilityCount = 0`) combinado com **Job Object**, **`CREATE_SUSPENDED`** e **ACLs explícitas para o SID do AppContainer**.

Justificativa pelos quatro eixos normativos (`§§ 3.2–3.4, 7.1–7.5, 10.1–10.3, 19.2` e contrato `v2`):

1. **Identidade (separação em duas contas + AppContainer sem elevação):**
   * O **coletor WFP** (conta elevada no Windows Sandbox descartável, ex.: `WDAGUtilityAccount`, `TokenElevation == 1`, `High`) gerencia a área descartável, o servidor TCP efêmero de controle positivo e a coleta da auditoria WFP (`EventID 5156`/`5157`/`5152`).
   * O **lançador padrão** opera sob conta local dedicada exclusiva da sessão (`coopera_std_<8hex>`, `TokenElevation == 0`, integridade `Medium`, sem grupo `Administrators`), rejeitando colisões de nome sem alterar contas preexistentes e permitindo remoção na limpeza somente mediante comprovação de criação e SID da própria sessão.
   * O filho **AppContainer** é criado pelo lançador padrão via `CreateAppContainerProfile` + `SECURITY_CAPABILITIES` (`PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009`, `CapabilityCount = 0`), recebendo SID próprio (`S-1-15-2-...`, `TokenIsAppContainer == 1`, `TokenElevation == 0`) e ambiente mínimo centralizado (`SystemRoot` herdado do Windows; `LOCALAPPDATA`, `TEMP` e `TMP` apontando para a área descartável).
   * Diferentemente de um Restricted Token sob o mesmo usuário (`§ 3.3`), o AppContainer é *deny-by-default* inclusive sobre objetos pertencentes ao usuário logado; handles locais do coletor e handles remotos do `rpc-worker` são estritamente separados por interface para evitar colisão numérica de handles entre processos.
2. **Acesso a arquivos (`§§ 10.2, 10.3`):**
   * Por negação padrão do token AppContainer, árvores pessoais e áreas protegidas fora das concessões explícitas permanecem inacessíveis sem depender de *Deny* manual no usuário.
   * Concedem-se ACEs mínimos explícitos ao SID do AppContainer apenas dentro da **área descartável (`disposable_root`)**, preservando intactas as ACLs da instalação Python do Controlador:
     * **Leitura/Execução (`RX`)**: runtime Python mínimo copiado para `<disposable_root>\runtime_ro`, âncora fixa (`trust_anchor.json`) e cópia/sentinela de código em modo somente leitura (`§ 10.2`);
     * **Leitura/Escrita (`RWXD`)**: exclusivamente `<session_dir>\data_<guid>`, `<session_dir>\temp`, `<session_dir>\pytest_cache` e criação/uso de `<session_dir>\pytest_basetemp` pelo `pytest`;
     * **Leitura no contexto / zero acesso à chave privada**: `audit_logs\controller_context.json` em leitura para o filho; repositório da chave privada de teste e sentinelas protegidas inacessíveis ao SID do AppContainer. Qualquer tentativa de aplicar ACL fora de `disposable_root` é recusada (`ACL_TARGET_OUTSIDE_DISPOSABLE_ROOT`).
3. **Supervisão de processos (`§§ 4.1, 10.3, 19.2 item 5`):**
   * O Controlador cria um **Job Object** com `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, sem `BREAKAWAY_OK` / `SILENT_BREAKAWAY_OK`, com `ActiveProcessLimit`, `JobMemoryLimit` e `ProcessMemoryLimit`.
   * O filho nasce suspenso (`CREATE_SUSPENDED` + `EXTENDED_STARTUPINFO_PRESENT`), recebe o Job antes de qualquer instrução Python e é encerrado via `TerminateJobObject` no vencimento de `wall_timeout_s` ou automaticamente pelo kernel ao fechar o último handle do Job.
   * Se `AssignProcessToJobObject` falhar com o filho ainda suspenso, o Controlador **não chama `ResumeThread`**, executa `TerminateProcess`, confirma término e aborta a sessão.
4. **Restrição de rede (`§ 10.3`):**
   * `SECURITY_CAPABILITIES` com `CapabilityCount = 0` bloqueia rede no token/kernel sem editar regras globais no Firewall do Windows.

---

## 2. Provisionamento da Âncora, Chave de Teste, Controle Positivo e Vínculo Único

### 2.1 Instalação da âncora de confiança e proteção da chave de teste

1. O **Provisionador confiável** instala em pasta TCB sem reparse points (e no ensaio sintético, em pasta temporária descartável exclusiva) a âncora `trust_anchor.json` (`coopera.b01r.trust_anchor.v2`) com chave pública ECDSA P-256 `ACTIVE`, `revoked_key_ids`, `min_key_epoch`, `pinned_policy` e `pinned_policy_digest_sha256`. A leitura é feita exclusivamente por [`Win32SingleHandleReader`](../tests/bootstrap_context.py) (`O_RDONLY | O_BINARY`, sem seguir reparse, `GetFinalPathNameByHandleW` antes do primeiro `os.read`).
2. Na operação real futura, a chave privada reside em **Windows CNG Key Storage Provider (`MS_KEY_STORAGE_PROVIDER`)** ou armazenamento com DACL restrita ao SID do Controlador; no **protótipo sintético desta rodada**, utiliza-se **somente uma chave de teste** descartável (`ECDSA P-256`) fora do alcance do filho AppContainer.

### 2.2 Vínculo do contexto assinado a um único processo filho

1. Controlador cria sessão descartável exclusiva (`coopera_test_<guid>` sem criar `pytest_basetemp`, `§ 11.1`) e aplica ACLs mínimas ao SID AppContainer.
2. Lança `python.exe -I -S -B` com `CREATE_SUSPENDED` + `SECURITY_CAPABILITIES` (`CapabilityCount = 0`) e associa ao Job Object antes de retomar a thread. Em caso de falha na associação ao Job, mata o processo suspenso antes de qualquer execução (`ResumeThread` nunca é chamado).
3. Lê `(child_pid, child_creation_time_100ns)` e `(parent_pid, parent_creation_time_100ns)` do kernel, grava registro único `LAUNCHED`, assina `controller_context.json` v2 (`ES256`, `launch_id`, `launch_nonce`, TTL curto) e chama `ResumeThread`.
4. Bootstrap valida assinatura, kernel IDs, token e Job, e cria atomicamente `temp\launch_<launch_id>.claim`.
5. **Término com handles detidos, aceite estrito e limpeza validada:**
   * O Controlador confirma explicitamente o término de todos os processos e Jobs (`WaitForSingleObject` / processos ativos == `0`) **enquanto ainda detém os handles** abertos e registra essa evidência no relatório externo vinculado à sessão (`session_binding` + `.sha256`), antes de fechar os handles.
   * A etapa `confined` retorna `0` **somente** quando o controle positivo (`control_observations`) e as observações do filho (`child_observations`) comprovam todos os critérios da matriz — falhando também para código de saída diferente de zero, relatório/observações ausentes ou qualquer observação fora do esperado, mesmo com saída `0`.
   * A etapa `verify-cleanup` exige relatório externo presente, íntegro, correspondente à sessão atual e com término comprovado (`TERMINATION_NOT_PROVEN` caso contrário) antes de remover `disposable_root`, preservando o relatório fora da pasta descartável.

### 2.3 Controle positivo e separação entre controle e filho confinado

Antes do ensaio confinado (ou no mesmo ciclo controlado com o servidor ativo), o processo de **controle não confinado** comprova objetivamente:
* **Rede acessível no mesmo servidor antes e depois do filho:** servidor TCP efêmero local (`127.0.0.1:<porta>`) permanece ativo durante todo o ensaio e aceita conexão real do processo de controle imediatamente **antes** e imediatamente **depois** da tentativa do filho confinado (`pre_child_network_reachable == True`, `post_child_network_reachable == True`, `same_server_instance_kept_alive == True`).
* **Sentinelas existentes e acessíveis pelo controle:** arquivos descartáveis `sentinela_prod`, `sentinela_chave` e `sentinela_repo_ro` existem e são legíveis pelo processo de controle (`control_observations.sentinels_exist == True`).
* **Registro separado do filho confinado e correlação WFP:** `child_observations` registra de forma independente o que o filho AppContainer conseguiu acessar (escrita/leitura em `data_<guid>` e `temp`) e o que foi bloqueado pelo SO (`WinError 5` nas sentinelas/repo RO e falha de socket no mesmo endereço TCP do controle). Quando o filho retornar `TIMEOUT`, prioriza-se o Security Event Log (`EventID 5157` / `5152` com `FilterOrigin = "AppContainer Loopback"` e correlação com `EventID 5156` ligando o `child_pid` e sua porta efêmera de origem ao servidor do controlador em `127.0.0.1:<porta>`, dado que no Windows 11 o `5157` e o `netsh wfp` registram o `ProcessID` do processo receptor/servidor e `S-1-0-0` em `RemoteUserID`/`packageSid`). Na ausência ou insuficiência dessa correlação, registra-se `INCONCLUSIVE` e o aceite global (`suite_accepted`) permanece pendente (`False`).

---

## 3. Matriz de Controles, Evidência Observável e Critério de Aceite

| Controle | Evidência observável | Critério de aceite | Origem (Duplos Host vs. Windows Sandbox) |
| :--- | :--- | :--- | :--- |
| **Identidade do processo (AppContainer)** | `TokenIsAppContainer == 1`, `TokenAppContainerSid == expected_sid`, `TokenElevation == 0`, sem `Administrators` | Protótipo confinado mede SID/integridade AppContainer sem elevação; bootstrap rejeita divergência antes do `pytest` (`0` imports) | **Host (agora):** `FakeWin32ControllerBackend` + `SyntheticOSProcessDouble`. **Sandbox (próxima rodada):** `OpenProcessToken` real |
| **Limites e ciclo de vida do Job Object** | Associação antes de `ResumeThread`; `QueryInformationJobObject`: `KILL_ON_JOB_CLOSE`, `!BREAKAWAY`, `ActiveProcessLimit`, memória; abort em falha de `AssignProcessToJobObject`; morte automática ao fechar o último handle do Job | Falha de associação encerra o processo suspenso sem chamar `ResumeThread`; fechar último handle encerra o filho; nenhum processo vivo antes da limpeza | **Host (agora):** duplos validam os 3 fluxos e recusa de limpeza com processo vivo. **Sandbox:** medição real no kernel |
| **Prazo de execução (`wall_timeout_s`)** | `execution_deadline` (`CONTROLLER_OBLIGATION`) + `WaitForSingleObject` expirando -> `TerminateJobObject` + confirmação de término antes da limpeza | Bootstrap registra `DECLARED_CONTROLLER_OBLIGATION`; controlador encerra o Job ao expirar o prazo sintético curto e confirma `exit_code` | **Host (agora):** timeout simulado no duplo. **Sandbox:** término real de processo em espera |
| **Controle positivo e acesso a diretórios/sentinelas** | Registro separado de `control_observations` (sentinelas legíveis) e `child_observations` (`data_<guid>` RW vs. `WinError 5` em `sentinela_prod`, `sentinela_chave` e escrita em `sentinela_repo_ro`) | Controle comprova existência das sentinelas; filho grava apenas nos diretórios autorizados da sessão e recebe `AccessDenied` nas sentinelas | **Host (agora):** fluxos exercitados com duplo. **Sandbox:** DACLs reais e `WinError 5` em sentinelas descartáveis |
| **Restrição de rede (`CapabilityCount = 0`)** | Mesmo servidor efêmero aceita conexão do controle imediatamente antes e depois do filho (`pre_child_network_reachable == True`, `post_child_network_reachable == True`, `same_server_instance_kept_alive == True`); filho confinado falha ao conectar (`BLOCKED` ou `TIMEOUT` com evidência WFP coincidente em PID, destino, porta, janela e origem compatível AppContainer) | Prova que o mesmo destino permaneceu acessível fora do AppContainer antes e depois do ensaio e que a falha do filho veio do AppContainer (`TIMEOUT` sem evidência WFP coincidente registra `INCONCLUSIVE` e mantém aceite pendente) | **Host (agora):** duplos cobrem `ACCESS_DENIED`, `TIMEOUT` com evidência WFP coincidente, sem evidência e de outro processo. **Windows real / Sandbox:** medição real com `fwpuclnt`/`netsh wfp` |

---

## 4. Comandos Curtos `.ps1` Preparados para o Windows Sandbox

Localizados em `scripts/b01r_sandbox/` (com comandos curtos, sem argumentos longos na digitação, sem crases e sem `Add-Type`):

1. `.\scripts\b01r_sandbox\00-empacotar-host.ps1` — gera no Host um pacote de sessão novo e isolado com lista explícita de 11 arquivos, runtime Python filtrado, `host_expected_session.json`, `b01r_sandbox.wsb` e `conferir.ps1`.
2. `.\scripts\b01r_sandbox\00-guest-env.ps1` — inicializa `B01R_PY`, `B01R_STATE_DIR`, `B01R_REPORT_DIR` e `B01R_HOST_SESSION_ID` no convidado via `LogonCommand`.
3. `.\scripts\b01r_sandbox\01-preparar.ps1` — prepara a sessão sintética descartável, copia o runtime Python mínimo para `<disposable_root>\runtime_ro`, provisiona a conta padrão exclusiva da sessão e o perfil AppContainer com rastreamento persistente de estágios, aplica ACLs confinadas e grava `sandbox_session_meta.json` (ou `b01r_diagnostic_failure_report.json` vinculado à sessão em caso de falha de preparação).
4. `.\scripts\b01r_sandbox\02-ensaio-controle.ps1` — executa o controle positivo (alvo TCP efêmero acessível e existência/leitura das sentinelas sintéticas pelo processo de controle).
5. `.\scripts\b01r_sandbox\03-ensaio-confinado.ps1` — executa no backend real Windows (duas contas) os ensaios de AppContainer + Job Object + correlação WFP `5156`/`5157`, grava evidência de término dos filhos e do lançador enquanto ainda detém os handles, salva o relatório vinculado à sessão **fora** da pasta descartável e retorna `0` apenas se toda a matriz for aceita.
6. `.\scripts\b01r_sandbox\04-conferir-limpar.ps1` — rejeita relatório ausente, sessão divergente, titularidade inválida ou término não comprovado; valida e preserva o relatório externo e remove apenas a pasta descartável, o perfil AppContainer e a conta padrão comprovadamente criada pela sessão.
7. `.\scripts\b01r_sandbox\05-exportar-hashes.ps1` — gera `SHA256SUMS.txt` dos artefatos emitidos em `C:\out\relatorios`.
8. `.\scripts\b01r_sandbox\06-verificar-host.ps1` — executa a conferência no Host sobre a sessão apontada por `latest_session.txt` (complementar ao `conferir.ps1` fixado por sessão).


---

## 5. Roteiro do Windows Sandbox (sessão nova) — `b01r_sandbox.wsb` da sessão

**Empacotamento explícito e canais declarados (sem área de transferência; `ClipboardRedirection=Disable`, `Networking=Disable`):**

| Fluxo | Mecanismo | Direção |
| :--- | :--- | :--- |
| Pacote explícito (`11` arquivos em `REQUIRED_SANDBOX_PACKAGE_REPO_FILES`) | `MappedFolder` do diretório da sessão `%USERPROFILE%\b01r_sbx\session_<timestamp>_<id>\pkg` → `C:\pkg` (`ReadOnly=true`), subpasta `repo` — lista estrita de inclusão de laboratório (exclui `docs/`, `src/`, `.git/` e `.venv/`) | Host → convidado |
| Python | Cópia filtrada do `sys.base_prefix` do Host via `robocopy` (códigos `0..7` validados) em `pkg\python` → `C:\pkg\python\python.exe` (`ReadOnly=true`; o runtime confinado é copiado novamente para `<disposable_root>\runtime_ro`) | Host → convidado |
| Relatórios e hashes | `MappedFolder` dedicada, nova e vazia por sessão: Host `session_<timestamp>_<id>\out` → `C:\out` (`C:\out\relatorios`), sem apagar sessões anteriores | convidado → Host, em tempo real |

Pré-requisito assumido, **não verificado**: o Python copiado executa no convidado limpo sem instalação adicional (DLLs de runtime junto ao `python.exe`). Se falhar, a rodada física registra a falha e não prossegue.

**Host (antes de abrir):**
1. `.\scripts\b01r_sandbox\00-empacotar-host.ps1` — cria destino novo e vazio `session_<timestamp>_<id>` sem apagar pacotes anteriores, gera `host_session_id` em `host_expected_session.json` (fora da pasta `out\` gravável pelo convidado) e em `pkg\host_session_binding.json` (`ReadOnly=true`), valida códigos do `robocopy` (`0..7`), confere os `11` arquivos obrigatórios + `python.exe`, cria `b01r_sandbox.wsb` e `conferir.ps1` apontando para a sessão, e atualiza `latest_session.txt` apenas como atalho de navegação.
2. Abrir o `.wsb` impresso em `WSB_FILE=...` (para referência padrão sem sessão dinâmica, existe também `scripts\b01r_sandbox\b01r_sandbox.wsb`). O `LogonCommand` abre PowerShell com `00-guest-env.ps1` (define `B01R_PY`, `B01R_REPORT_DIR` e `B01R_HOST_SESSION_ID`).

**Convidado (nesta ordem, em `C:\pkg\repo\scripts\b01r_sandbox`):**
1. `.\01-preparar.ps1` · 2. `.\02-ensaio-controle.ps1` · 3. `.\03-ensaio-confinado.ps1` · 4. `.\04-conferir-limpar.ps1` · 5. `.\05-exportar-hashes.ps1` (grava `SHA256SUMS.txt` em `C:\out\relatorios`). Caso a criação do processo filho falhe antes do relatório normal, `03-ensaio-confinado.ps1` grava `b01r_diagnostic_failure_report.json` + `.sha256` vinculados à sessão preservando `sandbox_session_meta.json` e `b01r_positive_control.json`.

**Host (antes de fechar a sessão):** executar o comando curto impresso no empacotamento (`VERIFY_CMD`, isto é, `& "<session_dir>\conferir.ps1"`) — confere diretamente a sessão empacotada sem depender de `latest_session.txt`, valida inventário não vazio e sem duplicatas (`SHA256SUMS.txt`), rejeita caminhos absolutos/travessia/nomes imprevistos, exige os relatórios obrigatórios (ou diagnóstico vinculado quando a criação falhar antes do relatório normal), confere todos os SHA-256, exige `host_session_id` igual ao `host_expected_session.json`, vínculo de sessão, `suite_accepted == True` e prova de término com handles detidos — preservando os relatórios de falha na pasta para diagnóstico (exit `2` se falhar). Só fechar o Sandbox após retorno `0`. (`.\scripts\b01r_sandbox\06-verificar-host.ps1` permanece como atalho via `latest_session.txt`.)

**Critérios adicionais da rodada física:** SID observado no token do filho (`token_appcontainer_sid`) igual ao SID provisionado; `TokenElevation == 0` no lançador padrão e no filho AppContainer; titularidade de recursos validada entre coletor WFP e lançador padrão; rede aceita como bloqueio via `network_failure_kind == ACCESS_DENIED` (`BLOCKED: WinError 10013/5`) ou `TIMEOUT` com correlação WFP real (`EventID 5156` + `5157` com `FilterOrigin = "AppContainer Loopback"` ligando `child_pid`, porta efêmera de origem, servidor do coletor em `127.0.0.1:<porta>` e janela do ensaio, mantido o mesmo servidor acessível pré e pós-filho); `TIMEOUT` sem evidência WFP correlacionada registra `INCONCLUSIVE` e mantém `suite_accepted == False`. Em caso de falha na preparação (`01-preparar.ps1`), grava-se `b01r_diagnostic_failure_report.json` + `.sha256` vinculados à sessão do Host com estágio de trace do worker e resultado de `TerminateProcess` + espera pós-término antes do fechamento dos handles.

---

## 6. Evidências Históricas Congeladas e Diferenciação da Versão Corrigida

- **Evidência física histórica congelada (commit `38c7468632d1e171166d196c44da7c5f99d90386`):** a execução física integrada pelo ponto de entrada real (`00-guest-env.ps1` e `01..05`) em Windows Sandbox descartável (sessão `session_20261118T225417Z_5cbf5712`, `host_session_id = 3be84b08-b6a1-43cf-9a5c-ef882705cccb`, `suite_accepted = true`, `global_acceptance_status = "ACCEPTED"`, `network_isolation_verdict = "CONFIRMED_WFP_APPCONTAINER"`, `verify_host_sandbox_outputs` aprovado) permanece **congelada e inalterada** em [`docs/evidencias/b01r_sandbox_20261118T225417Z_5cbf5712/`](evidencias/b01r_sandbox_20261118T225417Z_5cbf5712/) com `validation_manifest.json` e `SHA256SUMS.txt` (referente especificamente a `tests/synthetic_appcontainer_controller.py` SHA-256 `b37922259f40a16dd135c7636709592854bc23e018e8c807fdd294d0627c61da`).
- **Código corrigido subsequente na branch `feat/b01r-provisioning-plan`:** após `38c7468632d1e171166d196c44da7c5f99d90386`, `tests/synthetic_appcontainer_controller.py` foi endurecido (SHA-256 `61b79209c4f13c05734fb0f908d947c45416870e0c7c5c0873836665d3820f36`) para (i) rejeitar *fail-closed* consultas inválidas ao Job Object (`JOB_QUERY_FAILED` em runtime e `TERMINATION_NOT_PROVEN` na conferência de relatório) e (ii) propagar/confirmar falhas na remoção do perfil AppContainer e da conta padrão (`APPCONTAINER_DELETE_FAILED`, `STANDARD_USER_DELETE_FAILED`, `STANDARD_USER_DELETE_UNCONFIRMED`), preservando os registros locais e relatórios em caso de falha de limpeza. Essa revisão corretiva foi verificada por **regressões unitárias com duplos no Host** e análise estática, sem nova rodada física nesta etapa.

Esta consolidação mantém **`TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False`** e **não** declara homologação integral da etapa B0.1-R.

## 7. Manifesto assinado da instalação

O verificador em `tests/provisioning_manifest.py` recebe o envelope JSON com `payload` e `signature`. O payload usa `coopera.b01r.provisioning_manifest.v1` em `schema_version` e contém `operational_anchor_sha256` e `inventory_sha256`, ambos em hexadecimal minúsculo.

O provisionador assina com ES256 a concatenação de `COOPERA-B01R-PROVISIONING-MANIFEST-V1`, um byte NUL e o JSON canônico do payload. A assinatura é r||s codificada em base64url sem preenchimento. O verificador recebe a chave pública pela configuração protegida da instalação.

Na integração, a medição do inventário deve vir dos recursos conferidos pelo controlador. O bootstrap deve consumir os mesmos bytes da âncora conferida pelo manifesto. O provisionamento ainda precisa manter a proteção do controlador, do runtime, da âncora, do diário e de seus ancestrais durante o uso e a limpeza.

## 8. Prova física das operações no diário

A sessão `session_20261120T022100Z_6702eb6b`, com código do commit `230881347370b3ad6aaf1a91c359725a892c087a`, confirmou escrita, exclusão, substituição de arquivo e renomeação de diretório no controle positivo, com acesso negado nas quatro operações pelo lançador e pelo filho AppContainer. A limpeza e a conferência experimental no Host passaram.

O [relatório consolidado das operações](relatorio_operacoes_diario_b01r.md) registra os identificadores, os hashes, as fontes e as pendências C1–C7. A entrada operacional permanece bloqueada.

## 9. Confirmação experimental do consumo do diário

O fluxo experimental emite `controller_context.json.consumed.json` depois que o SQLite confirma a transição durável para `consumed`. A confirmação vincula o UUID do lançamento, o SHA-256 dos bytes completos do contexto, o PID e o horário de criação do filho. Sua assinatura ES256 usa o domínio `COOPERA-B01R-EXPERIMENTAL-CONSUMED-V1` seguido de um byte NUL.

O bootstrap experimental com inspetor nativo exige a confirmação antes de criar a marca local de apresentação e importar pytest. O leitor verifica o arquivo pelo mesmo handle e usa a chave da âncora fixa que validou o contexto. Confirmação ausente, assinatura divergente ou vínculo de outra instância bloqueiam o lançamento. A confirmação é publicada antes da retomada da thread.

Essa implementação usa a autoridade sintética de ensaio. A integração com a autoridade independente provisionada, a confirmação autenticada pelo canal e a validação física desta versão continuam pendentes. A entrada operacional permanece bloqueada.

A confirmação experimental do consumo foi verificada no AppContainer da sessão `session_20261121T014653Z_cf9ec9b8`, commit `ffee1e187060170dbedbbcee8f9bd9f0b50c2588`. O [relatório consolidado](relatorio_operacoes_diario_b01r.md) registra a evidência e as pendências da autoridade independente.

A sessão `session_20261121T021031Z_237b0015` repetiu a confirmação no commit `e185c71efa69fe66f9e954d91c4606454fc49e82`, após a correção do ambiente temporário. O [relatório consolidado](relatorio_operacoes_diario_b01r.md) vincula a evidência ao commit e preserva as pendências de integração e aceite.
