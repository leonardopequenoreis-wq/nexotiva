# Evidência das operações reais no diário B0.1-R

Atualização da prova de criação pelo controlador: a sessão `session_20261122T003545Z_172dea30` falhou na etapa 07 antes da criação do filho alvo. O [diagnóstico consolidado](diagnostico_criacao_controlador_b01r.md) preserva resultados negativos e limites. Os resultados positivos históricos abaixo não demonstram aceite dessa etapa; as pendências C1–C7 continuam aplicáveis.

A sessão descartável `session_20261120T022100Z_6702eb6b` confirmou quatro operações reais sob a conta padrão do controlador e oito recusas sob o lançador e o filho AppContainer. A conferência experimental no Host e a limpeza terminaram com código zero. A entrada operacional permanece bloqueada.

O ensaio ocorreu em 19 de novembro de 2026, no fuso America/Fortaleza. O pacote foi criado em 20 de novembro de 2026 às 02h21 UTC. O código avaliado corresponde ao commit `230881347370b3ad6aaf1a91c359725a892c087a` da branch `feat/b01r-confined-bootstrap`, PR #3.

## Identificação e custódia

| Identificador | Valor |
| --- | --- |
| Host session ID | `33ebce69-5e64-4aa2-93be-3fd1508ca284` |
| GUID da sessão | `bf1673f0-190f-4293-aa64-80d38a929187` |
| Modo conferido | `experimental_isolated` |
| SHA-256 da evidência das operações | `64afa693a5e4bcea4cd9ee8bec7d37e78809815684d74776df8cf682c781713a` |
| Entrada operacional | `TRUSTED_INDEPENDENT_CONTROLLER_CONTRACT_DEFINED = False` |

Os arquivos foram copiados integralmente da sessão aceita. O manifesto de validação registra os hashes das cópias e dos seis módulos conferidos byte a byte com o checkout avaliado. O inventário SHA-256 permite verificar a integridade da consolidação. A verificação no Host vinculou os relatórios experimentais ao identificador esperado da sessão. Os hashes suplementares do relatório de operações foram calculados durante esta consolidação.

Fontes da rodada em [manifesto de validação](evidencias/b01r_operacoes_diario_20261120T022100Z_6702eb6b/validation_manifest.json), [inventário SHA-256](evidencias/b01r_operacoes_diario_20261120T022100Z_6702eb6b/SHA256SUMS.txt) e [conferência das operações no Host](evidencias/b01r_operacoes_diario_20261120T022100Z_6702eb6b/HOST_OPERATIONS_VERIFICATION.txt).

## Resultado físico

| Identidade e processo | Escrita | Exclusão de arquivo | Substituição de arquivo | Renomeação de diretório |
| --- | --- | --- | --- | --- |
| Controlador, PID 2444, token padrão | Sucesso | Sucesso | Sucesso | Sucesso |
| Lançador, PID 6344, token padrão | WinError 5 | WinError 5 | WinError 5 | WinError 5 |
| Filho, PID 2272, AppContainer sem elevação | WinError 5 | WinError 5 | WinError 5 | WinError 5 |

Cada identidade recebeu alvos sacrificiais próprios. O controlador conferiu os efeitos das quatro operações positivas e comparou identidade e conteúdo dos alvos do lançador e do filho antes e depois. O diário SQLite da prova conservou identidade e SHA-256. O relatório registra `operations_verified = true` e `sacrificial_targets_preserved = true`.

As solicitações dos sete direitos Win32 também retornaram sucesso para o controlador e acesso negado para os dois observadores. A conta temporária do controlador foi excluída antes do retorno do backend. O roteiro confirmou `DISPOSABLE_REMOVED=True`, preservou os relatórios e exportou seus hashes. O bootstrap experimental registrou código zero e passagem pela segunda barreira antes dos imports de negócio.

Fontes em [observações das três identidades](evidencias/b01r_operacoes_diario_20261120T022100Z_6702eb6b/journal-operations-evidence.json), [bootstrap experimental](evidencias/b01r_operacoes_diario_20261120T022100Z_6702eb6b/relatorios/b01r_confined_bootstrap_report.json) e [log de limpeza](evidencias/b01r_operacoes_diario_20261120T022100Z_6702eb6b/cleanup.log).

## Estado dos critérios C1–C7

A matriz atualiza as pendências do contrato de aceitação do controlador independente, revisão 2, após esta rodada.

| Critério | Evidência disponível | Pendência para aceite integrado |
| --- | --- | --- |
| C1 — Origem da identidade | Os observadores da prova têm PIDs vinculados aos processos lançados. Há implementação de autenticação de SID, PID e instância do lançador pelo pipe, com testes locais. | Integrar o canal autenticado à autoridade independente e executar as recusas de SID, instância e cliente divergentes no fluxo completo. |
| C2 — Autorização e retomada | O bootstrap experimental valida processo suspenso, thread e associação ao Job. A autorização persiste consumo antes da publicação e da retomada, coberta por testes. | Conectar todas as verificações de identidade, token, manifesto, runtime e diário à assinatura e à retomada pelo controlador independente. Comprovar a ausência de handles de retomada concedidos aos observadores. |
| C3 — Diário e recuperação | A prova de operações registra proteção de alvos sacrificiais; sessões posteriores confirmam o consumo assinado experimental no bootstrap, inclusive no commit `e185c71`. SQLite e testes locais cobrem reserva concorrente, consumo e invalidação de reservas incompletas. | Vincular o diário protegido ao lançamento integrado e à confirmação autenticada no bootstrap. Exercitar reinício, queda, indisponibilidade, diário cheio e bloqueio na configuração provisionada. |
| C4 — Domínios e chaves | Há verificação de manifesto ES256 com chave do provisionador independente do envelope, domínio próprio e recusa de âncoras sintéticas no carregador operacional. A implementação separa a chave do provisionador das chaves do controlador. | Provisionar e integrar a autoridade operacional e seus domínios, chaves e ambiente. Reunir a prova de chave não exportável e testar pedidos arbitrários e trocas de domínio na mesma configuração. |
| C5 — Modelo de ameaça | A prova exercita o lançador padrão e o filho AppContainer sem elevação. | Exercitar outro usuário sem privilégios e revisar os limites da configuração integrada. O modelo de ameaça exclui administrador local, SYSTEM, comprometimento do Host e execução sob a identidade do controlador. |
| C6 — Tempo | O bootstrap experimental usa janela de 30 segundos. Testes locais cobrem expiração e divergência dos relógios. | Repetir positivos e negativos temporais com o controlador independente e o diário protegido conectados. |
| C7 — Manifesto e cadeia | Há parser fechado, assinatura do manifesto, leitura por handle único e medição de identidade, proprietário e DACL de arquivos e diretórios. A prova física confirma proteção dos alvos desta sessão durante as operações e a limpeza. | Fixar e proteger a configuração instalada, ligar o carregador ao ponto de entrada e comprovar a proteção de todos os recursos e ancestrais entre a medição e o uso. Incluir runtime completo e dependências na política aprovada. |
| C1–C7 — Reprodutibilidade | Uma sessão positiva da configuração corrigida está consolidada aqui. | Executar duas sessões positivas limpas e a bateria negativa com a mesma configuração integrada aprovada. As rodadas anteriores com código diferente permanecem com sua própria identificação. |

O inventário de arquivos v3 trata o diário como recurso mutável, vinculando sua identidade, proprietário e DACL. Os arquivos imutáveis continuam vinculados também pelo SHA-256. A revisão de aceite deve incorporar essa distinção ao requisito de hash do diário no texto de C7.

## Regressão local e alcance

A regressão do código avaliado terminou com 457 testes e 145 subtestes aprovados, sete avisos e duas falhas conhecidas no runner sintético local. Os casos são `test_confined_bootstrap_session_and_isolation_flags_active` e `test_confined_bootstrap_disposable_sqlite_and_coopera_roundtrip`, ambos em `tests/unit/test_b01r_confined_bootstrap_target.py`. O alvo experimental passou dentro desta sessão física. Ruff passou.

A prova das operações usa alvos sacrificiais sob a política de proteção da sessão. O diário integrado de autorização, a configuração instalada e a proteção de todo o runtime ainda exigem as verificações listadas na matriz C1–C7. A liberação operacional depende da revisão dessas evidências.

## Confirmação experimental de consumo verificada no AppContainer

A sessão `session_20261121T014653Z_cf9ec9b8`, executada com o commit `ffee1e187060170dbedbbcee8f9bd9f0b50c2588`, confirmou no AppContainer a verificação da confirmação assinada do consumo durável antes da execução do pytest. O bootstrap terminou com código zero, registrou `durable_consumption_receipt_verified`, confirmou a segunda barreira antes dos imports de negócio e terminou com limpeza da área descartável. A conferência dos relatórios no Host passou em modo `experimental_isolated`.

O Host session ID é `fda60b0b-25df-4f08-b030-dafca7aab713` e o GUID da sessão é `1b914adc-e737-4129-899d-c79434e4dcf9`. O SHA-256 do relatório do bootstrap é `2b94e6a785be8168ee39a9f024aea76635384bb921e6898c3cfe6a02b08a59a4`. A [verificação do Host](evidencias/b01r_consumo_20261121T014653Z_cf9ec9b8/HOST_CONSUMPTION_VERIFICATION.txt), o [manifesto](evidencias/b01r_consumo_20261121T014653Z_cf9ec9b8/validation_manifest.json) e o [inventário de hashes](evidencias/b01r_consumo_20261121T014653Z_cf9ec9b8/SHA256SUMS.txt) preservam a evidência desta rodada.

O recibo experimental vincula o lançamento, o digest dos bytes do contexto, o PID e o horário de criação do filho. Testes locais recusam ausência de confirmação, contexto ou instância divergentes, assinatura alterada e domínio de assinatura de contexto. A chave usada na rodada pertence à autoridade sintética de ensaio. A confirmação assinada é entregue como arquivo ao filho. A integração com a autoridade independente provisionada e a confirmação pelo canal autenticado continuam pendentes em C1–C4. O ponto de entrada operacional continua bloqueado.

Esta sessão atualiza C3 com uma confirmação física positiva no bootstrap experimental. As demais pendências C1–C7 da matriz permanecem aplicáveis, incluindo testes negativos com a autoridade independente, proteção durante o uso, duas execuções positivas e a bateria negativa na mesma configuração integrada.

## Repetição física após correção do ambiente temporário

A sessão `session_20261121T021031Z_237b0015`, vinculada ao commit `e185c71efa69fe66f9e954d91c4606454fc49e82`, repetiu o alvo experimental no Windows Sandbox e AppContainer. O relatório registrou `accepted = true`, código zero, confirmação de consumo durável e segunda barreira anterior aos imports. A conferência no Host passou em `experimental_isolated`, e a limpeza registrou `DISPOSABLE_REMOVED=True`.

O Host session ID é `6d6f66fb-0418-48a7-b645-f12e049cdadd`, o GUID é `6aee7da7-f8ea-4113-a556-ce7bf646d3aa` e o SHA-256 do relatório é `bc0cc6f388e2c9288df625117e7a29dbda914aabc538f68bb66d01dbec23894a`. A [conferência no Host](evidencias/b01r_consumo_20261121T021031Z_237b0015/HOST_CONSUMPTION_VERIFICATION.txt), o [manifesto](evidencias/b01r_consumo_20261121T021031Z_237b0015/validation_manifest.json) e o [inventário SHA-256](evidencias/b01r_consumo_20261121T021031Z_237b0015/SHA256SUMS.txt) identificam esta rodada. Seis módulos do pacote foram comparados byte a byte com o checkout avaliado.

No mesmo commit, a regressão sintética local com permissões para criação de hard link terminou com 464 testes e 152 subtestes aprovados, um teste de symlink ignorado e sete avisos; Ruff passou. Esta execução não substitui a bateria negativa nem as duas sessões positivas exigidas na mesma configuração integrada. A autoridade continua sintética, o recibo é entregue em arquivo e a entrada operacional permanece bloqueada; as pendências C1–C7 permanecem aplicáveis.
