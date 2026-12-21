# Relatório Consolidado C1–C7 — Candidato Congelado B0.1-R (`d25d23e`)

## 1. Identificação do candidato e custódia da evidência

| Item | Valor observado |
| --- | --- |
| Branch / PR | `feat/b01r-operational-enablement` (PR #4 — sobre `main` `db45536`) |
| Commit de código congelado | `d25d23e0b7b646a4a9ca3933955072fe5bcd3282` (nenhuma alteração em `src/` ou `tests/` durante esta bateria) |
| Data/hora UTC da execução | `2026-11-27T04:02:35Z` |
| Conta dedicada do controlador | `<HOST>\CooperaB01RControl` (`<CONTROLLER_SID>`, `controller_elevated = false`, fora de Administradores) |
| Conta padrão dedicada do lançador | `<HOST>\CooperaB01RLauncher` (`<LAUNCHER_SID>`, distinta do controlador, fora de Administradores) |
| Raiz de confiança do host | `HKLM\SOFTWARE\COOPERA.B01R.Provisioner.v1` (`PublicKeyX962` + `ProvisionerSid`, visão de 64 bits) |
| Evidência consolidada | `<QA_ROOT>\b13-qa\c1_c7_frozen_c8b78865\c1_c7_result.json` |
| SHA-256 de `c1_c7_result.json` | `6e1a07ed72d549f34febac3c3e55123d40dc64ddc2b6ae0c4b2b8aa35801b6a4` |
| Suíte automatizada no commit congelado | `567 passed, 1 skipped, 217 subtests passed` (`ruff check src tests`: `All checks passed!`) |
| Trava operacional | `TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False` (`operational_entrypoint_locked = true`) |

### Hashes do pacote congelado (`<QA_ROOT>\b13-qa\c1_c7_frozen_c8b78865\pkg`)

| Artefato | SHA-256 |
| --- | --- |
| `anchor.data` | `e9cbf5690c8c22bba5cff5af7da20af8290adb2e2d20a61bdf5510f31324285f` |
| `runtime_inventory.json` (`py/`, 595 arquivos: `python.exe`, DLLs, `DLLs/*`, `Lib/*`) | `64222eb6e3c3b419e32e1d8d739f3d92d4ea4b5777e1eaf3b799a4977ea0c04b` |
| `repo_tests_inventory.json` (`repo/tests/`, 62 arquivos: controlador, auxiliares e bootstrap) | `bcd684e75171cb7f5bb479b2bb99cd684e4f894ba13ccb764a821ef9eb3634a6` |
| `deps_inventory.json` (`deps/`, 615 arquivos) | `9b49315116287f4ac6ea1ca1c4dc330f85df6562c97eb44b666d58dec67bb90b` |
| Inventário medido do controlador | `1a262f9abc9f9a349b08fe1ff91d25b68706a2627f57eb58c8bcb097c2964277` |
| `controller_manifest.json` | `5869b9476768d04de2006af4028ad4b38bcc7a8d88226b340d0adee2c64cd4d1` |
| Inventário medido do filho | `dc37db7b09679974df4917ca224041271696f4b18eb1e8f33c063e4f6dfea2a4` |
| `child_manifest.json` | `4ac42da8ecda0bad227a6b6690dafc945287c7cb4f2d51ada00fb63d2ae8a759` |

> **Histórico preservado**: rodada anterior (`276c8b4`) em `<QA_ROOT>\b13-qa\c1_c7_frozen_795fdfbd\c1_c7_result.json` (SHA-256 `f8396920610221ec3df23521a8e57ebef577cecf19546fcf0d8388b548f8ac8e`). O commit `d25d23e` fechou o último achado residual da auditoria independente: `_verify_live_tree` agora verifica proprietário e DACL *allowlist* de **cada um dos 1.272 arquivos internos** das três árvores (`py/`, `repo/tests/`, `deps/`) pelo **mesmo handle Win32** usado na leitura de conteúdo (`_read_single_handle_file`), além dos 114 subdiretórios internos e da cadeia de ancestrais até `C:\`, com prova negativa real em AppContainer (`N5c`) recusando ACE de escrita aplicada diretamente a um arquivo interno (`deps/_pytest/__init__.py`) com `INSECURE_PACKAGE_ACL`.

---

## 2. Duas sessões positivas limpas no mesmo pacote e diário (`P1` e `P2`) com contas distintas

Ambas as execuções correram sobre o mesmo pacote somente-leitura (`pkg/`) e o mesmo diário `pkg\ctrl\launch_journal.sqlite`, com o lançador sob **`<HOST>\CooperaB01RLauncher`** (`-1007`) autenticando-se no pipe do controlador sob **`<HOST>\CooperaB01RControl`** (`-1006`), iniciando cada filho em um AppContainer descartável distinto sem capacidades.

| Parâmetro observado | Sessão Positiva 1 (`P1`) | Sessão Positiva 2 (`P2`) |
| --- | --- | --- |
| `session_guid` | `16026372-97f9-4435-b11b-613e2d339df0` | `b74ff2a4-ad1c-42bc-b15b-bb88c769294a` |
| `launch_id` | `5361c393-933e-468b-9231-108b80f147f5` | `f819adf2-cb5d-4b94-941c-eb22272afa52` |
| `controller_pid` / `child_pid` | `31344` / `18204` | `9008` / `7072` |
| `controller_sid` | `<CONTROLLER_SID>` | `<CONTROLLER_SID>` |
| `authenticated_launcher_sid` | `<LAUNCHER_SID>` | `<LAUNCHER_SID>` |
| `launcher_distinct_from_controller` | `true` | `true` |
| `controller_verified_before_any_tests_import` | `true` | `true` |
| `controller_acl_allowlist_verified` (subdirs / arquivos) | `true` (`114` subdirs / `1272` arquivos) | `true` (`114` subdirs / `1272` arquivos) |
| `controller_ancestors_to_volume_root_verified` | `true` (até `C:\`, `D:P` em ancestrais) | `true` (até `C:\`, `D:P` em ancestrais) |
| `controller_package_verified` (`py/` / `repo/tests/` / `deps/`) | `true` (`595` / `62` / `615`) | `true` (`595` / `62` / `615`) |
| `provisioner_key_open_status` (sob controlador) | `0x80090016` | `0x80090016` |
| `controller_key_open_status` | `0x00000000` | `0x00000000` |
| `pipe_launcher_authenticated` | `true` | `true` |
| `manifest_verified_before_any_package_import` | `true` (1º evento em `ordered_events`) | `true` (1º evento em `ordered_events`) |
| `loaded_initial_modules_from_verified_bytes` | `true` | `true` |
| `helpers_reused_without_disk_reload` | `true` (`stage:helpers_reused_from_verified_bytes`) | `true` (`stage:helpers_reused_from_verified_bytes`) |
| `acl_allowlist_verified` no filho (subdirs / arquivos) | `true` (`114` subdirs / `1272` arquivos) | `true` (`114` subdirs / `1272` arquivos) |
| `runtime_and_entry_identity_verified` | `true` | `true` |
| Inventários no filho (`py/` / `repo/tests/` / `deps/`) | `true` (`595` / `62` / `615`) | `true` (`595` / `62` / `615`) |
| `journal_access_denied_winerror` | `5` | `5` |
| `issuer_kind` / `os_inspector_kind` | `INDEPENDENT_CONTROLLER` / `NATIVE_WIN32` | `INDEPENDENT_CONTROLLER` / `NATIVE_WIN32` |
| `measured_limits` (16 controles) | Completo (`launch_parent_verified_via_inherited_handle` + `durable_consumption_receipt_verified`) | Completo (`launch_parent_verified_via_inherited_handle` + `durable_consumption_receipt_verified`) |
| `second_barrier_before_coopera_imports` | `true` | `true` |
| `child_exit_code` / `controller_exit_code` | `0` / `0` | `0` / `0` |
| `job_active_processes_at_end` / `appcontainer_profile_removed` | `0` / `true` | `0` / `true` |
| `verification_ok` | `true` (`verification_errors = []`) | `true` (`verification_errors = []`) |

Ao término de `P1` e `P2`, a consulta direta ao `pkg\ctrl\launch_journal.sqlite` registrou exatamente duas linhas distintas, ambas com estado `consumed` (`5361c393-933e-468b-9231-108b80f147f5` e `f819adf2-cb5d-4b94-941c-eb22272afa52`).

---

## 3. Bateria negativa integrada (`N1`..`N10b`, 16 casos) por critério C1–C7

| Caso | Critério | Cenário executado no host (`d25d23e`) | Resultado observado |
| --- | --- | --- | --- |
| `N1` | C1 | Mensagem inválida `b"bad-request"` enviada no pipe real para `serve_provisioned_authorization` | Recusada (`PipeRequestError`), zero eventos publicados/retomados, `launch_id` preservado (`passed = true`) |
| `N2` | C1 | Cliente imposto (`PID != retained._handle`) conectando ao pipe com `b"authorize-v1"` | Recusado (`LauncherChannelError`), zero eventos publicados/retomados, `launch_id` preservado (`passed = true`) |
| `N2b` | C1 | Pipe aguardando `<HOST>\CooperaB01RLauncher` (`-1007`) recebe `b"authorize-v1"` de conta distinta (`<HOST>\CooperaB01RControl`, `-1006`) | Recusado (`LauncherChannelError`), zero eventos publicados/retomados, `launch_id` preservado (`passed = true`) |
| `N3` | C2 / C3 | Reapresentação do `launch_id` consumido em `P1` no mesmo `pkg\ctrl\launch_journal.sqlite` | `reserve(...)` retornou `false` (`passed = true`) |
| `N4` | C4 | Sob `CooperaB01RControl`: abertura da chave do provisionador + troca de domínio (`PROVISIONED_CONSUMPTION_DOMAIN` em contexto v2) | Chave do provisionador negada (`0x80090016`) e troca de domínio recusada com `INVALID_ATTESTATION` (`passed = true`) |
| `N5` | C5 | Tentativa de abertura com escrita (`GENERIC_WRITE`) pelo controlador em `pkg\repo\tests\bootstrap_pytest.py` | Negada pelo kernel com `WinError=5` (`passed = true`) |
| `N5b` | C5 | Conta padrão do lançador (`<HOST>\CooperaB01RLauncher`, `-1007`) tenta: (a) escrever em `pkg\repo\tests\bootstrap_pytest.py`, (b) criar arquivo em subdiretório interno `pkg\deps\_pytest`, (c) criar arquivo no ancestral `<QA_ROOT>\b13-qa`, e (d) ler `pkg\ctrl\launch_journal.sqlite` | Todas as 4 tentativas negadas pelo kernel com `WinError=5` (`passed = true`) |
| `N5c` | C5 / C7 | Concessão de ACE de escrita (`M`) para `<HOST>\CooperaB01RLauncher` diretamente em um arquivo interno (`pkg\deps\_pytest\__init__.py`), mantendo o diretório pai protegido e o conteúdo intacto | Rejeitado no AppContainer antes de carregar código (`INSECURE_PACKAGE_ACL`, `exit_code = 1`, sem `child_report`, Job vazio, perfil removido) |
| `N6` | C6 | Contexto v2 expirado (`expires_at_utc` 60s no passado) assinado por `COOPERA-B01R-Controller-v1` dentro de AppContainer real | Rejeitado (`exit_code = 2`), manifesto validado pré-carga, `0` imports `coopera.*`, Job vazio (`0`) e perfil removido (`passed = true`) |
| `N7` | C7 | Adulteração de 1 byte em `repo\tests\bootstrap_pytest.py` dentro de cópia assinada do pacote | Rejeitado no AppContainer antes de carregar código (`MANIFEST_INVENTORY_MISMATCH`, `exit_code = 1`, sem `child_report`, Job vazio, perfil removido) |
| `N7b` | C7 | Adulteração de arquivo da biblioteca padrão do runtime (`py\Lib\site.py`) dentro de cópia assinada do pacote | Rejeitado no AppContainer antes de carregar código (`MANIFEST_INVENTORY_MISMATCH`, `exit_code = 1`, sem `child_report`, Job vazio, perfil removido) |
| `N7c` | C7 | Adulteração de módulo do controlador (`repo\tests\installed_controller_e2e_harness.py`) dentro de cópia assinada do pacote | Rejeitado no AppContainer antes de carregar código (`MANIFEST_INVENTORY_MISMATCH`, `exit_code = 1`, sem `child_report`, Job vazio, perfil removido) |
| `N8` | C7 | Inclusão de arquivo extra `_rogue_extra_c7.py` em `deps/` dentro de AppContainer real | Rejeitado no AppContainer antes de carregar código (`MANIFEST_INVENTORY_MISMATCH`, `exit_code = 1`, sem `child_report`) |
| `N9` | C7 | Adulteração da assinatura ES256 de `child_manifest.json` dentro de AppContainer real | Rejeitado no AppContainer via `bcrypt.dll` (`INVALID_MANIFEST_SIGNATURE`, `exit_code = 1`, sem `child_report`) |
| `N10` | C2 | Pedido `inherit_parent_metadata_handle=True` com `_use_launcher_rpc() = True` | Recusado fail-closed (`UNSUPPORTED_UNDER_RPC_LAUNCHER`, `passed = true`) |
| `N10b` | Trava / Entrada | Verificação da trava global e passagem de `--parent-metadata-handle` no CLI real `bootstrap_pytest.main()` | `TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False` e recusa `INVALID_CLI` (`returncode = 2`, `passed = true`) |

---

## 4. Condição de liberação

1. **Proteção integral verificada no host**: `<QA_ROOT>` e `<QA_ROOT>\b13-qa` operam sob proprietário `Administrators` (`BA`), herança bloqueada (`D:PAI`) e escrita exclusiva para `SYSTEM`, `Administrators` e `ProvisionerSid` ancorado em `HKLM`. Controlador e filho verificam por handle Win32 único proprietário e DACL *allowlist* de todos os **1.272 arquivos internos** e **114 subdiretórios internos** das três árvores, além da cadeia de ancestrais até `C:\`.
2. **Trava mantida até decisão explícita**: `TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED` permanece **`False`** em `tests/bootstrap_context.py:50` até a auditoria independente final do PR #4 e autorização explícita do usuário para habilitação.
