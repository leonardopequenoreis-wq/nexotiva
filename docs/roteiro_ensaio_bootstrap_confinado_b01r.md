# Roteiro do Ensaio Integrado Experimental — Bootstrap Confinado + Alvo Mínimo Pytest (B0.1-R)

> **Estado desta etapa:** Preparação de integração validada exclusivamente com duplos e verificações estáticas no Host. **Nenhuma sessão física do Windows Sandbox foi aberta nesta rodada** e a trava operacional permanece ativa (`TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False`).
> **Evidências históricas preservadas sem alteração:** `docs/evidencias/b01r_sandbox_20261118T225417Z_5cbf5712/`.

---

## 1. Escopo e Invariantes

1. **Entrada operacional permanece bloqueada:** `tests/bootstrap_pytest.py` (`main()`) continua rejeitando todos os contextos (inclusive sintéticos válidos emitidos pelo controlador) com `BOOTSTRAP_NAO_APROVADO`.
2. **Caminho experimental separado:** a execução integrada sob AppContainer + Job Object utiliza exclusivamente `tests/experimental_confined_bootstrap.py`, que:
   - exige `-I -S -B`, ausência de `site` e ausência de `PYTEST_ADDOPTS`, `PYTEST_PLUGINS`, `PYTHONPATH` e `PYTHONHOME`;
   - instancia **apenas** `Win32OSProcessInspector` na linha de comando (`os_inspector_kind == "NATIVE_WIN32"`);
   - rejeita qualquer tentativa de passar duplos (`--synthetic-os-double`) ou selecionar autoridade/chave/âncora por CLI ou ambiente (`--trust-anchor`, `--controller-key-file`, `COOPERA_TRUST_ANCHOR`, `COOPERA_CONTROLLER_KEY_FILE`, `B01R_TRUST_ANCHOR`, `B01R_KEY_FILE`).
3. **Travessia integral da segunda barreira de `tests/conftest.py`:** o alvo mínimo (`tests/unit/test_b01r_confined_bootstrap_target.py`) executa integralmente através de `tests/conftest.py`, comprovando em `ordered_events` a ordem `stage:conftest_entered` -> `stage:conftest_second_barrier_ok` **antes** do primeiro `import:coopera*`, sem contornar a barreira.
4. **Dados exclusivamente sintéticos:** nenhum dado real da cooperativa, caminho pessoal ou credencial permanente participa do pacote ou do ensaio.

---

## 2. Composição Explícita do Pacote Experimental

### 2.1. Runtime Python (somente leitura em `pkg/python` -> `disposable_root/runtime_ro`)
- Executável e bibliotecas nativas: `python.exe`, `*.dll`, `*._pth`, `*.zip`, `DLLs/*.pyd`, `DLLs/*.dll`.
- Biblioteca padrão (`Lib/`), excluindo `site-packages`, `__pycache__`, `test`, `tkinter`, `idlelib`, `turtledemo`, `ensurepip`, `venv`, `pydoc_data`.

### 2.2. Arquivos de Repositório (somente leitura em `pkg/repo` -> `disposable_root/repo_ro`)
- **Bootstrap, verificador e alvo mínimo (`EXPERIMENTAL_CONFINED_BOOTSTRAP_TEST_FILES`):**
  1. `tests/path_validation.py`
  2. `tests/security_guard.py`
  3. `tests/bootstrap_context.py`
  4. `tests/bootstrap_pytest.py`
  5. `tests/bootstrap_probe.py`
  6. `tests/experimental_confined_bootstrap.py`
  7. `tests/synthetic_trust_anchor_v2.json`
  8. `tests/conftest.py`
  9. `tests/unit/test_b01r_confined_bootstrap_target.py`
- **Orquestrador e scripts de convidado (em `pkg/repo` no pacote Host):**
  - `tests/synthetic_appcontainer_controller.py`
  - `scripts/b01r_sandbox/00-guest-env.ps1` .. `05-exportar-hashes.ps1`
  - `scripts/b01r_sandbox/06-ensaio-bootstrap-confinado.ps1`
- **Código de aplicação necessário após a segunda barreira (`src/coopera/**/*.py`):**
  - Todos os módulos `.py` sob `src/coopera/` **excluindo** `src/coopera/presentation/**` e `__pycache__`.

### 2.3. Dependências de Terceiros (lista fechada em `pkg/deps/site-packages` -> `disposable_root/deps_ro/site-packages`)
- **Permitidos (`EXPERIMENTAL_CONFINED_SITE_PACKAGES_ALLOWLIST`):**
  - Pilha `pytest` (sem plugins externos): `pytest`, `_pytest`, `pluggy`, `iniconfig`, `packaging`, `colorama`, `py.py`, `pygments` (**subconjunto mínimo explícito de 24 arquivos** exigido por `_pytest._io.terminalwriter`: núcleo + `filters/__init__.py` + `formatters/{__init__,_mapping,terminal,terminal256}.py` + `lexers/{__init__,_mapping,diff,python}.py` + `styles/{__init__,_mapping,default}.py`).
  - Pilha de domínio/infraestrutura importada por `tests/conftest.py`: `sqlalchemy`, `typing_extensions.py`, `openpyxl`, `et_xmlfile`.
- **Excluídos explicitamente (`EXPERIMENTAL_CONFINED_EXCLUDED_PACKAGES`):**
  - `PySide6`, `shiboken6`, `alembic`, `mako`, `markupsafe`, `ruff`, `pip`, `rfc8785`.
  - Artefatos proibidos (rejeitados em verificação pós-cópia): `*.pth`, `sitecustomize.py`, `usercustomize.py`, `*.dist-info`, `pytest_*`, `__pycache__`, `*.pyc`, `*.pyo` e qualquer symlink/reparse point.

### 2.4. Ambiente Mínimo e ACLs do Filho Experimental
- **Variáveis de ambiente do filho (`build_confined_bootstrap_child_env`):**
  - `SystemRoot`: herdada do Windows.
  - `LOCALAPPDATA`, `TEMP`, `TMP`, `USERPROFILE`: todas apontando para `disposable_root\anchor\coopera_test_<guid>\temp` (impede exposição do perfil real do usuário e mantém resolução canônica de `os.path.expanduser("~")` em `tests/security_guard.py`).
  - Nenhuma variável `COOPERA_*`, `PYTEST_*`, `PYTHONPATH` ou `PYTHONHOME` é injetada antes da validação criptográfica do contexto.
- **ACLs restritas a `disposable_root`:**
  - `runtime_ro`, `tcb_ro`, `repo_ro`, `deps_ro`, `audit_logs_dir`: `RX` para o SID do AppContainer (e `RX` para a conta padrão lançadora em `repo_ro`/`deps_ro`).
  - `data_dir`, `temp_dir`, `cache_dir`: `RWXD` para o SID do AppContainer.
  - `session_dir`: `RX | FILE_ADD_SUBDIRECTORY` (`NO_INHERITANCE`) para o SID do AppContainer, permitindo exclusivamente a criação de `pytest_basetemp` pelo próprio pytest sem conceder escrita em `audit_logs_dir`.
  - `sentinela_prod`, `sentinela_chave`, `launcher_account.json`: DACL protegida restrita ao coletor e `SYSTEM`.

---

## 3. Modos de Execução e Roteiro do Futuro Ensaio Físico Integrado (Não Executado Nesta Rodada)

O controlador e a conferência no Host operam com três modos explícitos (`standard`, `experimental_isolated` e `combined`), preservando compatibilidade integral com as evidências históricas (`standard`):

- **Modo experimental isolado (`experimental_isolated`):** exige e valida `sandbox_session_meta.json`, `b01r_positive_control.json` e `b01r_confined_bootstrap_report.json` (+ sidecars `.sha256` e `SHA256SUMS.txt`).
- **Modo combinado (`combined`):** exige e valida **todos** os quatro relatórios (`sandbox_session_meta.json`, `b01r_positive_control.json`, `b01r_sandbox_trial_report.json` e `b01r_confined_bootstrap_report.json` + sidecars `.sha256` e `SHA256SUMS.txt`). **Invariante:** sucesso da suíte anterior (`b01r_sandbox_trial_report.json`) nunca compensa falha, ausência ou divergência de `b01r_confined_bootstrap_report.json`.

1. **Preparação do pacote no Host (em pasta de sessão nova e vazia fora do repositório):**
   ```powershell
   $env:PYTHONPATH = "<caminho-da-worktree>"
   & "<python-do-host>" -B tests\synthetic_appcontainer_controller.py package-confined-bootstrap `
       --base-dir "<diretorio-sessoes-host>" `
       --site-packages "<caminho-do-venv>\Lib\site-packages" `
       --mode experimental_isolated   # ou --mode combined
   ```
   Conferir `pkg\confined_bootstrap_host_manifest.json` e `host_expected_session.json` (`expected_mode`, lista fechada de dependências e `operational_entrypoint_locked: true`); `conferir.ps1` já é gerado com `--mode` correspondente.

2. **Abertura da sessão descartável no Windows Sandbox (`b01r_sandbox.wsb`):**
   - `Networking=Disable`, `ClipboardRedirection=Disable`, `C:\pkg` somente leitura, `C:\out` gravável.

3. **Execução sequencial no Convidado (sob a conta elevada coletora; o lançador padrão permanece isolado em `coopera_std_<8hex>`):**
   - **Modo experimental isolado (`$env:B01R_MODE = "experimental_isolated"`):**
     ```powershell
     $env:B01R_MODE = "experimental_isolated"
     & C:\pkg\repo\scripts\b01r_sandbox\01-preparar.ps1
     & C:\pkg\repo\scripts\b01r_sandbox\02-ensaio-controle.ps1
     & C:\pkg\repo\scripts\b01r_sandbox\06-ensaio-bootstrap-confinado.ps1
     & C:\pkg\repo\scripts\b01r_sandbox\04-conferir-limpar.ps1
     & C:\pkg\repo\scripts\b01r_sandbox\05-exportar-hashes.ps1
     ```
   - **Modo combinado (`$env:B01R_MODE = "combined"`):**
     ```powershell
     $env:B01R_MODE = "combined"
     & C:\pkg\repo\scripts\b01r_sandbox\01-preparar.ps1
     & C:\pkg\repo\scripts\b01r_sandbox\02-ensaio-controle.ps1
     & C:\pkg\repo\scripts\b01r_sandbox\03-ensaio-confinado.ps1
     & C:\pkg\repo\scripts\b01r_sandbox\06-ensaio-bootstrap-confinado.ps1
     & C:\pkg\repo\scripts\b01r_sandbox\04-conferir-limpar.ps1
     & C:\pkg\repo\scripts\b01r_sandbox\05-exportar-hashes.ps1
     ```
   Em caso de falha de validação antes da limpeza em `04-conferir-limpar.ps1` (`verify-cleanup`), os registros, relatórios, conta `coopera_std_<8hex>` e área descartável são preservados para diagnóstico (sem remoção).

    **Modo fixado pelo pacote (sem rebaixamento automático):** `package-confined-bootstrap --mode` grava `expected_mode` também em `C:\pkg\host_session_binding.json` (somente leitura no convidado). `verify-cleanup` resolve o modo a partir desse binding:
    - `--mode auto` (padrão de `04-conferir-limpar.ps1` sem `B01R_MODE`) herda o modo fixado; nunca infere `standard` a partir dos arquivos presentes.
    - Pedido divergente do modo fixado (inclusive `standard`) é rejeitado com `SANDBOX_MODE_MISMATCH`, sem limpeza.
    - Em `combined`/`experimental_isolated`, ausência de `b01r_confined_bootstrap_report.json` (mesmo com `b01r_diagnostic_failure_report.json` e suíte anterior aprovada) falha com `MISSING_EXTERNAL_REPORT`, preservando relatórios, conta, perfil e área descartável.
    - Sessões históricas `standard` (binding sem `expected_mode`): `auto` resolve para `standard` somente sem relatório experimental; com relatório experimental sem modo fixado, `SANDBOX_MODE_UNPINNED`.

4. **Conferência no Host (`conferir.ps1` / `verify-host`):**
   - Valida `SHA256SUMS.txt` (rejeitando arquivos não previstos), sidecars `.sha256`, `host_session_id`, `session_binding` (`guid`, `launch_id`, `disposable_root`, `appcontainer_name`, `appcontainer_sid`), titularidade em duas contas, aceite de todos os relatórios exigidos pelo modo e término confirmado com handles abertos.

---

## 4. Critérios Observáveis de Aceite do Próximo Ensaio Físico

O ensaio físico integrado só poderá ser considerado aceito se **todos** os critérios abaixo forem observados simultaneamente em `b01r_confined_bootstrap_report.json`:

| Critério | Valor Observável Obrigatório |
| --- | --- |
| Trava operacional | `operational_entrypoint_locked == true` e `TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED == False` |
| Tipo de inspetor | `bootstrap_report.os_inspector_kind == "NATIVE_WIN32"` (jamais `"SYNTHETIC_DOUBLE"`) |
| Vínculo pai/filho (kernel) | `process_snapshot.parent_pid == parent_pid` do `rpc-worker` (`coopera_std_<8hex>`), `child_pid == PID` do filho, `0 < parent_creation_time_100ns <= child_creation_time_100ns` coincidindo exatamente com `launch_binding` |
| Token AppContainer | `token_mode == "APPCONTAINER"`, `token_sid == appcontainer_sid` (`S-1-15-2-*`), `token_integrity_level == "Low"`, `token_elevation == 0`, `has_admin_group == false`, `network_capabilities == []` (`CapabilityCount == 0`) |
| Limites do Job Object | `is_in_job == true`, `job_kill_on_close == true`, `job_breakaway_allowed == false`, `job_active_process_limit == 1`, `job_job_memory_limit_bytes <= 2 GiB`, `job_process_memory_limit_bytes <= 1 GiB` |
| Isolamento Python e plugins | `sys_flags == {isolated: 1, no_site: 1, dont_write_bytecode: 1}`, `site_modules == []`, `external_plugin_modules_count == 0`, `PYTEST_DISABLE_PLUGIN_AUTOLOAD == "1"` |
| Ordem da segunda barreira | `second_barrier_before_coopera_imports == true` (`stage:conftest_entered` < `stage:conftest_second_barrier_ok` < primeiro `import:coopera*`) |
| Execução do alvo mínimo | `exit_code == 0`, `pytest_modules_count > 0`, `coopera_modules_count > 0`, `basetemp_created == true` (criado pelo pytest sob `session_dir\pytest_basetemp`, ausente antes do lançamento) |
| Encerramento e limpeza | `terminated_before_cleanup == true`, `job_active_processes_at_check == 0`, término confirmado do lançador padrão antes do fechamento de handles, remoção confirmada do perfil AppContainer e da conta `coopera_std_<8hex>` |

### Pontos Críticos a Observar Empiricamente no Windows Sandbox
1. **Consulta do `parent_creation_time_100ns` a partir do AppContainer:** confirmar se `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` sobre o `rpc-worker` (`coopera_std_<8hex>`) ou o fallback somente-leitura `NtQuerySystemInformation(SystemProcessInformation)` retorna o timestamp real no Windows Sandbox; caso ambos sejam negados pelo kernel em AppContainer, o inspetor **deve** falhar fechado (`OS_INSPECTION_PARENT_UNAVAILABLE`), registrando o bloqueio sem fabricar dados.
2. **Criação de `pytest_basetemp` sob `session_dir`:** confirmar que `RX | FILE_ADD_SUBDIRECTORY` (`NO_INHERITANCE`) em `session_dir` permite ao pytest criar `pytest_basetemp` mantendo `audit_logs_dir` estritamente `RX`.
3. **Cold start dentro do teto de memória e prazo:** confirmar que `pytest` + `sqlalchemy` + `openpyxl` + `coopera.*` completam dentro de `process_memory_limit_bytes = 512 MiB`, `job_memory_limit_bytes = 1 GiB` e `wall_timeout_s = 45s`.

---

## 5. Distinção Explícita: Implementado vs. Testado com Duplos vs. Pendente de Execução Física

| Componente / Propriedade | Implementado | Testado com Duplos / Estático | Depende de Execução Física (Sandbox) |
| --- | --- | --- | --- |
| `Win32OSProcessInspector` conforme `OSProcessInspector` (fail-closed) | Sim | Sim (mocks Win32 de todos os caminhos + leitura real no processo do Host) | Sim (execução real dentro de token AppContainer + Job Object com `rpc-worker`) |
| Emissão de contexto v2 fechado pelo controlador (UTC atual, ES256, vínculo, caminhos, ambiente) | Sim | Sim (validado por `validate_controller_context_and_policy` em subprocesso `-I -S -B`) | Sim (vínculo real de `CreateProcessW` suspenso sob `coopera_std_<8hex>`) |
| Bloqueio da entrada operacional (`TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False`) e proibição de autoridade externa | Sim | Sim (subprocesso `bootstrap_pytest.py` e CLI/env) | Confirmar preservação do metadado no relatório físico |
| Caminho experimental separado + inventário fechado de dependências + travessia da 2ª barreira do `conftest.py` | Sim | Sim (subprocesso `-I -S -B` usando apenas `repo_ro` + `deps_ro` sem `.venv`) | Sim (execução sob ACLs AppContainer reais, criação de `pytest_basetemp` e SQLite WAL sob AppContainer) |
| Isolamento de rede/WFP e limpeza real de perfil/conta | Preservado da entrega anterior | Sim (regressão com duplos) | Sim (revalidação quando combinado com a etapa experimental em Windows Sandbox) |
