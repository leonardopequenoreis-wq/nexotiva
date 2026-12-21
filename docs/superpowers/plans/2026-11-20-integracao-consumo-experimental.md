# Integração experimental de consumo: plano de implementação

**Objetivo:** ligar a autenticação do lançador à confirmação assinada do consumo durável, preservando a trava operacional e evidenciando os limites de cada camada.

**Arquitetura:** o controlador retém handles e autentica a mensagem lida no pipe; a autorização usa o diário SQLite e somente depois do consumo emite e publica contexto e recibo. O bootstrap verifica o recibo vinculado à instância do filho; o canal do lançador não autentica o filho.

**Tecnologia:** Python, SQLite, CNG/Win32 e Windows Sandbox. **Especificação:** `docs/plano_integracao_autoridade_consumo_b01r.md`.

## Restrições e verificação

- Autoridade sintética somente em ensaio; nenhuma seleção operacional pelo ambiente ou pedido, e entrada operacional bloqueada.
- Em erros, inclusive publicação parcial ou tempo expirado, sem retomada e sem segunda autorização; contenção pelo chamador que detém os handles.
- Testes com pipe Win32 real e SQLite real distinguem funções simuladas de processo suspenso, servidor completo e controlador provisionado; estes últimos exigem teste físico próprio.
- Casos prioritários: SID/PID/instância divergentes, recibo incorreto ou ausente, concorrência, falhas de diário e publicação, validade temporal, reinício e fechamento do Job.

## Tarefas

- [x] Criar testes que conectem mensagem autenticada, diário real, emissão e validação do recibo e ordem de publicação/retomada; observar falha antes da mudança.
- [x] Implementar adaptador experimental explícito em `tests/launch_authorization.py`, usando `LauncherChannel`, `LaunchJournal` e `issue_experimental_consumption_receipt`; entradas de PID e horário vêm do chamador que retém o filho. Publicar os bytes do contexto e recibo juntos por callback, sem declarar atomicidade de arquivos.
- [x] Cobrir no adaptador erro de assinatura do contexto e diário bloqueado; rejeição de canal, erro na emissão do recibo, falha parcial de publicação e tentativa repetida também foram exercitados. Testes anteriores cobrem casos isolados de diário e relógio.
- [ ] Executar a bateria sintética do repositório e Ruff, revisar o diff e registrar cobertura, faltas e limitações de provisionamento e proteção física. Nunca apresentar esse adaptador como controlador independente concluído.
- [ ] Versionar a alteração e preparar para aprovação o próximo ensaio físico ou lote de integração necessário, sem reutilizar evidência anterior como prova do novo código.

## Resultado parcial

O adaptador é chamado nos testes, mas ainda não foi ligado a um servidor real do controlador. Os testes exercitam pipe Win32, SQLite e verificação ES256 reais, com callbacks simulados para assinatura do contexto, publicação e retomada. Não comprovam controlador independente provisionado, proteção dos arquivos até o uso nem execução AppContainer do novo fluxo. A implementação completa e os ensaios físicos permanecem pendentes.

## Fronteira do servidor identificada na revisão

O RPC existente em `tests/synthetic_appcontainer_controller.py` usa TCP com token e deixa os handles do processo, da thread e do Job no worker do lançador. Ele não disponibiliza a conexão de pipe esperada por `LauncherChannel` nem satisfaz o requisito de o controlador reter os handles. Portanto, chamar o adaptador nesse RPC não comprovaria a autenticação e a posse de handles exigidas pelo contrato. Também não é suficiente combinar `poll` e leitura de uma mensagem limitada: uma mensagem parcial pode deixar a leitura bloqueada após o sinal de disponibilidade.

O próximo lote precisa projetar e verificar um servidor de pipe exclusivo com DACL, autenticação da mensagem efetivamente lida, leitura completa sob prazo e cancelamento comprovado, limites de tamanho, encerramento em falha e guarda dos handles no processo controlador. A criação, atribuição ao Job, medição e retomada devem usar os mesmos handles retidos, sem conceder ao lançador capacidade de retomada. Validar primeiro em processos descartáveis separados e com casos de mensagem parcial, conexão trocada, cliente incorreto, timeout e queda; depois integrar ao fluxo AppContainer. Não usar TCP com token como substituto da identidade do cliente nem declarar esse lote concluído com callbacks simulados.

### Transporte experimental inicial

`tests/experimental_pipe_server.py` cria um pipe de instância única, com DACL explícita, recusa de clientes remotos, leitura em modo de mensagem e I/O sobreposto, e autentica SID e instância do lançador retido antes de devolver os bytes. Usa um prazo comum para conexão e leitura e espera a conclusão do cancelamento antes de liberar a operação. O nome é restrito a um namespace de ensaio; não é um servidor operacional.

Testes em processos Windows separados cobrem mensagem positiva, PID e SID divergentes, mensagem acima do limite, timeout sem conexão e cliente conectado sem escrever. A execução exige permissões para criar e abrir o pipe; no sandbox da ferramenta a abertura retornou acesso negado, e a rodada com permissões do Windows passou. O prazo limita a espera inicial; a confirmação de término do cancelamento aguarda sem prazo adicional, de modo que não está demonstrado um limite de tempo total sob falha do sistema. Esses testes usam a mesma identidade de usuário e não comprovam DACL entre contas distintas. Ainda faltam integração ao fluxo real, proteção contra troca/queda em todas as etapas, testes com contas distintas, posse e uso dos handles do filho pelo controlador real e prova AppContainer. Em particular, o processo atual do lançador continua com seus handles; este transporte não satisfaz C1–C2 por si só.

### Integração local do pipe e adaptador

`serve_experimental_authorization` aceita apenas a mensagem fixa `authorize-v1` e chama o adaptador de recibo enquanto a mesma conexão permanece aberta. A leitura autentica o lançador e o adaptador repete a autenticação antes de reservar. Ensaios entre processos separados exercitam a mensagem válida e a recusa de mensagem desconhecida. Em um dos ensaios, o processo controlador do teste cria um processo Windows sintético suspenso, retém os handles de processo e thread e retoma pela thread após confirmar o consumo; outro confirma que mensagem inválida não inicia o processo nem reserva o lançamento.

Esses testes não alteram o controlador experimental existente: o processo sintético não é AppContainer, não é atribuído a Job nessa prova e não usa política instalada ou chave independente. O servidor novo ainda não está conectado ao fluxo real de criação de processos; a guarda, verificação e contenção dos handles continuam sendo responsabilidade do chamador. A mesma conta foi usada para os processos dos testes. Permanecem pendentes contas diferentes, proteção de publicação, testes de queda e reconexão, integração AppContainer, e prova de que o lançador não possui handles capazes de retomar ou reconfigurar o filho.
