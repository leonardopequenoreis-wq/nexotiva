# Próximo diagnóstico do erro 2 na criação AppContainer

A comparação T1 confirmou `SecurityIdentification` e ausência de `SeImpersonatePrivilege` no controlador sem direitos adicionais. Esse resultado explica por que a medição sob impersonação deve ser tratada como inconclusiva. A criação confinada de P2 continua falhando em `CreateProcessAsUserW` com WinError 2 após sucesso do controle ordinário. [Resultado T1 e histórico P2](diagnostico_perfil_appcontainer_p2.md).

## Preparação proposta

Preparar uma prova de rastreamento em Windows Sandbox descartável, com a mesma matriz P2, saída exclusiva e sem retomar o filho. Capturar operações de arquivo e registro durante a chamada confinada, com PID e horário da instância do controlador. Preservar também o controle ordinário anterior, os retornos nativos, as identidades, a reversão de privilégios e a remoção da conta. Nenhuma tentativa será interpretada como positiva se a coleta ou sua correlação falhar.

O Process Monitor registra atividades de arquivo, registro, processo e thread e é uma opção para a captura. A documentação do WPR descreve o perfil de registro incorporado como registro de alterações, portanto é necessário verificar se o perfil escolhido registra as **consultas** e os resultados desejados antes de usá-lo para investigar leitura ausente. Uma captura sem eventos relevantes é inconclusiva, salvo se controles positivos demonstrarem que a instrumentação os registraria. [Process Monitor](https://learn.microsoft.com/en-us/sysinternals/downloads/procmon), [perfis WPR](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/built-in-recording-profiles).

Antes da prova, verificar origem, versão e hash do instrumento, compatibilidade com o Sandbox e local de armazenamento. Preparar filtros por PID e intervalo medido, com cuidado para não descartar atividade realizada por outros processos ou serviços. Registrar o escopo e a perda de eventos. O arquivo bruto pode conter caminhos, identificadores ou dados sensíveis, portanto a revisão da exportação precede qualquer publicação. A preparação do pacote e a execução exigem a revisão do instrumento e de seus efeitos no convidado.

## Controles e interpretação

- Incluir operações de leitura conhecidas, bem-sucedidas e ausentes, de arquivo e registro sob o processo medido. Sem esses eventos no trace, classificá-lo como inconclusivo.
- Marcar o início e o retorno da chamada nativa, preservando PID, horário de criação do processo, código de retorno e relógio usado. Comparar os eventos do intervalo e considerar operações em outros processos quando existirem.
- Uma consulta ausente sob o perfil do controlador, próxima da chamada, sustenta a hipótese de resolução naquele perfil. Demonstrar causalidade exige controle adicional. A ausência de um evento não prova ausência da consulta.
- Uma operação ausente no espaço de objetos nomeados pode apoiar outra hipótese, mas Process Monitor e WPR devem ser avaliados quanto à capacidade de observá-la. Caso não a cubram, preparar medição nativa separada de leitura, sem presumir suporte.
- Testar também divergências de caminhos e acesso no token alvo. Códigos e eventos isolados não bastam para concluir qual recurso interno falhou.

Caso o rastreamento não possa ser preparado com cobertura demonstrada, preservar o resultado inconclusivo e revisar uma prova menor, por exemplo a consulta do diretório de objetos nomeados. A criação de um perfil adicional no controlador e a concessão de `SeImpersonatePrivilege` são experimentos separados que exigem revisão específica de seus efeitos e reversão.

## Contraprova de perfil descartável

O caso experimental `P2-profile` cria no perfil da conta controladora descartável o AppContainer da sessão, somente se a API confirmar criação nova. Ele compara o SID com o do lançador antes da prova e tenta excluir o perfil após a contenção. Um perfil preexistente nunca é excluído. Se a contenção do filho ou a exclusão do perfil não for confirmada, o processo permanece aberto e bloqueia a limpeza automática da conta e dos direitos. O filho permanece suspenso. O ambiente fornecido à criação é registrado pelos componentes anteriores, mas a leitura do ambiente efetivo do filho ainda não está implementada. Mesmo em caso de criação positiva, a segurança do vínculo entre perfis precisa ser avaliada antes de qualquer integração operacional.

## Pré-teste da captura local

A tentativa `session_20261123T025500Z_ee2ee1d6` gerou PML no diretório mapeado, mas o Process Monitor informou que o arquivo não foi fechado corretamente. A causa ainda não foi identificada. O arquivo original e seu hash permanecem no Host.

O módulo `tests.experimental_trace_preflight` prepara um pré-teste em sessão nova. Ele grava o PML primeiro em diretório temporário local do convidado, encerra a captura, tenta converter o arquivo local e exporta cópias exclusivas ao Host. Quatro leituras no mesmo PID verificam arquivo e chave de registro presentes e ausentes. O relatório só marca `PASSED` se os quatro eventos esperados aparecerem no CSV. Falha de inicialização, fechamento, conversão, leitura ou cobertura resulta em falha ou `INCONCLUSIVE`; não há chamada P2 nesse pré-teste.

O teste usa o Process Monitor 64 bits com SHA-256 `aa0b10e936feea464348695f8a85a2dcafd2cb3dabd1d47d8a57e7594783b27b`. A assinatura Microsoft foi verificada no Host. A captura bruta e o CSV podem conter dados do convidado e ficam em saída isolada para revisão antes de qualquer publicação. Somente um resultado de cobertura positivo permite avaliar a preparação de uma nova rodada P2. A hipótese de que o mapeamento da pasta causou a corrupção permanece não comprovada.
