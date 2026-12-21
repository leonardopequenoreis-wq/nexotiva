# Criação do AppContainer e guarda dos handles pelo controlador

Atualização após execução física: a etapa 07 falhou antes da criação do filho alvo. O [diagnóstico consolidado](diagnostico_criacao_controlador_b01r.md) registra as medições de identidade, perfil e privilégios e compara alternativas documentadas. As menções históricas abaixo à execução pendente descrevem o estado anterior à rodada; não há criação positiva ou aceite deste caminho.

Estado: desenho experimental para implementação; o backend existente permanece inalterado e a entrada operacional continua bloqueada. Base: `9e4f27c` e [plano de integração](superpowers/plans/2026-11-20-integracao-consumo-experimental.md).

## Constatação no backend

Em `RealWin32ControllerBackend`, o caminho RPC executa `CreateProcessW`, cria o Job e retém processo e thread **no worker do lançador**; os números retornados por RPC são válidos nesse processo e as operações subsequentes também são feitas lá. Em modo direto, os handles pertencem ao processo chamador, mas criar o AppContainer diretamente sob a conta atual do coletor não comprova o token da conta padrão nem preserva a separação de identidades. Apenas duplicar os handles para o controlador também não comprova que o lançador perdeu acesso a eles ou não pode reabri-los.

## Caminho de ensaio proposto

1. O controlador obtém, a partir da instância retida e autenticada do lançador, um token primário apropriado, e valida identidade, elevação, integridade, grupos e proveniência antes de usá-lo. Falha ou privilégio indisponível bloqueia; não cair para criação sob o token do coletor.
2. O controlador prepara `STARTUPINFOEX` com as capacidades do AppContainer e, se a configuração exigir o lançador como pai observado, o atributo de processo pai com um handle retido e validado. Essa escolha pode afetar token, Job e outros atributos herdados: medir o resultado efetivo, não presumir que corresponde ao token fornecido.
3. A criação suspensa deve ocorrer no próprio controlador, com atributos de segurança explícitos para processo e thread desde a criação, sem herança de handles, para que os handles retornados sejam locais ao controlador. A DACL deve impedir que lançador e filho abram processo, thread ou Job com direitos de duplicação, alteração ou retomada, sem impedir as operações do controlador. Confirmar a política com testes reais por identidade; não tratar proprietário ou SID isolado como prova da ACL efetiva.
4. O controlador cria e retém o Job, associa o mesmo handle de processo recém-criado, e mede processo, thread, SID, token, pai, criação e Job usando esses handles. A assinatura e a retomada só podem ocorrer após essas verificações e consumo durável. Na falha, conter o processo/Job e confirmar término antes de fechar os handles; não entregar handles ou seus valores ao lançador.
5. Antes de empacotar o ensaio, rejeitar configuração incompleta e manter o caminho antigo identificado como experimental anterior. Não combinar evidências de processos ou revisões diferentes. Persistir relatórios sem senha ou token privado.

## Limites do desenho

`CreateProcessAsUserW` aceita token primário, atributos de segurança e `STARTUPINFOEX`, mas pode exigir privilégios que não estão comprovados na conta do controlador. `PROC_THREAD_ATTRIBUTE_PARENT_PROCESS` altera atributos herdados, incluindo token e Job; é necessário medir o token resultante e a associação real. Não presumir que esse arranjo funciona na configuração instalada. Documentação: [CreateProcessAsUserW](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessasuserw), [atributos de processo e thread](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute), [criação de AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer).

## Testes necessários antes da integração

- Duplos das APIs: falha em obtenção/duplicação do token, privilégios, descritores, atributos, criação, associação ao Job, medição e publicação; em cada ponto verificar ausência de assinatura ou retomada e fechamento dos recursos efetivamente criados.
- Windows com processos descartáveis: obter PID e criação pelos handles locais, recusar troca de thread/processo/Job e comprovar ausência de execução antes de `ResumeThread`; verificar contenção em erro, sem confiar em valores de handle recebidos por RPC.
- Windows Sandbox com contas distintas: medir SID, AppContainer e elevação do filho; verificar pai e Job; tentar abrir/duplicar processo, thread e Job sob lançador e filho; testar tentativas de retomada/reconfiguração e comprovar negação. Verificar controlador capaz de usar seus próprios handles e observar Job vazio antes da limpeza.
- Repetir com DACL, token, pai, Job e processo adulterados e ao perder o controlador. A entrada operacional deve continuar bloqueada em todos os casos. A prova usa contas e dados descartáveis e exige evidência física vinculada ao commit e à sessão.

## Pendência técnica

Ainda não há um caminho implementado de obtenção segura do token e criação com atributos explícitos no controlador independente. Este documento não altera o backend, não fornece uma prova das ACLs nem prepara um pacote executável de Sandbox; implementá-los e testá-los é necessário antes da rodada física.

## Componente experimental preparado

`tests/experimental_process_security.py` prepara atributos não herdáveis para processo e thread, usando um descritor com proprietário controlador e DACL protegida que concede acesso ao controlador e a SYSTEM. O componente normaliza SIDs por API Win32 e recusa identidades iguais, SID inválido ou lançador SYSTEM. Testes locais verificam descritor válido, DACL protegida, ausência de herança e representação da política. Um processo Windows sintético foi criado suspenso com esses atributos e retomado pelo handle de thread do criador; esse ensaio usa o token do próprio usuário e não cria AppContainer.

Esse componente ainda não é usado na criação real. Ele não examina grupos dos tokens nem prova o acesso efetivo de controlador, lançador e filho; também não demonstra que o controlador consegue atribuir o proprietário ou que o AppContainer inicializa com essa DACL. Essas propriedades exigem ensaio com tokens e contas distintos antes de qualquer integração ao fluxo real.

## Protótipo de criação com token

`tests/experimental_launcher_token.py` lê SID, tipo, elevação, grupos administrativos habilitados, integridade, restrição e estado AppContainer do mesmo handle de token. A política experimental exige token primário, identidade esperada distinta do controlador, integridade média e ausência de elevação, administrador habilitado, restrição ou AppContainer. A inspeção não autentica a origem do token; isso continua a cargo do controlador e de seu canal.

`tests/experimental_launcher_creation.py` combina essa verificação, os atributos de segurança e `CreateProcessAsUserW` com capacidade AppContainer e criação suspensa. Antes de devolver os handles, mede SID e propriedades do token do filho. O chamador confiável continua responsável por obter o token da instância autenticada, aprovar executável e ambiente, criar/atribuir e medir o Job, provar o pai, conter falhas e fechar handles. Se o término do filho após falha não for confirmado, a exceção preserva os handles para contenção. O pai registrado por este protótipo é o controlador; ele não comprova vínculo de pai ao lançador.

Testes locais leem um token Win32 real e rejeitam identidade da mesma conta; duplos das APIs exercitam parâmetros, retenção de handles e falhas de inspeção e contenção. Não foi demonstrada chamada nativa positiva de `CreateProcessAsUserW`, separação entre contas, ACL efetiva, associação ao Job ou execução do filho. O protótipo não está ligado ao backend real, não habilita a entrada operacional e ainda não há pacote de Sandbox pronto para essa prova.

## Coordenação inicial da prova suspensa

`tests/experimental_creation_probe.py` coordena criação, atribuição e medição pelo backend fornecido, sem retomar o filho. Em seguida solicita término, confirma término e Job vazio e somente então fecha os handles. Se o término ou esvaziamento não for confirmado, a exceção preserva os handles para contenção. Testes com duplos cobrem sucesso, falha de criação, atribuição recusada e término não comprovado. Esses testes não executam `CreateProcessAsUserW` nem provam acesso por contas distintas. O roteiro de Sandbox ainda precisa obter o token da instância autenticada, conectar o backend local, gravar diagnóstico vinculado e tratar a contenção antes de permitir limpeza.

`tests/experimental_creation_guest.py` prepara a ligação ao processo lançador retido: verifica que o handle está ativo, abre seu token, verifica novamente antes da criação e usa backend local para coordenar a prova. Uma função de diagnóstico grava resultado exclusivo vinculado à sessão, sem serializar valores de handles ou credenciais, e relança falha de contenção para o chamador. Os testes dessa ligação usam duplos; ela não autentica o canal do lançador nem implementa um comando de Sandbox. Ainda falta integrar o chamador que mantém o processo vivo em contenção não confirmada, encerra o lançador, verifica e exporta o diagnóstico e só então permite a limpeza. Nenhuma prova física foi executada para esse caminho.

## Entrada executável de ensaio

`tests/experimental_creation_entry.py` e `07-prova-criacao-token.ps1` compõem a entrada experimental. Ela exige os caminhos fixos do convidado, vínculo com o pacote somente leitura, modo isolado, conta e perfil derivados do GUID e relatório anterior de bootstrap aceito antes de iniciar a prova. Após sucesso, encerra o lançador e chama a limpeza existente; em contenção não confirmada, permanece em espera com os handles retidos e bloqueia a limpeza. A checagem do nome de usuário é uma guarda de uso acidental, não uma atestação de que o sistema é um Sandbox. A execução física continua pendente. O roteiro deve executar 01, 02, 06, 07 e 05; a limpeza é feita pela etapa 07 e não deve ser repetida pela etapa 04.
