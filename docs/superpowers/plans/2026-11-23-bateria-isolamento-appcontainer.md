# Bateria experimental de isolamento do AppContainer

> Execução sequencial com a skill superpowers:executing-plans.

O objetivo é verificar o ambiente efetivo e o acesso aos objetos do protótipo com o perfil descartável do controlador e somente o direito de atribuição de token. O [relatório anterior](../../resultado_perfil_controlador_b01r.md) registra a matriz de privilégios, a criação suspensa e o PID pai.

Cada ensaio físico usa uma sessão descartável com rede desativada, revisão fixa, saídas exclusivas e hashes conferidos no Host. A entrada operacional continua bloqueada.

| Caso | Ensaio | Critério |
| --- | --- | --- |
| Criação suspensa | Executar o controle comum e o AppContainer em `PA-profile`. | PID pai confirmado, token esperado, Job vazio e perfil, conta e direito removidos. |
| Ambiente | Executar uma carga sintética que compara `LOCALAPPDATA`, `TEMP`, `TMP` e `USERPROFILE` com a área de testes. Retomar somente após as verificações do filho e do Job. | As quatro comparações passam no controle comum e no AppContainer. Uma variável ausente ou divergente falha. Timeout, erro de inicialização e saída fora do protocolo ficam inconclusivos. |
| Acesso aos objetos | Medir aberturas por processos observadores com identidades confirmadas, enquanto o filho continua suspenso. | O controlador consegue abrir os objetos pelos direitos testados. A identidade sem autorização recebe acesso negado. Objeto ausente ou erro de inicialização do observador fica inconclusivo. |
| Contenção | Exercitar falhas da medição, encerramento e limpeza, com duplos quando o erro não puder ser produzido de forma controlada. | Falha de medição preserva a causa e dispara encerramento. Falha de contenção preserva os handles e bloqueia limpeza automática. |

- [x] Exercitar a classificação da saída do filho, inclusive valor divergente e saída fora do protocolo.
- [x] Executar o ensaio de ambiente no Sandbox e verificar o relatório e a limpeza. Controle comum aprovado. AppContainer reprovado em três das quatro variáveis.
- [x] Exercitar aberturas reais e controles positivos com as identidades da sessão. `PA-access` passou para o controlador, o lançador e o observador AppContainer. O relatório registra as 80 tentativas de abertura.
- [x] Executar a regressão e o Ruff. A regressão da revisão corrigida teve 542 testes aprovados, um ignorado e 184 subtestes aprovados. A suíte de contenção com duplos cobre falha da verificação de objetos e término inconclusivo.

Os observadores de acesso devem confirmar a identidade e a ligação dos objetos à sessão antes de abrir handles. O controle positivo usa o mesmo objeto e a mesma máscara solicitada. Cada handle aberto é fechado imediatamente. A recusa é medida na abertura, sem alterar objetos nem retomar o filho usado nesse caso.

A primeira sessão de ambiente, `session_20261124T020702Z_f6097cdf`, terminou antes do provisionamento com um erro de importação. O módulo da prova estava ausente da lista de arquivos do pacote. Os dez hashes de saída foram conferidos. A revisão `9a2071a` corrigiu a lista. O Host conferiu a inclusão do módulo e importou a entrada `PA-environment` usando o executável e o código do próprio pacote.

- [ ] Classificar os destinos observados como pasta autorizada, perfil do controlador, perfil do lançador ou outro. Comparar no convidado e registrar apenas a classificação, a identidade e os resultados de acesso a arquivos sintéticos.

- [x] Corrigir a divergência no bootstrap, verificar a segunda barreira e medir antes e depois no Sandbox. O AppContainer reproduziu o redirecionamento original e passou após a configuração.
