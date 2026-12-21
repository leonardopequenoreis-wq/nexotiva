# Rastreamento e contraprova do perfil do controlador

O erro 2 deixou de ocorrer na contraprova em que a conta descartável do controlador recebeu um perfil AppContainer com o mesmo nome e SID do perfil do lançador. O filho foi criado suspenso e encerrado após as verificações. Esta é uma evidência para o protótipo experimental, com limites de segurança e integração ainda abertos.

## Rastreamento P2

A sessão `session_20261124T005239Z_9ed9c022`, commit `8c5aa963ba8ec5f1d79b741da27314aab1b283c6`, repetiu o controle ordinário positivo e a criação AppContainer com erro 2. O Process Monitor foi validado com controles positivos e negativos de arquivo e registro no mesmo PID. A gravação em arquivo local do convidado foi convertida em CSV com sucesso. O processo do instrumento terminou com código 1, mas a conversão e os quatro controles passaram.

Entre marcadores de registro emitidos imediatamente antes e depois de `CreateProcessAsUserW`, o processo controlador consultou a chave `AppContainer\Mappings\<SID>` em seu próprio hive `_Classes` e recebeu `NAME NOT FOUND`. No mesmo intervalo, a abertura do objeto nomeado AppContainer retornou sucesso, e uma consulta ao índice PackageSID em HKLM retornou `NAME NOT FOUND`. O trace por si só não identifica qual consulta determinou o erro. [Eventos entre marcadores](evidencias/b01r_perfil_controlador_20261124/rastreamento/eventos_entre_marcadores.csv), [conferência no Host](evidencias/b01r_perfil_controlador_20261124/rastreamento/HOST_VERIFICATION.json).

O PML e o CSV completos permanecem em `<QA_ROOT>\b01r-p0-execution\session_20261124T005239Z_9ed9c022\out`. Eles não foram publicados no Git por poderem conter dados adicionais do convidado. Os hashes estão na conferência do Host e no inventário original.

## Contraprova P2-profile

A sessão nova `session_20261124T005955Z_f5dbcf8e` usou o commit `81ea8dbacc91afa4dd824aabd7b65baab8261fbe`. O perfil criado no controlador retornou o mesmo SID AppContainer do lançador. Depois disso, `GetAppContainerFolderPath` no controlador encontrou a pasta e `CreateProcessAsUserW` retornou sucesso. O controlador atribuiu o processo ao Job e verificou processo, thread, SID e token AppContainer sem elevação. O filho permaneceu suspenso, foi terminado e o Job ficou vazio.

As medições `AccessCheck` para os descritores de processo, thread e Job concederam os direitos testados ao controlador e os recusaram aos tokens do lançador e do AppContainer suspenso. O relatório registra remoção do perfil criado, término dos processos, reversão dos dois direitos e exclusão da conta descartável. Os hashes das 12 saídas e do pacote foram conferidos no Host. [Prova independente](evidencias/b01r_perfil_controlador_20261124/contraprova/independent-creation-probe.json), [provisionador](evidencias/b01r_perfil_controlador_20261124/contraprova/authority-provisioner.json), [conferência](evidencias/b01r_perfil_controlador_20261124/contraprova/HOST_VERIFICATION.json), [inventário](evidencias/b01r_perfil_controlador_20261124/SHA256SUMS.txt).

A repetição independente `session_20261124T010321Z_8fa56af7`, no mesmo commit `81ea8dbacc91afa4dd824aabd7b65baab8261fbe`, também criou e encerrou o filho suspenso, com Job vazio. Os relatórios registraram exclusão do perfil e da conta e reversão dos direitos; o Host conferiu os 1.332 arquivos do pacote e as 12 saídas. [Prova repetida](evidencias/b01r_perfil_controlador_20261124_repeticao/independent-creation-probe.json), [provisionador](evidencias/b01r_perfil_controlador_20261124_repeticao/authority-provisioner.json), [conferência](evidencias/b01r_perfil_controlador_20261124_repeticao/HOST_VERIFICATION.json).

A mudança controlada é consistente com a hipótese de que o perfil no controlador era necessário nesta configuração. As sessões são independentes e usam commits diferentes, incluindo a instrumentação e o código da contraprova. Isso limita a atribuição causal. Não foi provado que a consulta específica capturada no trace seja a única responsável pelo erro 2.

## Matriz de privilégios com perfil no controlador

Três sessões independentes na revisão `173e110995c2a8ad51bd1fef573c08dd7c29deae` testaram o mesmo perfil descartável. Sem privilégios adicionais e com apenas `SeIncreaseQuotaPrivilege`, o controle comum falhou com erro 1314; o caso AppContainer não foi executado. Com apenas `SeAssignPrimaryTokenPrivilege`, o controle e o AppContainer foram criados suspensos, verificados e encerrados com Job vazio. O token do controlador tinha atribuição presente e quota ausente. As três sessões registraram limpeza e restauração, e o Host conferiu os hashes. [Evidências e inventário](evidencias/b01r_perfil_privilegios_20261124/SHA256SUMS.txt).

Nesta configuração e neste ensaio suspenso, quota não foi necessária, enquanto a ausência de atribuição coincidiu com a falha do controle. Não é prova universal sobre outros tokens ou configurações, nem uma validação de execução operacional.

A repetição independente de `PA-profile` na revisão `43ee758b0e984fbe28d0e691cddc8b593e3f19bf` também terminou com código 0. O controlador tinha somente `SeAssignPrimaryTokenPrivilege` entre os três direitos medidos. `CreateProcessAsUserW` criou o AppContainer com o perfil descartável presente, e o ensaio confirmou término do filho suspenso, Job vazio, remoção do perfil, remoção do direito e exclusão da conta. O Host conferiu 1.332 arquivos do pacote e 12 saídas. [Verificação da repetição](evidencias/b01r_perfil_privilegios_20261124_repeticao/HOST_VERIFICATION.json).

## Processo pai observado no Windows

Na sessão `session_20261124T015939Z_5e7d3fa3`, revisão `51a8f9aa325a57f9ffb6b55d3f3e6d2fa25ee19d`, a lista de processos do Windows retornou o PID pai 5760 para o controle suspenso (4860) e para o AppContainer suspenso (2800). O provisionador comparou os dois valores com o PID do controlador que iniciou. Os dois filhos foram encerrados com Job vazio, e o Host conferiu o pacote e as 12 saídas. [Verificação no Host](evidencias/b01r_processo_pai_20261124/HOST_VERIFICATION.json).

## Ambiente efetivo em execução

O caso `PA-environment` usou a revisão `9a2071a9f2a773637594b4463347479fba6ce426` na sessão `session_20261124T020926Z_672102fa`. A carga sintética foi retomada após a verificação do token, do pai, do Job e dos descritores. O controle comum encontrou as quatro variáveis na pasta autorizada. O AppContainer encontrou somente `USERPROFILE` na pasta autorizada. `LOCALAPPDATA`, `TEMP` e `TMP` divergiram. A execução falhou no critério de ambiente, e as duas fases confirmaram término e Job vazio. O Host conferiu o pacote e as 12 saídas. [Verificação no Host](evidencias/b01r_ambiente_20261124/HOST_VERIFICATION.json).

A Microsoft documenta o redirecionamento dessas três variáveis para o perfil AppContainer. O resultado é compatível com esse comportamento. A prova ainda precisa identificar a qual conta pertence o destino e o acesso efetivo a ele. [Documentação da Microsoft](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer).

### Correção no bootstrap

O bootstrap passa a definir `LOCALAPPDATA`, `TEMP`, `TMP`, `TMPDIR` e `USERPROFILE` a partir da pasta temporária do contexto já validado, antes de carregar pytest. A segunda barreira rejeita qualquer divergência posterior nessas variáveis.

Na sessão `session_20261124T022804Z_b247ab20`, revisão `30310eee6a64e971c4a1f8779b06e688d2ce00e9`, o bootstrap confinado completo foi aceito. A prova independente confirmou que o AppContainer ainda recebeu três caminhos redirecionados na criação e que, após aplicar a mesma função do bootstrap, as quatro variáveis medidas apontaram para a pasta autorizada. O controle comum também passou. O ensaio terminou com código 0, com Job vazio e limpeza confirmada. O Host conferiu 1.333 arquivos do pacote e 12 saídas. [Verificação no Host](evidencias/b01r_ambiente_normalizado_20261124/HOST_VERIFICATION.json).

## Abertura real de objetos entre identidades

O caso `PA-access` terminou com código 0 na sessão `session_20261124T024119Z_18c3542d`, revisão `c70352ef85479bbd5bf79c46b46fa18fcac140a9`. Com o alvo suspenso, cada observador tentou abrir os objetos com seis direitos de processo, cinco de thread e cinco de Job. O controlador obteve as 16 aberturas em cada fase. O lançador recebeu acesso negado para os 16 direitos em cada fase. O observador AppContainer recebeu acesso negado para os 16 direitos na fase confinada.

O Job alvo recebeu um nome exclusivo para permitir `OpenJobObjectW`; os observadores usaram Jobs separados. Os handles obtidos foram fechados sem executar operações nos objetos. O teste mediu a abertura com os direitos solicitados, incluindo o direito de suspensão e retomada. Os filhos alvo nunca foram retomados. Os Jobs ficaram vazios, e a remoção do perfil, do direito e da conta foi confirmada. [Verificação no Host](evidencias/b01r_acesso_real_20261124/HOST_VERIFICATION.json).

## Limites para integração

- O ambiente é corrigido depois da validação do contexto. Os destinos de perfil que o Windows atribui na criação e o acesso a eles ainda precisam ser medidos.
- O ensaio positivo original usou dois privilégios; na matriz posterior, somente atribuição bastou na sessão experimental. Sua necessidade em outros cenários continua aberta.
- A bateria negativa integrada e a autoridade operacional permanecem pendentes; as duas sessões positivas repetem somente a prova experimental suspensa. A entrada operacional continua bloqueada.
