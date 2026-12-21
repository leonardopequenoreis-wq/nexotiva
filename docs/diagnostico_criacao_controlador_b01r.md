# Diagnóstico físico da criação pelo controlador

Estado: prova de criação reprovada; entrada operacional bloqueada. Esta revisão consolida a sessão `session_20261122T003545Z_172dea30`, sem modificar o backend ou conceder privilégios.

## Vínculo e integridade

O código empacotado corresponde ao commit `6e1fa623c45c86605d35ea5330919c940eb325e0`. O Host session ID é `011edc0c-8d8e-460b-a938-b0b6c570782d`, e o GUID é `906ec8da-06b0-4860-b081-07e1831c73b4`. A data no nome da sessão é UTC.

O [manifesto](evidencias/b01r_criacao_diagnostico_20261122T003545Z_172dea30/validation_manifest.json) identifica 35 arquivos copiados integralmente e sete módulos do pacote comparados com os blobs do commit. Os sete coincidem byte a byte. O [inventário SHA-256](evidencias/b01r_criacao_diagnostico_20261122T003545Z_172dea30/SHA256SUMS.txt) permite verificar as cópias. Hashes demonstram integridade, não atestação independente do convidado.

Os coletores foram preservados com extensão `.txt`: são fontes históricas específicas da sessão, não comandos suportados. Não foram incluídos arquivo de credenciais, senhas ou tokens privados. A observação do lançador v2 é transcrição de captura de tela; seu arquivo bruto de saída não foi exportado e esse worker não mediu independentemente o próprio SID. As demais saídas são arquivos produzidos no convidado.

## Resultados observados

| Ensaio | Resultado | Alcance |
| --- | --- | --- |
| Etapa 07, criação com token e AppContainer | `FileNotFoundError`, WinError `2` | Executável, diretório de trabalho e hive do lançador existiam na medição anterior à chamada; isso não prova acesso efetivo durante a criação. |
| Consulta de pasta no mesmo processo | Controlador: `0x80070002`; lançador sob impersonação: `0x00000000`, pasta existente; após reversão: `0x80070002` | Demonstra dependência do contexto da thread nessa consulta, sem demonstrar a causa do erro da criação. |
| Criação com AppContainer, controlador | Chamada nativa falsa, erro `2` | Nenhum filho alvo criado. |
| Mesma criação sob impersonação do lançador | Chamada nativa falsa, erro `1314` | A troca de contexto não produziu criação positiva. |
| Controle sem atributos AppContainer | Chamada nativa falsa, erro `1314` | A barreira de privilégio também ocorre sem AppContainer; não houve filho alvo a medir. |

Fontes: [etapa 07](evidencias/b01r_criacao_diagnostico_20261122T003545Z_172dea30/controller-creation-probe.json), [consulta com reversão](evidencias/b01r_criacao_diagnostico_20261122T003545Z_172dea30/same-process-folder-comparison.json), [criações comparadas](evidencias/b01r_criacao_diagnostico_20261122T003545Z_172dea30/creation-context-comparison.jsonl) e [controle sem AppContainer](evidencias/b01r_criacao_diagnostico_20261122T003545Z_172dea30/plain-suspended-creation-control.json).

A [medição de privilégios](evidencias/b01r_criacao_diagnostico_20261122T003545Z_172dea30/token-privilege-comparison.json) encontrou no controlador `SeIncreaseQuotaPrivilege` presente e desativado, `SeAssignPrimaryTokenPrivilege` ausente e `SeImpersonatePrivilege` presente e ativado. Os três estavam ausentes no lançador; o worker terminou com código zero. O erro genérico `1314` não identifica sozinho o privilégio faltante. A API pode habilitar temporariamente privilégios já presentes; portanto não se pode concluir que ativar a quota resolveria esta configuração. [Fonte: CreateProcessAsUserW](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessasuserw).

O primeiro coletor `inspect-launcher.py` excedeu o limite documentado de 1024 caracteres da linha de comando e falhou com argumento inválido. A versão v2 reduziu a linha e produziu a observação transcrita. Essa falha do coletor não demonstra falha do perfil. [Fonte: CreateProcessWithLogonW](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-createprocesswithlogonw).

Workers auxiliares foram iniciados para os diagnósticos; as tentativas de criar o filho alvo falharam antes de devolver seus handles. O bootstrap anterior aceito, preservado em `relatorios/`, pertence ao caminho experimental anterior. Não constitui aceite da etapa 07, que não confirmou limpeza bem-sucedida nesta rodada.

## Alternativas documentadas e lacunas

| Alternativa | Propriedade relevante | Lacuna para o contrato |
| --- | --- | --- |
| `CreateProcessAsUserW` por autoridade independente provisionada | Aceita token e atributos explícitos de segurança de processo/thread; devolve handles ao chamador. Pode exigir quota e atribuição de token. | Definir conta e direitos mínimos, resolver contexto do perfil e demonstrar criação, ACL efetiva, token, pai, Job e contenção. Nenhum direito foi concedido nesta revisão. |
| `CreateProcessWithTokenW` no controlador | Exige impersonação, presente no controlador observado; documenta `STARTUPINFOEX` e devolve handles. | A assinatura não oferece `lpProcessAttributes`/`lpThreadAttributes`; não foi demonstrada a política de objetos desde a criação nem o AppContainer nesta configuração. Aceitar a estrutura estendida não prova todos os atributos necessários. |
| `CreateProcessWithLogonW` no controlador | Dispensa privilégios especiais, usa credenciais e devolve handles. | Sua assinatura também não oferece aqueles parâmetros de segurança. O parâmetro de inicialização documenta `STARTUPINFO`; não há prova aqui de equivalência ao protótipo nem das ACLs exigidas. |
| Criação no lançador e duplicação de handles | Pode produzir handles locais no controlador. | Não comprova perda de acesso pelo lançador nem impede reabertura de processo/thread/Job. Não satisfaz sozinho o contrato. |

Referências primárias: [CreateProcessAsUserW](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessasuserw), [CreateProcessWithTokenW](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-createprocesswithtokenw) e [CreateProcessWithLogonW](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-createprocesswithlogonw). A tabela avalia adequação ao contrato do projeto; não garante funcionamento das alternativas.

## Verificação da consolidação

O runner `scripts/run_synthetic_tests.py` terminou com código zero: 496 testes e 171 subtestes aprovados, um teste ignorado e sete avisos. Ruff passou. Foram conferidos os hashes das cópias, os links locais deste diagnóstico e a igualdade byte a byte dos 37 arquivos de evidência no índice Git, incluindo manifesto e inventário. Os espaços finais dos logs brutos foram preservados; a verificação de espaços dos três documentos editados passou. A regressão local não substitui a criação física positiva ainda ausente.

## Próxima etapa proposta

Após P2, o [diagnóstico do perfil AppContainer](diagnostico_perfil_appcontainer_p2.md) registra o controle ordinário positivo, a falha confinada e o plano para identificar a API que retornou erro 2.

O [plano de ensaio para revisão](superpowers/plans/2026-11-21-ensaio-criacao-autoridade-b01r.md) detalha a matriz de privilégios, a reversão e os critérios da nova prova suspensa.

Preparar um plano de ensaio para `CreateProcessAsUserW` sob autoridade descartável independente com direitos mínimos explicitados. Antes de qualquer concessão, identificar direitos necessários, escopo, reversão, contexto do perfil e critérios de interrupção. Manter o filho suspenso, os handles no controlador e a entrada operacional bloqueada; medir token, ACLs por identidades distintas, Job e contenção antes de considerar retomada. A revisão deve decidir se o provisionamento justifica investigar outra API, sem substituir a proteção desde a criação por ajuste posterior de ACL.

Esta consolidação não implementa esse plano. Os critérios C1–C7 continuam pendentes para aceite integrado, conforme o [relatório das operações](relatorio_operacoes_diario_b01r.md).
