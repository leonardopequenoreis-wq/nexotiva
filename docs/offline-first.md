# Princípios e Arquitetura Offline-First do Nexotiva

## 1. O Desafio Rural e Amazônico

As cooperativas e associações rurais atendidas pelo **Nexotiva** atuam frequentemente em áreas ribeirinhas, florestais ou de assentamentos agroextrativistas em todo o país. Nesses territórios:

1. A conexão com a internet é intermitente, lenta ou totalmente inexistente durante semanas;
2. Quedas de energia elétrica são frequentes;
3. As operações administrativas (recebimento de safras, pesagem, adiantamentos financeiros, pagamentos) precisam acontecer em tempo real no entreposto ou escritório local.

Por essas razões, o **Nexotiva foi projetado como uma aplicação 100% Offline-First**.

---

## 2. Pilares Técnicos da Operação Offline-First

### 2.1 Armazenamento Local Robusto com SQLite WAL
* Todos os dados são armazenados localmente no arquivo SQLite em `%LOCALAPPDATA%/Coopera/coopera.db`.
* O modo **Write-Ahead Logging (WAL)** (`PRAGMA journal_mode=WAL`) garante que transações sejam gravadas com segurança sem travar leituras concorrentes e assegura recuperação automática contra desligamentos bruscos ou quedas de energia.
* **Valores em dinheiro e quantidades.** O SQLite não tem tipo decimal: `Numeric(12, 2)` e `Numeric(12, 3)` são gravados como ponto flutuante, o que guarda exatamente valores de até 12 dígitos (medido até R$ 9.999.999.999,99 e 999.999.999,999). A exatidão depende de nada chegar ao banco com casas a mais: valores digitados são arredondados (meio para cima) antes de gravar e recusados acima do teto; valores recebidos pela sincronização (lotes, devoluções, pacote de adesão) com mais casas ou mais dígitos do que o campo aceita são recusados, nunca gravados crus. Totais são somados em `Decimal`. Desde 4/12/2026 a própria
  coluna (`ExactNumeric`) recusa, na gravação, valor com casas ou dígitos a mais, `float` ou texto,
  venha de onde vier. Para conferir uma base antiga, `python scripts/scan_numeric_values.py
  <cópia.db>` lê uma **cópia** em modo imutável (recusa os caminhos da base de produção) e lista os
  valores gravados de forma inexata, sem alterar nada.

### 2.2 Descentralização e Chaves UUID
* Sistemas convencionais dependentes de ID autoincrementado (`1, 2, 3...`) sofrem conflitos catastróficos quando dois computadores ou dispositivos móveis criam registros offline simultaneamente.
* O Nexotiva utiliza **UUID v4** como chave primária de todas as entidades, permitindo que cada dispositivo (desktop do escritório ou smartphone no campo) crie registros autonomamente com garantia probabilística de unicidade universal.

### 2.3 Preservação com Soft Delete
* Quando um cooperado é inativado ou um registro é cancelado, não ocorre deleção física no SQLite.
* O campo `deleted_at` registra a data/hora da remoção lógica, mantendo o histórico intacto para cálculos de anos anteriores e viabilizando a propagação da exclusão em futuras sincronizações.

---

## 3. Sincronização Desktop e proposta móvel

O Nexotiva troca eventos causais autenticados em arquivos `.coopera-data`. O receptor confirma a custódia do pacote e reconcilia as revisões conforme suas pré-condições. Alterações concorrentes entram na fila de conflitos. A decisão física de um recebimento é uma operação do conferente com autorização local, auditada no desktop. O contrato da proposta e a devolutiva estão descritos no [guia de recebimento](receiving.md).

Estações atualizadas leem arquivos antigos no formato 1. Pacotes que carregam campos históricos novos, origens ou recebimentos usam formato 2 e são recusados na importação por versões anteriores. Encerre a operação nas estações antigas e atualize os pares antes da troca desses pacotes. Os eventos anteriores e os hashes dos campos ausentes permanecem compatíveis. Se houver reenvio, preserve o pacote e os identificadores originais.

**Repasse pela estação principal (desde 23/12/2026, R19).** A troca é em estrela: cada posto (`SPOKE`) troca pacotes só com a estação principal (`HUB`), que inclui no pacote de um posto os lançamentos que recebeu dos outros. As regras:

- a estação principal só repassa o que ela já decidiu, isto é, até o último lançamento aplicado em sequência de cada origem. Um conflito aberto nela segura o que vem depois na mesma origem;
- cada lançamento segue como a origem o gravou, com a mesma identidade, sequência e impressão digital. O pacote diz quais lançamentos a estação principal não aplicou (por exemplo, o lado descartado de um conflito); quem recebe os guarda como `REJECTED`, com o código `SUPERSEDED_AT_HUB` (substituído) ou `NOT_APPLIED_AT_HUB` (recusado ou descartado na Sede, e a tela avisa), e não os aplica;
- um lançamento feito sobre outro que ainda vem em outro pacote espera por ele, em vez de abrir um conflito falso;
- o comprovante traz uma confirmação por estação de origem. Uma origem suspensa não impede as outras de entrar;
- o pacote sem lançamentos repassados, sem versões juntadas e sem registros com mudanças paralelas a informar mantém o formato anterior. O outro (`SYNC_RELAY_V1`) é recusado por versões anteriores, sem gravar nada;
- só a estação principal pode trazer lançamentos de outra origem. Um pacote assim vindo de um posto é recusado.

**Quando há conflito.** A estação compara o histórico do registro, e não só o número da versão. Cada lançamento diz em que versão se baseou, e cada decisão diz quais dois lados juntou:

- se a versão recebida já inclui a daqui, ela entra; se a daqui já inclui a recebida, nada muda (`SUPERSEDED`);
- se as duas versões atuais têm o mesmo conteúdo, elas são juntadas sem pergunta, e o pacote conta às outras estações qual versão foi juntada com qual. Ter passado pelo mesmo valor no meio do caminho não conta;
- a decisão da estação principal dispensa a de outra estação sobre as mesmas mudanças, mas não uma mudança feita depois, nem uma decisão tomada depois de ver a dela;
- em qualquer outro caso há conflito, e a pessoa decide. Uma série de mudanças do mesmo registro gera uma pergunta só, sobre a última que pode entrar;
- o conflito aberto é reavaliado a cada importação e fecha sozinho quando chega a versão que o resolve, com registro na auditoria;
- na recuperação depois de restaurar uma cópia, o lado já substituído volta ao registro sem ser aplicado, e o conflito que estava aberto volta como pendência.

**Estoque das entregas (23/12/2026).** A movimentação de estoque de uma entrega é consequência dela, e não um lançamento à parte. Ela tem o mesmo identificador em todas as estações e não abre pergunta própria: a pergunta é só sobre a entrega. Depois da decisão, a entrada em custódia fica igual à quantidade aceita, e a saída por estorno também, quando a entrega está estornada. Uma base que já tinha o saldo diferente é acertada na próxima troca de pacotes. Cada acerto entra na auditoria com a quantidade de antes e a de depois. Atualize todas as estações para a mesma versão antes de trocar pacotes.

**A versão que vale é a da Sede (24/12/2026).** Quando duas estações mudam o mesmo registro ao mesmo tempo, cada uma decide com o que já recebeu, e a ordem dos pacotes podia deixar uma delas com outro valor, sem aviso. Agora o pacote e o comprovante da Sede dizem qual versão ficou valendo nesses registros e quais lançamentos deles ela já tinha decidido. O posto passa a mostrar essa versão só quando todos os lançamentos do registro que há nele estão nessa lista e nenhum espera decisão ali. Uma mudança que a Sede ainda não recebeu nunca é substituída, mesmo quando uma base voltou por fora do programa e reusou o número de outro lançamento: a lista traz a identidade de cada um, e não o número. A tela avisa quantos registros mudaram, e a auditoria mostra quais. Para isso valer também quando a última mudança foi do posto, importe o comprovante que a Sede devolve.

**Limites conhecidos (24/12/2026):**

- a liberação de custódia fica só na estação onde foi feita. Se a decisão do conflito diminuir uma entrega que já tinha produto liberado, a custódia dela fica negativa, e a tela mostra a diferença; quem liberou revoga a liberação em **Estoque → Custódia**;
- a recuperação da estação principal ainda recusa tudo quando ela já tinha recusado um lançamento de um posto;
- se um posto muda um registro, volta ao valor que a estação principal também tinha e só então importa o pacote dela, a mudança seguinte pode abrir um conflito entre duas versões do próprio posto. Escolha a mais recente;
- quando a Sede recusa uma mudança de um posto, o registro pode continuar diferente nesse posto: a mudança não é apagada. O aviso da recusa diz o que conferir;
- quando o arquivo da base de um posto é trocado por uma cópia antiga por fora do programa, a Sede não reenvia o que ele já tinha confirmado, e o posto pode continuar com valores antigos. O sinal é um erro ao importar o comprovante. Restaure sempre pela tela de cópias de segurança, que exige a recuperação;
- a lista das versões que valem cita até 20.000 lançamentos por pacote, a partir dos registros mudados por último. O registro que passar disso só é acertado quando mudar de novo;
- estações com o mesmo conteúdo podem guardar números de versão diferentes até a próxima troca com a Sede.

**Módulos que ficam só na estação (desde 9/12/2026, A02).** Títulos e baixas, contribuições, operações comerciais, custódia, reservas, entregas, documentos, extrato bancário, contratos e oferta prevista, pontos e agenda de coleta, fixação de preço e laudos de qualidade (esquemas 013 a 018) **não são sincronizados**: ficam só na estação onde foram lançados. Lance esses módulos sempre na mesma estação; a tela de sincronização mostra esse aviso de forma fixa. Para não deixar registros soltos, a estação que tem qualquer lançamento desses módulos (inclusive inativado) **não entra nem readere** numa sincronização; o sistema recusa com a lista do que encontrou. Desde 25/12/2026, a estação principal que os tem **prepara a adesão**: gerar o pacote só lê a base, e a tela lista antes o que a outra estação não vai ver. A entrega de venda feita em outra estação é reconhecida pela saída de estoque, por produto, e descontada do que se pode entregar ou devolver. **Preço fixado só na Sede (decisão de 25/12/2026):** ele não deixa sinal nas outras estações e podia ser repetido, com dois pagamentos pela mesma mercadoria. Por isso o posto não fixa, e a Sede fixa também o das liberações feitas nos postos, refeitas pelas saídas de estoque deles (`list_releases_elsewhere`). A observação da saída leva o identificador do cooperado no começo, antes do que é digitado (`release_note`); as telas mostram só o nome, e a saída antiga, sem o identificador, continua reconhecida pelo nome. O limite é por cooperado e produto (liberado em vigor menos o que já tem preço), porque a liberação revogada e feita de novo tem outro identificador. Se o posto revogar uma liberação que já tem preço na Sede e não a refizer, **Conferir Números** avisa na Sede. O laudo de qualidade e o preço que um posto já tinha fixado antes desta regra não chegam à Sede: as duas telas avisam para confirmar por outro meio. A estação é um posto enquanto o dispositivo da Sede não for revogado nela, mesmo com o pareamento parado. O posto que revogou a Sede perdida volta a fixar, sem conhecer os preços dela. O perfil de módulos é só configuração da estação e não trava.

### 3.1 Adesão de estação nova (código de uso único)

Uma estação nova entra na sincronização por **adesão**, nunca por cópia da base (uma cópia não
tem numeração própria e fica impedida de lançar).

1. Na estação nova (instalação nova, sem cadastros nem lançamentos), o operador lê a identidade
   completa do computador na tela de Sincronização (parando o mouse sobre "Dispositivo local").
2. Na estação principal, um administrador usa **Preparar adesão de estação**, informa essa
   identidade e um nome, e salva o pacote `.coopera-join`. A tela mostra **uma única vez** um código
   de 20 caracteres (`XXXXX-XXXXX-XXXXX-XXXXX`). O código não é gravado em lugar nenhum.
3. O pacote vai por pendrive; o código vai à parte (anotado ou dito), nunca junto com o arquivo.
4. Na estação nova, um administrador usa **Aderir com código**, escolhe o pacote e digita o código
   (maiúsculas, espaços e hífens não importam; O vale 0 e I/L valem 1).

Do código saem, por derivação (`scrypt` + HMAC-SHA256, só biblioteca padrão), a chave que autentica
o pacote e as duas chaves do canal entre as estações, já ligadas às identidades das duas. Por isso a
adesão também deixa as duas estações **pareadas**. O pacote leva os registros atuais, a linhagem de
gerações, as cabeças causais e até onde cada origem de lançamentos já está incluída; a estação nova
só aceita se os registros gravados conferirem com o resumo do pacote, e a entrega seguinte começa
depois do que já veio no pacote.

Recusas (nada é gravado): código errado ou pacote alterado; pacote preparado para outra estação;
estação que já participa de uma sincronização, já tem dispositivos ou já tem dados; na estação
principal, sincronização bloqueada, identidade já cadastrada ou já usada em lançamentos. Uma estação que sincroniza com uma principal
também não prepara adesão: só a principal repassa lançamentos de uma estação às outras. Se a principal
se perdeu, revogue o dispositivo dela, e a estação passa a preparar.

**Readesão de estação com dados** (decisão do responsável pelo produto em 4/12/2026, "Backup +
planilha + trocar"). Serve só para a estação que ficou na geração encerrada quando a principal
recomeçou depois de divergência. A principal prepara a adesão normalmente (mesma identidade) e o
pacote passa a levar a lista de lançamentos que ela tinha na geração antiga. Na estação, **Aderir com
código** percebe que há dados, avisa (padrão "Não") e pede a pasta do backup e o nome da planilha:

1. sem gravar nada, confere que a geração da estação é a encerrada no pacote, que é o mesmo conjunto
   de dados e que a principal é um dispositivo conhecido e não revogado aqui;
2. faz **backup completo** (`.coopera-backup`) e confere o arquivo;
3. com a base travada, recusa se algo mudou desde o backup; grava a **planilha** (CSV, separador `;`)
   com cada lançamento que a principal não tem (`NAO_CHEGOU_A_PRINCIPAL`), tem em outra versão
   (`PRINCIPAL_TEM_OUTRA_VERSAO`) ou recebeu e não vale lá (`NAO_VALE_NA_PRINCIPAL`); apaga os cadastros e lançamentos de negócio desta estação e adota
   os da principal, numa única transação. O histórico de sincronização e a auditoria da geração antiga
   ficam guardados. A auditoria registra os SHA-256 do backup e da planilha, sem os conteúdos.

Se algo falhar no passo 3, nada é trocado e a planilha é apagada; o backup fica. Os dados antigos só
existem no backup: os lançamentos da planilha precisam ser relançados à mão.

Posse depois da readesão (decisão do responsável pelo produto em 4/12/2026, "Quem lançou a
criação"): os registros cuja criação esta estação lançou, em qualquer geração, continuam dela
(locais, com a identidade dela), conforme o histórico próprio que a troca preserva. Ela segue
podendo cancelar a própria venda ou estornar a própria entrega; o resto chega como vindo da
principal. A auditoria da adesão registra quantos registros continuaram desta estação.

**Revogar dispositivo** (somente administrador, com motivo escrito) é definitivo: a base deixa de
aceitar e de enviar pacotes para ele, os pareamentos ficam revogados, as chaves do canal são apagadas
e a revogação fica na auditoria. O aparelho só volta reinstalado, com identidade nova, por adesão.
Durante a recuperação de uma base restaurada, a revogação auditada dispensa o dispositivo da
confirmação exigida para liberar; a tela avisa que lançamentos que só ele tinha ficam perdidos.
O que ele já devolveu e ainda não foi aplicado deixa de se abrir, porque a chave é apagada (27/12/2026, X-03).
Se alguma dessas cópias traz um lançamento que nenhum outro dispositivo devolveu, ou outra versão de um lançamento
daqui, a revogação é recusada, com a quantidade, até usar **Aplicar eventos guardados** ou escolher onde salvar uma
planilha com eles; as posições ficam na auditoria (`discarded_quarantine`). Depois da revogação, essas cópias não
contam mais como quarentena a aplicar. Uma cópia danificada também deixa de contar quando o mesmo dispositivo devolve
de novo o que havia nela, ou quando tudo já tinha entrado.

Readesão com a mesma identidade só é permitida para dispositivo de geração encerrada pelo recomeço (nunca na mesma geração, nunca para revogado); nos outros casos, o posto cria uma identidade nova. Decisão do responsável pelo produto em 11/12/2026 ("C3-a"): o pareamento grava o método realmente usado, `JOIN_CODE` (código de adesão), aceito pelo banco desde a migração 020; os pareamentos antigos gravados como `QR_PLUS_SAS` cujo histórico registra a adesão por código foram corrigidos pela própria migração, com registro na auditoria.

## 4. Estratégia de Backup e Restauração

Em ambientes offline, o backup físico em pendrive ou disco externo é o principal mecanismo de segurança contra falhas de hardware:

1. **Geração de Cópia Consistente**: Uso do comando de backup online do SQLite (`VACUUM INTO` ou API de backup do SQLite), garantindo que o banco copiado não esteja corrompido ou no meio de uma transação pendente.
2. **Armazenamento**: Pacotes de backup no formato `.coopera-backup` no diretório `%LOCALAPPDATA%/Coopera/backups` e em mídias removíveis (pendrives USB).
3. **Restauração Segura**: Validação de integridade do arquivo antes de substituir o banco de dados ativo.

### Restauração de uma instalação sincronizada

Restaurar um backup pode fazer journal e contadores voltarem a um ponto anterior a eventos
já recebidos pelos pares. Quando o backup tem geração sincronizada, a cópia privada é marcada
como `RECOVERY_INCOMPLETE` antes da troca. Ponteiro da geração, eventos, cabeçotes e contadores
são preservados. Faça login novamente: consultas, relatórios e backups continuam disponíveis;
novos lançamentos sincronizáveis, lotes e ACKs ficam bloqueados. A tela mostra “Recuperação
necessária”. Nenhuma geração ou identidade nova é criada automaticamente.

Preserve backup, snapshot de segurança e pacotes já trocados. A retomada exige recuperação
coordenada que confronte o estado com as outras estações. Esta versão fornece o bloqueio
preventivo, não um assistente de retomada. Não altere status/contadores/UUIDs por SQL e não
use reemissão de identidade como atalho. Instalações sem geração sincronizada mantêm o fluxo
normal de restauração.

#### Evidências de recuperação (diagnóstico)

Com a geração bloqueada ou ativa, a tela de sincronização exporta e compara arquivos de evidência
autenticados pela chave do pareamento ativo (formato `RECOVERY_EVIDENCE_V2`). O arquivo traz apenas
referências — origem, sequência, identificador, impressão digital e situação local (`JOURNAL`,
`RECEIVED`, `APPLIED`, `PENDING_DEPENDENCY`, `CONFLICT`, `SUPERSEDED`, `REJECTED`) —, as fronteiras
de contador e de marcas d'água por origem, o dispositivo emissor e a data de captura. Não traz
dados de cooperados nem conteúdo de lançamentos. O emissor declarado precisa ser o par selecionado;
arquivos com campos fora do formato, duplicados ou acima de 200 mil referências são recusados.

A comparação destaca quando o outro dispositivo conhece lançamentos **deste** computador que a base
restaurada não tem: novos lançamentos aqui repetiriam essa numeração. Limites: uma referência não é
o evento; “recebido” não é “aplicado”; um arquivo autêntico pode estar desatualizado e não prova que
outra estação não tenha dados mais novos. A comparação **não libera** a sincronização.

Para comprovar que a evidência do outro computador é **recente**, use **Pedir evidência
atualizada**: o Nexotiva cria um pedido com um valor aleatório, registra-o na auditoria e grava o
arquivo do pedido. No outro computador, **Responder pedido de evidência** autentica o pedido
(precisa ter vindo do par selecionado e ser dirigido a esse computador) e grava uma resposta que
contém o valor. Ao comparar a resposta, a atualidade aparece como *comprovada*; arquivos sem pedido,
com pedido desconhecido ou com pedido já usado por outro arquivo aparecem como *não comprovada*.
Cada comparação fica registrada na auditoria (dispositivo, operador, hash do arquivo, atualidade e
contagens, sem dados de cooperados). **Confirmações por dispositivo** mostra, para cada dispositivo
conhecido, a última comparação comprovada. Nada disso libera a sincronização: a lista não decide
quais dispositivos são necessários, e saber que outro computador tem um lançamento não o traz de volta.

#### Devolução dos próprios lançamentos (quarentena)

Quando outro computador ainda guarda lançamentos que este computador perdeu na restauração, o
operador pode pedir as cópias completas. Use **Pedir evidência atualizada** para gerar o pedido; no
outro computador, **Devolver eventos pedidos** grava um arquivo autenticado com as cópias de todos
os lançamentos da geração que ele tem — os próprios e os recebidos de qualquer dispositivo, inclusive
do que pediu — sem alterar nada lá. Se ele tiver duas versões diferentes de um mesmo lançamento, a
devolução é recusada. De volta, **Guardar eventos devolvidos** confere a autenticidade do arquivo e a
impressão digital de cada lançamento, classifica cada um — deste computador ou de outros — como
*recuperado* (faltava aqui), *já existente* ou *mesma numeração com lançamento diferente* e guarda o arquivo sem alteração em
`recovery/quarantine/<sha256>.coopera-data`, dentro da pasta de dados. A classificação fica na
auditoria, sem dados de cooperados; guardar o mesmo arquivo de novo não duplica nada.

Guardar em quarentena **não aplica** nada: cadastros, valores, numeração e a geração
continuam como estavam, e a sincronização continua bloqueada. **Confirmações por dispositivo**
mostra também a cobertura: numeração atual, maior número conhecido, o que está em quarentena, o que
nenhum computador consultado devolveu e cópias de quarentena apagadas ou alteradas. "Nenhuma falta
observada" vale apenas para os computadores consultados.

**Quarentena no backup** (decisão do responsável pelo produto em 4/12/2026). Cada backup leva as
cópias guardadas cujo conteúdo confere com o nome (SHA-256), como `quarantine-<sha256>.coopera-data`,
e as lista no `metadata.json` assinado (`recovery_quarantine`). Cópias danificadas ficam de fora e
são contadas (`skipped_damaged`). Na restauração, antes de trocar o banco, cada cópia é conferida
contra o próprio nome e contra a lista assinada; qualquer diferença recusa a restauração sem
alterar nada. As cópias são recolocadas na pasta da quarentena **só acrescentando**: a igual já
presente fica; um arquivo com o mesmo nome e conteúdo diferente é renomeado para
`.danificada-<id>` e a cópia boa toma o lugar. Nada é apagado. A auditoria da restauração registra
quantas foram recolocadas. Backups antigos, sem a seção, continuam restauráveis; backups novos com
cópias não abrem em versões anteriores do programa (recusam a estrutura, sem alterar nada).

#### Aplicar eventos guardados

**Aplicar eventos guardados** (somente administrador, somente com a base em recuperação) grava na
base os lançamentos guardados em quarentena, **todos ou nenhum**. Antes, recusa se houver cópia
guardada danificada, registro de guarda ilegível ou qualquer divergência (veja "Divergência:
recomeçar em nova geração") e reabre cada arquivo conferindo a autenticidade do par e o SHA-256. Cada dispositivo segue a
própria numeração a partir do que já está aqui; um lançamento só entra se continuar exatamente o
estado atual do registro, e o estado gravado precisa ter o hash declarado no lançamento. Os
lançamentos deste computador voltam ao histórico com a identidade original e a numeração passa a
refletir o último recuperado; os de outros dispositivos entram como recebidos e aplicados. Quando a cópia
restaurada já tinha um conflito aberto, os lançamentos seguintes da mesma origem, e os que se apoiam neles, voltam
para a fila e esperam a decisão, que é tomada depois da liberação. Se algum
não puder entrar (falta um anterior, estado diferente, regra de dados violada), nada é aplicado.
A sincronização **continua bloqueada** depois da aplicação.

Entre dispositivos, a ordem é pela data do lançamento; um lançamento que depende de registro ainda
não aplicado (venda de um comprador, item de uma venda, entrega de uma origem) espera e é tentado de
novo depois. Isso cobre computadores com relógio atrasado. Ensaio entre processos (4/12/2026):
vendas com itens, entradas e baixas de estoque e uma entrega conferida, lançadas em dois
computadores depois do backup, voltam todas e o retrato comercial (totais, quantidades, saldos)
fica idêntico ao do par. Depois da restauração, o primeiro lote enviado repete lançamentos que o
par já tem; o par os descarta sem conflito.

Os lançamentos **deste computador** recuperados voltam como eram antes da perda: o que foi criado
aqui continua local, e este computador segue podendo cancelar a própria venda ou estornar a própria
entrega. O que veio de outro dispositivo continua marcado como recebido e só pode ser cancelado lá.
Ensaio entre processos (4/12/2026): cancelamento de venda e estorno de entrega feitos depois do
backup, sobre registros que o backup já tinha, voltam pela recuperação; depois da liberação, o
computador restaurado cancela a venda e estorna a entrega recuperadas, e o par recebe as mudanças.

#### O que falta para liberar (somente leitura)

**O que falta para liberar?** lista os impedimentos sem alterar nada. Regra de participantes
adotada: todo dispositivo que já teve pareamento estabelecido nesta geração precisa confirmar,
respondendo a um pedido feito **depois** da restauração; só a revogação registrada na auditoria
dispensa um dispositivo. Também bloqueiam: divergências, lançamentos de outros dispositivos que só o
par tem e que não estão aqui nem em quarentena (a retomada não garante reenvio), lacunas sem cópia (contadas a partir do início da
sincronização; os lançamentos anteriores fazem parte do retrato inicial), quarentena danificada ou ainda não
aplicada, registros ilegíveis e registro de restauração ilegível. Uma estação sem nenhum par exigido
só é liberada por declaração do administrador (veja abaixo). Depois de **Aplicar eventos guardados**, cada dispositivo
exigido precisa confirmar de novo, respondendo a um pedido feito **depois** da aplicação. O relatório
não altera nada.

#### Liberar a sincronização

**Liberar sincronização** (somente administrador) só funciona sem nenhum impedimento. Com a base já
travada para escrita, o relatório é recalculado. O operador confirma a lista de dispositivos
exigidos, que precisa coincidir exatamente com a recalculada. A numeração deste computador precisa
estar coerente (contador, histórico e fronteira iguais) e não pode estar abaixo do maior número já
usado. Se tudo conferir, a base volta a aceitar lançamentos e trocas, sem gerar números novos; os
dados da restauração ficam preservados e a liberação é registrada na auditoria com os fatos usados.
Qualquer falha recusa a liberação sem alterar nada.

**Base sem nenhum dispositivo para confirmar** (nunca pareou, ou todos foram revogados com registro):
o único impedimento que pode ser superado é "nenhum dispositivo pareado pode confirmar", e só com uma
declaração escrita do administrador (de 20 a 1000 caracteres) de que nenhum outro aparelho usou a
base. A declaração fica inteira na auditoria da liberação. Todas as outras conferências continuam
valendo e nada é renumerado: se algum aparelho tiver recebido lançamentos perdidos na restauração,
eles podem se perder ou ter a numeração repetida. A tela avisa disso antes de confirmar.

#### Divergência: recomeçar em nova geração

Divergência é haver duas versões diferentes com o mesmo número (mesma origem e mesma sequência).
Decisão do responsável pelo produto (4/12/2026): **a versão desta base prevalece**, a outra fica
guardada e listada para ser relançada à mão, e a sincronização recomeça numa **geração nova**, com
a numeração do zero. Dentro de uma geração nenhum número se repete.

1. **Aplicar eventos guardados** com divergência mostra um aviso e, se o administrador confirmar,
   aplica só o que não diverge; os números divergentes ficam de fora e são registrados na auditoria
   (`excluded_divergent`). A sincronização continua bloqueada. Os dispositivos também podem discordar entre si
   sobre um lançamento que esta base não tem: o aviso diz quantos são e, com a confirmação, nenhuma das versões
   entra. Nos dois casos sai junto o que se apoia numa versão deixada de fora: o que a mesma origem lançou depois
   de um número que ficou vazio, a mudança feita sobre ela em outro dispositivo e o que cita um registro que só
   existia nela. Tudo sai no relatório do recomeço, com o que ainda esperava a decisão de um conflito.
2. **Recomeçar em nova geração** (somente administrador, motivo escrito de 10 a 1000 caracteres,
   nome de um arquivo novo para o relatório). Só funciona com a base em recuperação, com pelo menos
   uma divergência e sem nenhum outro impedimento além das divergências e da quarentena cujos
   números divergentes foram deixados de fora. A numeração deste computador precisa estar coerente.
   Os dois outros casos em que ele é a saída estão na seção seguinte.
3. Numa única transação: a geração antiga é fechada (`DIVERGENCE_ROTATION`), a nova é aberta com
   linha de base no estado atual, contador e fronteira em 0, e os pareamentos ativos da geração
   antiga passam a `SUPERSEDED`. O relatório CSV (separador `;`) lista cada versão descartada com
   origem, sequência, tipo e identificador do registro, operação, data, quem devolveu e o conteúdo.
   A auditoria `SyncGenerationRotation` guarda motivo, contagens e o SHA-256 do relatório, sem os
   conteúdos. Se algo falhar, nada é alterado e o relatório é apagado.
4. **As outras estações não continuam sozinhas.** Pacotes para elas são recusados até que façam
   **readesão** (seção 3.1, "Readesão de estação com dados"), com backup, planilha do que só elas
   tinham e troca dos dados. Esses lançamentos e as versões do relatório devem ser relançados à mão.

O recomeço não pode ser desfeito pela tela.

#### Computador novo e lançamentos que ninguém devolve (27/12/2026, X-01 e X-03)

O mesmo recomeço resolve dois casos em que nenhuma confirmação dos pares destravaria a base:

- **A cópia foi restaurada em outro computador** (`COMPUTADOR_NOVO`). A numeração e as chaves do canal eram do
  antigo, e a identidade daqui não tem contador na geração da cópia. A identidade antiga não é reaproveitada: dois
  computadores ligados repetiriam números. O recomeço fecha a geração com o motivo `RESTARTED_ON_NEW_COMPUTER`, a
  identidade nova e as antigas, e a numeração começa do zero. Os pacotes do computador antigo são de uma geração
  encerrada, e ninguém os aceita. Os postos aderem de novo; como a linhagem vai autenticada no pacote de adesão, o
  posto reconhece a estação principal no computador novo e revoga a identidade antiga dela
  (`COMPUTADOR_SUBSTITUIDO`). Os pares não têm como confirmar antes, então o que um posto tem a mais sai na planilha
  da readesão dele.
- **Faltam lançamentos próprios, todas as estações exigidas já confirmaram e nenhuma os tem.** Os números deles
  podem estar em uso em algum lugar, e só uma numeração nova garante que não se repitam. A auditoria guarda as
  posições (`lost_own_ranges`), e a planilha é dispensada quando nada ficou de fora.

**Um posto num computador novo não recomeça:** viraria outra estação principal. Ele faz a readesão com troca dos
dados, com um pacote preparado para a identidade nova. É a única readesão aceita na mesma geração, e só com uma
identidade que não tenha participado dela. O computador antigo do posto continua aceito até ser revogado na estação
principal.

**O que a estação principal tem.** Todo pacote de adesão leva `held_events`: por geração e origem, a sequência, o
identificador e a situação de cada lançamento que ela guarda (0 não vale lá, 1 aplicado ou decidido, 2 à espera de
decisão). Fronteira e comprovante não bastam: a estação principal pode ter voltado a uma cópia mais antiga e usado o
mesmo número em outro lançamento. A planilha lista o que falta nela, o que tem outro conteúdo com o mesmo número, o
que não está valendo lá e o que ainda espera decisão (este, para não ser lançado de novo). Saem ainda os recebidos
que não chegaram a valer aqui e que ela não tem mais, e os registros que o retrato dela não tem (vieram num retrato
ou numa geração anterior, sem lançamento na atual). Um posto que toma o lugar da estação principal perdida tem os
registros, recebidos num retrato, e não os lançamentos anteriores: por isso cada adesão guarda, na auditoria, a
lista que a estação principal informou (`hub_knowledge`, compactada e fora da tela), e ela vale para tudo o que
houve até ali. **Limites conhecidos:** (1) se a adesão foi feita na 0.10.1 ou antes, não há lista, e o pacote
informa só até que número o retrato ia (`snapshot_frontiers`): uma mudança recusada, ou perdida e com o número
reaproveitado, pode não sair, e um registro de geração anterior pode sair à toa; (2) uma mudança que o posto só
recebeu num retrato, perdida numa segunda troca com cópia mais velha, não aparece se o mesmo registro já foi mudado
mais vezes na estação principal. Nos dois casos, a versão perdida está no backup conferido. Sem a lista (pacote de
versão anterior), só a readesão da geração encerrada continua possível.

**Na mesma geração, o que não está na estação principal sai do histórico do posto** (`_clear_generation_state`), com a
mesma justificativa da troca dos dados: já está no backup conferido e na planilha. Se ficasse, seria devolvido na
próxima recuperação dela, em dobro com o que foi relançado à mão, e um número reaproveitado pareceria adulteração
(`EQUIVOCATION_DETECTED`).

**Quem autoriza a troca da estação principal** é o pacote autenticado pelo código, do mesmo conjunto de dados, de uma
geração que o posto ainda não conhece e com um ancestral em comum. Com isso valem: a estação principal num computador
novo; a volta ao computador de antes (o que a revogou no posto foi só a troca, `COMPUTADOR_SUBSTITUIDO`); a segunda
restauração da mesma cópia, quando ela nem conhece a geração do posto; e o posto que tomou o lugar da principal
perdida. A prévia avisa que a estação principal mudou, e as outras identidades dela são revogadas. A que foi revogada
por uma pessoa continua recusada, e um pacote de geração que o posto já deixou também.

**Identidade nova** (`renew_rejoin_identity`). Só na base restaurada de um posto, sem numeração desta identidade. O
arquivo `device_id` anterior fica guardado ao lado, e a troca vai para a auditoria (`IDENTITY_RENEWED_FOR_REJOIN`).

#### Lançamento recusado na recuperação (27/12/2026, X-02)

Um lançamento de outra estação que viola uma regra desta base (CPF repetido, por exemplo) é recusado sozinho, com o
mesmo registro da troca comum: fica nos recebidos como `REJECTED`, com o motivo, e a fila da origem anda. A recusa só
acontece quando nada mais avança. O que depende dele espera uma decisão nas pendências. Um lançamento próprio que não
entra continua parando tudo.

A ordem é a da data, mas a data não diz qual de dois cadastros repetidos valia aqui: valia o que chegou primeiro. Os
lançamentos próprios dizem, porque entraram, com tudo em que se apoiam (`supports_of`). Se um desses não entra, o
programa espera os outros, que podem abrir caminho; se nada mais anda, procura o lançamento que passou na frente e
impede (uma criação ou uma mudança), e refaz tudo com ele por último. Sem lançamento próprio por cima, não há como
saber, e fica o mais antigo: o outro aparece como recusado.
