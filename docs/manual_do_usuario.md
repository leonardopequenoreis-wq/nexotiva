# Manual do usuário — Nexotiva

Este manual explica, em linguagem simples, como usar o sistema no dia a dia de uma cooperativa ou associação rural. Para atualizar uma instalação que já existe, use o [Roteiro de atualização](atualizacao.md).

O sistema funciona **sem internet**. Os dados ficam no próprio computador. Por isso a **cópia de segurança** (seção 8) é a tarefa mais importante de todas.

---

## 1. Primeiro uso

Na primeira vez que o sistema abre, ele pergunta **Deseja inicializar a base de dados da Nexotiva agora?** Clique em **Sim**: o sistema prepara o lugar onde os dados vão ficar. Quem clica em **Não** fecha o programa sem criar nada, e a pergunta volta na próxima abertura.

Depois aparece a tela **Configuração Inicial**. Ela grava o nome da cooperativa e cria o primeiro operador, que será o **Administrador**.

1. Em **Nome da Cooperativa**, escreva o nome que deve aparecer no topo das telas e nos relatórios. **Cidade e UF** podem ficar para depois.
2. Em **Nome Completo do Responsável**, escreva o nome de quem vai cuidar do sistema.
3. Em **Nome de Usuário (Login)**, escolha um nome curto, sem espaços, por exemplo `maria.santos`.
4. Escolha uma **Senha de Acesso** com **pelo menos 10 caracteres** e repita-a em **Confirmar Senha**. Uma frase fácil de lembrar funciona bem, por exemplo `acai bom da varzea`.
5. Clique em **Criar Administrador e Iniciar**. O sistema já abre com o Administrador conectado.

Guarde a senha do Administrador em lugar seguro. Sem ela não é possível cadastrar outros operadores nem restaurar cópias.

## 2. Entrar no sistema

Na tela **Acesso ao Sistema**, preencha **Nome de Usuário** e **Senha** e clique em **Acessar Sistema**.

- Depois de **5 tentativas erradas** em um minuto, o acesso fica bloqueado por **até 1 minuto**. Espere e tente de novo com calma.
- Quem recebe uma senha temporária do Administrador vê a tela **Alteração Obrigatória de Senha** no primeiro acesso. A senha temporária digitada no acesso já vale: basta escolher uma senha pessoal de pelo menos 10 caracteres e clique em **Gravar Nova Senha**.

## 3. Perfis de acesso

Cada operador tem um perfil, e o menu lateral mostra só o que o perfil permite usar.

| Perfil | Menus que aparecem |
|---|---|
| Administrador | Painel Inicial, Cooperados, Produção, Recebimentos, Análise Gerencial, Planejamento, Financeiro, Vendas, Estoque, Custos de Produção, Indicadores, Relatórios, Sincronização, Cópias de Segurança, Auditoria, Operadores |
| Gestor / Diretoria | Painel Inicial, Cooperados, Produção, Recebimentos, Análise Gerencial, Planejamento, Financeiro, Vendas, Estoque, Custos de Produção, Indicadores, Relatórios, Sincronização, Auditoria |
| Financeiro | Painel Inicial, Cooperados, Produção, Análise Gerencial, Planejamento, Financeiro, Vendas, Estoque, Custos de Produção, Indicadores, Relatórios |
| Técnico de Campo | Cooperados, Produção, Recebimentos, Estoque |
| Consulta / Fiscal | Painel Inicial, Cooperados, Produção, Análise Gerencial, Planejamento, Financeiro, Vendas, Estoque, Custos de Produção, Indicadores, Relatórios, Auditoria |

O perfil **Consulta / Fiscal** só olha: vê as telas, mas não grava nada. Quando um botão aparece apagado, pare o mouse sobre ele: a dica explica o motivo. Nesse perfil, o CPF aparece só em parte (`***.456.789-**`), e a busca por CPF precisa do número completo.

---

## 4. As telas, uma a uma

**Quem é quem nas listas.** O cooperado aparece com o nome, a comunidade e o código interno, quando existem. Se duas pessoas ficariam iguais na lista, o programa acrescenta parte do CPF (só para quem pode vê-lo) ou uma referência curta. Nas telas de recebimento e de liberação ninguém vem escolhido: selecione a pessoa.

**Como digitar números e datas.** Use a vírgula para os decimais e o ponto para o milhar: `1.234,56`. Valores em reais têm até 2 casas e quantidades, até 3. Um ponto seguido de três algarismos é milhar: `1.500` quer dizer mil e quinhentos. A data pode ser escrita `05/11/2026`, `5/11/26` ou `05112026`. O que o sistema não entende ele recusa e explica; nunca troca por outro valor.

**Se aparecer um aviso ao salvar.** "Gravado" quer dizer que o registro já está guardado e só a tela não atualizou: não registre de novo. "Não foi gravado" quer dizer que nada mudou. Um traço (**—**) no lugar de um número quer dizer que o sistema não conseguiu ler aquele dado: não é zero.

### Painel Inicial

É o resumo do dia: caixa, vendas, produção e avisos. Quando a última cópia de segurança passa de 7 dias, aparece o botão **Backup Rápido**. Os atalhos **+ Novo Cooperado** e **+ Novo Lançamento** levam direto aos cadastros mais usados.

### Cooperados

Lista de sócios e produtores.

- **+ Novo Cooperado** abre a **Ficha do Cooperado**. Só o **Nome Completo** é obrigatório. CPF, telefone, comunidade e endereço ajudam a encontrar a pessoa depois. Se já houver alguém com o mesmo nome, a tela mostra quem é e pergunta: escolha **É outra pessoa** para cadastrar assim mesmo, ou **Voltar**.
- **Editar** altera a ficha. **Ativar / Inativar** tira o cooperado das listas sem apagar o histórico dele. Antes de inativar, o programa avisa se ele ainda tem produto guardado ou sem preço fixado, entrega por conferir, contribuição por cobrar ou dinheiro em aberto, e pede a confirmação. Cada **código interno** é de uma pessoa só.
- **Conta Individual** mostra as entregas aceitas do cooperado, inclusive o que já foi liberado para venda, e o saldo financeiro a pagar ou a receber.

### Produção

Anota a colheita de cada cooperado, para os relatórios e indicadores.

- **+ Registrar Colheita** pede o cooperado, o produto, a data e a quantidade. A unidade (kg, lata, saca) vem do cadastro do produto. Use **vírgula** nos decimais, por exemplo `45,500`.
- **Catálogo de Produtos** cadastra os produtos e as unidades usadas pela cooperativa.
- **Corrigir** e **Anular** consertam a colheita selecionada e pedem o motivo. A anulada sai dos totais e dos relatórios, mas continua guardada, e a **Auditoria** mostra o valor anterior.
- A colheita **não entra no estoque**. Quando o produto chegar ao armazém, selecione a colheita na tabela e clique em **Registrar entrega**, ali mesmo na Produção: o sistema abre Recebimentos com o cooperado, o produto, a data e a origem já preenchidos. Falta só pesar. Se a origem da colheita ainda não estiver cadastrada para esse cooperado, o campo fica em branco com um aviso: escolha uma da lista ou use **Nova origem**. Depois siga a seção 5.

### Recebimentos

Controla o produto que chega para a cooperativa guardar, conferir ou vender.

- Se o cooperado já tem entrega do mesmo produto no mesmo dia, o sistema pergunta antes de gravar outra. Registrar duas vezes a mesma entrega cria no estoque um produto que não existe.
- A aba **Entregas** tem **Registrar entrega**, **Conferir**, **Corrigir**, **Recusar** e **Estornar**. Os campos com asterisco (*) são obrigatórios. Se o cooperado ainda não tem origem, use **Nova origem**.
- Uma entrega recusada ou estornada sai da lista **A conferir**. Para consertar e enviar de novo, escolha **Todos os recebimentos** no filtro, selecione a entrega e clique em **Corrigir**.
- A aba **Coleta & Expedição** cuida dos pontos de coleta e do transporte.
- A aba **Qualidade** guarda os laudos. O laudo **Reprovado** pede a entrega: enquanto ele valer, o produto daquele cooperado não pode ser liberado nem ter o preço fixado. Para liberar, há três saídas: estornar a entrega, se o produto voltou para o cooperado; mudar o veredito; ou registrar outro laudo da mesma entrega. Se a entrega for estornada e depois consertada com **Corrigir**, o laudo continua valendo para a que ficou no lugar; numa entrega registrada de novo, não. Vale sempre o laudo mais novo de cada entrega. Uma entrega que ainda está a conferir não trava as outras. O laudo não desfaz a liberação nem o preço que já existiam: a tela avisa quando há algum. Para o produto da própria cooperativa, escolha **Produto da cooperativa, sem entrega**: esse laudo não bloqueia nada. O laudo fica só no computador em que foi feito.
- A aba **Posição em custódia** mostra quanto de cada produto está guardado e de quem é. O que já foi liberado para venda sai desse número; pare o mouse sobre o saldo para ver quanto foi aceito e quanto foi liberado. Se aparecer o aviso **Confira a custódia**, a soma dos cooperados não bate com o estoque: veja as liberações em **Estoque → Custódia**. Quem usa mais de um computador deve liberar e estornar sempre no mesmo: a autorização de liberação não vai para os outros, e o limite por cooperado não a enxerga lá.
- **Estornar** devolve a entrega inteira. Se parte dela já foi liberada para venda, o sistema pede para revogar a liberação antes, em **Estoque → Custódia**. Se a entrega tem preço fixado com pagamento em aberto, cancele antes o título em **Financeiro → Títulos**. Se a liberação foi feita em outra estação, revogue-a lá e sincronize antes de estornar aqui.

### Análise Gerencial

Gráficos e tabelas do período escolhido, com comparação com o ano anterior. Mudou as datas? Clique em **Atualizar análise**. **Exportar análise** gera uma planilha.

### Planejamento

Simula cenários de preço e quantidade. **Calcular cenário** mostra o resultado, e **Guardar cenário para comparar** permite pôr dois cenários lado a lado.

### Financeiro

Entradas e saídas de dinheiro.

- **+ Novo Lançamento** registra uma movimentação: tipo (entrada ou saída), data, valor, categoria e descrição.
- **Vincular Cooperado** liga um lançamento a um cooperado.
- **Corrigir** e **Anular** consertam o lançamento selecionado e pedem o motivo. O anulado sai do caixa e dos relatórios, mas continua guardado, e a **Auditoria** mostra o valor anterior. Se o lançamento veio de uma venda, de um título ou de um custo, ou já foi conferido com o banco, a tela diz onde corrigir.
- O cartão **Resultado do Período** é a conta das entradas menos as saídas daquele período. Ele não mostra quanto dinheiro há no caixa: um mês pode sair negativo com dinheiro guardado de antes.
- Se um pagamento ou uma saída deixar o caixa negativo, o Nexotiva mostra quanto há, quanto sai e quanto fica. **Voltar** mantém o que você digitou; **Pagar Assim Mesmo** (na baixa) ou **Registrar Assim Mesmo** (no lançamento) segue. A conta usa só o que está lançado: se o aviso aparecer com dinheiro no caixa, falta lançar uma entrada ou o saldo inicial. Com data passada, a conta vai da data do pagamento até hoje.
- As abas são **Fluxo de Caixa**, **Títulos** (contas a pagar e a receber), **Contribuição** e **Conciliação** (comparar com o extrato do banco).
- Num título com várias parcelas, elas vencem **todo mês, no mesmo dia**; se o mês for mais curto, no último dia dele. Para outro prazo, escolha **A cada tantos dias** em **Vencem** e informe o **Intervalo**.
- Os quadros do topo somam o período inteiro. Os filtros **Tipo** e **Vínculo** mudam só a lista. Em **Títulos** é igual: só o **Horizonte** muda os quadros.
- O filtro de ano do **Fluxo de Caixa** e o de **Produção** começam no ano do registro mais antigo.
- Em **Títulos**, o que está em aberto aparece sempre, de qualquer ano. Os títulos quitados ou cancelados em anos anteriores só aparecem com **Todo o histórico** em **Período**.

Para conferir o caixa com o banco, na aba **Conciliação**:

1. Baixe o extrato no site do banco, de preferência em **OFX**. Se for **CSV**, a primeira linha precisa ter os nomes das colunas, e tem de haver pelo menos **Data** e **Valor**, ou **Data**, **Crédito** e **Débito**. Com a coluna **Valor**, a saída aparece com valor negativo ou com uma coluna **Tipo** (C ou D). Se o arquivo não diz o que é entrada e o que é saída, o programa pergunta antes de importar: na dúvida, responda **Não** e baixe o extrato em OFX. Linhas de saldo e de total são puladas.
2. Clique em **Importar Extrato (OFX/CSV)** e escolha o arquivo. Os lançamentos aparecem como **Pendentes**. Se o programa disser que o arquivo está incompleto ou tem aspas abertas, baixe o extrato de novo. Se a cooperativa tem mais de uma conta, prefira o **OFX**: ele informa a conta, e o CSV não. Dois lançamentos iguais de contas diferentes em CSV são tratados como repetidos.
3. Selecione uma linha e clique em **Conciliar**. O sistema sugere os lançamentos do caixa e as baixas de títulos com o mesmo valor e até 3 dias de diferença. Escolha o certo e clique em **Conciliar**. A baixa que não passou pelo caixa, como a contribuição descontada no acerto, não aparece: se o dinheiro saiu ou entrou na conta, registre-o antes no **Fluxo de Caixa**.
4. Se não houver sugestão, faça antes o lançamento no **Fluxo de Caixa** ou a baixa em **Títulos** e tente de novo. **Ignorar** serve para o que não é da cooperativa e pede o motivo.
5. A conciliação é de um para um, com o mesmo valor. Se o banco juntou vários recebimentos num depósito só, ou descontou uma tarifa, não há como ligar as linhas: confira a soma à mão, use **Ignorar** e escreva no motivo quais lançamentos formam aquele valor. A tarifa entra como uma saída no **Fluxo de Caixa**.
6. Para rever o que já foi feito, troque a **Situação** para **Conciliados**. Se ligou a linha errada, use **Desvincular**.

### Vendas

Vendas da cooperativa e os recebimentos de cada venda.

A lista e os quadros do topo começam no **ano atual**. Se houver vendas mais antigas, uma linha acima da lista diz quantas são e quantas ainda têm valor a receber ou pagamento a conferir. Para vê-las, escolha **Todo o histórico** em **Período**.

- **+ Nova Venda** pede o comprador, a data, os itens e o **Status de Pagamento**:
  - **Aguardando Pagamento**: a venda fica em aberto até o dinheiro chegar.
  - **Pago Integralmente**: o sistema já grava uma baixa do total em **Baixas**. Essa baixa não entra no caixa sozinha: se o dinheiro entrou, faça também o lançamento no **Financeiro**.
  - **Entregar depois, em partes**: marque se o produto ainda não saiu, ou se você quer registrar o que o comprador aceitou. O estoque só baixa em cada entrega registrada em **Entregas**. É com o aceite que o sistema calcula a contribuição do cooperado sobre a venda da cooperativa: antes da primeira entrega, informe em **Entregas** de qual cooperado vem o produto. É também a venda que se vincula a um contrato. Até cada entrega, o produto continua no saldo do **Estoque**; se o que já foi vendido passar do que há, o sistema avisa antes de gravar. A venda que baixa o estoque na hora não gera contribuição e não aceita origem: se há produto de cooperado liberado e uma contribuição em vigor, o programa avisa antes de gravar.
- **Pagamento** registra um recebimento total ou parcial de uma venda em aberto. Para quem tem acesso ao Financeiro, a opção **Lançar entrada automaticamente no Financeiro** já vem marcada.
- **Baixas** mostra todos os recebimentos da venda. É ali que um recebimento lançado por engano é **estornado**.
- **Entregas** registra entregas parciais, o aceite do comprador e devoluções. Registre o aceite antes da devolução: a parte recusada volta ao estoque em **Destino da Recusa**. A devolução depois do aceite também reduz a contribuição do cooperado, na proporção devolvida; o valor da venda não muda. A data da devolução não pode ser anterior à da entrega do que está voltando. Se a contribuição já foi cobrada ou retida, a devolução só entra depois de desfazer a cobrança em **Financeiro → Títulos**. Se outra estação já entregou parte da venda, a tela diz quanto, e essa parte sai do **Pendente**. A entrega em si só aparece na estação que a registrou, e é lá que se registra a devolução dela. Se o que a outra estação entregou se perdeu e o comprador ainda precisa receber, um Gestor ou Administrador pode entregar de novo, com motivo: o produto sai do estoque outra vez, e nunca passa do que foi vendido.
  - No **Resumo por Item**, **Aceito** é o que ficou com o comprador; sem aceite registrado, vale a quantidade entregue. Do estoque sai tudo o que foi levado, aceito e recusado. Por isso a saída no estoque pode ser maior que o **Aceito** até a parte recusada voltar pelo **Destino da Recusa**.
  - **Origem do Produto** diz de qual cooperado veio o que foi vendido, e é sobre isso que a contribuição é calculada. O sistema só aceita os quilos que o cooperado liberou e que ainda não são origem de outra venda: a lista de provas mostra quanto sobra de cada liberação. Informe antes da primeira entrega. Se faltar origem e houver política de contribuição valendo, a primeira entrega mostra a quantidade sem origem e oferece **Informar a Origem**. **Entregar Sem Origem** serve para o produto que é da própria cooperativa: sobre ele não haverá contribuição, e a origem não poderá ser informada depois. Item vendido por R$ 0,00 não aceita origem, porque a contribuição é um percentual do preço: se foi doação, entregue sem origem; se faltou o preço, cancele a venda e registre outra.
  - Se a origem foi informada por engano, selecione-a e clique em **Retirar Origem**, com o motivo. O que o comprador já aceitou continua valendo. Depois da primeira entrega, só Gestor ou Administrador pode retirar, e não dá mais para informar outra.
  - **Desfazer Aceite** é só para Gestor ou Administrador e pede o motivo. O contrato deixa de contar a entrega, e a contribuição que nasceu dela é cancelada. O estoque não muda, porque o produto continua com o comprador. Depois, registre o aceite certo ou cancele a venda. Se a contribuição já foi cobrada ou retida, desfaça antes a cobrança em **Financeiro → Títulos**. A soma dos aceites de um item nunca passa do que foi vendido: se outra entrega já repôs a parte recusada, acerte primeiro o aceite dela.
- **Cancelar Venda** devolve ao estoque o que ainda está com o comprador; o que já voltou por devolução ou recusa não entra de novo. Se a venda já tem recebimento registrado (inclusive a baixa do total de uma venda **Pago Integralmente**), o cancelamento fica bloqueado: peça a um Gestor ou Administrador para estornar as baixas em **Baixas** e depois cancele. Depois que o comprador aceita uma entrega que conta em contrato ou gerou contribuição, é preciso primeiro **Desfazer Aceite**, em **Entregas**. Se outra estação já entregou parte da venda, registre lá a devolução e sincronize antes de cancelar. Se essa parte se perdeu ou não vai voltar, um Gestor ou Administrador pode cancelar com motivo: ela não volta ao estoque, e o motivo fica na auditoria.
  - Se o produto passou por uma **Contagem Física** depois da saída, o programa avisa antes de cancelar. A contagem pode ter encontrado no armazém um produto que nunca saiu, e o cancelamento o somaria de novo. Cancele e, em seguida, conte o produto outra vez com a data de hoje.
- Quando a coluna de pagamento mostra **Conferir** em vermelho, pare o mouse sobre ela para ver o motivo, por exemplo "Recebido a mais" ou "Venda cancelada com recebimento registrado". Resolva em **Baixas**.
- Se aparecer "Baixa estornada mais de uma vez" (a mesma baixa estornada em duas estações, com saída no caixa nas duas), um Gestor ou Administrador seleciona a baixa em **Baixas** e usa **Compensar estorno duplicado**, informando o motivo. O sistema lança no caixa uma entrada "Compensação de estorno duplicado" de mesmo valor, e o caixa fica com uma saída só. Faça a compensação em uma estação só.
- **Compradores** abre a lista de compradores, para cadastrar, corrigir os dados, inativar ou reativar. O inativo deixa de aparecer em novas vendas, e o histórico dele continua guardado.
- Na aba **Contratos & Oferta**, a **Entrega Manual** cumpre o contrato sem uma venda do sistema, e a tela mostra essa parte como **informado à mão**. A oferta de um cooperado para um contrato só pode ser de um produto que está nele.
- Na aba **Contratos & Oferta**, o **Balanço de Oferta** mostra se há produto para cumprir os contratos: **No Armazém** mais **A Chegar** (o que os cooperados prometeram e ainda não entregaram, inclusive com atraso de até 30 dias) menos **Falta Entregar** (dos contratos e das vendas marcadas com **Entregar depois, em partes**). Saldo negativo, em vermelho, é o que falta. Depois de vender para um contrato, registre a entrega nele: até lá, a quantidade vendida aparece em falta. O produto em **Reservas** não é descontado.

### Estoque

Saldo de cada produto.

- **Entradas** soma o que chegou ao armazém e **Saídas**, o que saiu. A liberação de custódia não entra nessas contas: o produto só muda de dono, sem sair do armazém.
- **Com saldo disponível** conta os produtos que podem ser vendidos agora: o que é da cooperativa e não está reservado.
- **Estoque baixo ou zerado** conta os produtos com até 10 (quilos, latas, sacas...) livres para vender, inclusive os que estão só em custódia ou todos reservados. O aviso **Estoque baixo** do Painel Inicial usa a mesma conta. Produto que nunca teve entrada não aparece.
- **Contagem Física** confere o saldo com o que existe de fato no armazém. Se a contagem foi feita em outro dia, escolha essa data: o sistema compara com o saldo daquele dia e aplica só a diferença. Antes de gravar, ele mostra o que vai mudar em cada produto: confira se não sobrou ou faltou um algarismo. Lance as contagens na ordem em que foram feitas: a antiga é recusada quando já há outra, mais nova, do mesmo produto, para a mesma falta não ser descontada duas vezes. Se o produto tem movimentação com a data de amanhã que já está no que foi contado, lance a contagem com essa data; se ela ainda vai acontecer, conte de novo nesse dia.
- Uma venda, perda ou entrega com **data antiga** só é aceita se havia produto naquele dia e em todos os dias seguintes. Se faltou registrar uma entrada, registre-a primeiro, com a data em que ela aconteceu.
- **+ Apontar Perda / Ajuste** registra perdas e acertos, com a data em que aconteceram. Escolha primeiro o **tipo de operação**: nenhum vem marcado.
  - **Começando a usar o programa?** Lance o que já havia no armazém como **Ajuste de Estoque (Entrada / Sobra)**, com data anterior à primeira venda que você for registrar.
  - Produto estragado é **Perda**. O **Ajuste (Saída / Falta)** corrige a quantidade que chegou; com ele, o custo se divide pelo que restou.
- A aba **Entradas e saídas** mostra cada movimento: **+** é entrada e **-** é saída.
- As abas **Custódia** e **Reservas** mostram o produto de terceiros guardado e o produto reservado. A reserva com prazo vale até o fim daquele dia; depois ela aparece como **Expirada** e o estoque fica livre de novo. Na entrega de uma venda só aparecem as reservas do mesmo comprador ou sem comprador definido.
- Na aba **Custódia**, **+ Autorizar Liberação** passa o produto guardado em nome do cooperado para o estoque da cooperativa, que pode ser vendido. Se já houver preço fixado com pagamento em aberto, a liberação só pode ser revogada depois de cancelar o título em **Financeiro → Títulos**. A liberação que já é origem de uma venda também não pode ser revogada: retire antes a origem em **Vendas → Entregas → Origem do Produto**. A data da liberação não pode ser anterior à entrega: vale o que o próprio cooperado já tinha guardado naquele dia, e o produto dos outros não conta.
- **Fixar Preço** registra o preço do produto liberado e cria o valor a pagar ao cooperado em **Financeiro**. A lista mostra, de cada liberação, a quantidade **Liberada**, a **Já fixada** e a que falta (**A fixar**). A janela sugere o que falta, e o botão fica apagado quando não falta nada; pare o mouse sobre ele para ver o motivo. Com o laudo de qualidade reprovado, a coluna mostra **Reprovado**. Com mais de uma estação, só a Sede fixa preço: ela lista também as liberações feitas nos postos, com a situação **Outra estação**. No posto o botão fica apagado. Antes de fixar o preço de uma liberação feita num posto, confirme com ele que o produto não foi reprovado e ainda não tem preço: os laudos e os preços antigos de lá não aparecem na Sede. Antes de revogar uma liberação num posto, confira na Sede se ela já tem preço fixado; se ela for revogada e feita de novo, o preço continua valendo. A Sede sabe de quem é o produto mesmo que dois cooperados tenham o mesmo nome. Só nas liberações feitas por uma versão anterior do programa, com nome repetido, a tela pede para escolher. A entrega em conciliação, ou com mais de uma correção valendo, só pode ter o preço fixado depois de resolvida.
- Produto inativo que ainda tem saldo continua na lista, marcado como inativo.

### Custos de Produção

**+ Lançar Custo** registra os gastos (insumos, mão de obra, transporte). Esses valores alimentam os **Indicadores**. Os quadros de valor, no topo, somam todo o histórico, mesmo com filtro; **Lançamentos** conta só o que está na lista.

**Corrigir** e **Anular** consertam o custo selecionado e pedem o motivo. O anulado sai das contas, mas continua guardado, e a **Auditoria** mostra o valor anterior.

### Indicadores

Mostra receita, custo total, margem bruta e ponto de equilíbrio, também por produto, calculados a partir de vendas e custos de todo o histórico.

- A **margem** desconta só o **Custo do Vendido**. Exemplo: chegaram 100 kg com custo de R$ 500 e foram vendidos 40 kg por R$ 320. O custo do vendido é R$ 200, a margem é R$ 120, e os outros R$ 300 aparecem em **Custo Total** como "ainda não vendido".
- O custo acompanha o produto até o mês da venda. O que foi colhido em janeiro e vendido em fevereiro é descontado em fevereiro. A conta é feita mês a mês, pela média do custo por unidade, e a soma dos meses é igual ao histórico inteiro.
- A quantidade disponível é a colhida ou a que chegou ao armazém, a maior das duas. O estoque inicial, lançado como ajuste de entrada, conta. Se um produto tem registros em unidades diferentes, não há como separar: a margem desconta o custo inteiro do período, e a tela avisa. Os custos indiretos são descontados por inteiro.
- Lance o custo no mês da venda ou antes. Um custo lançado depois de vender tudo fica em "ainda não vendido", e a tela avisa: se for da próxima safra, está certo; se não for, corrija a data dele em **Custos de Produção**.
- O que se perdeu e o que foi devolvido pelo comprador não mudam a margem sozinhos: a perda continua em "ainda não vendido", e a venda devolvida continua com a receita e o custo dela. O produto que voltou pode ser vendido de novo, sem custo novo.
- O **Ponto de Equilíbrio** usa o custo inteiro, vendido ou não. Por isso a margem pode ser positiva antes de a venda chegar a ele.
- No **Ponto de Equilíbrio**, conta como custo fixo a categoria **Custo Indireto** e todo custo lançado com alocação **Proporcional (Rateio)**, qualquer que seja a categoria. O resto conta como variável.

Para um mês ou um ano, use o boletim econômico em **Relatórios**. "Sem venda" ou "Sem colheita" quer dizer que falta esse registro para fazer a conta. **Atualizar** recalcula.

### Relatórios

Primeiro escolha o período no topo. Depois use um dos cartões:

- relatório financeiro, de produção e boletim econômico, em PDF ou em planilha;
- **extrato individual do cooperado**, em PDF, com as colheitas, as entregas, o que foi liberado, o que segue em custódia e a posição no último dia do período. Se um título foi cancelado depois desse dia, ele fica fora da soma, e uma linha avisa;
- prestação de contas das contribuições;
- bases para pesquisa **pseudonimizadas**, sem nome nem CPF (LGPD).

Se o arquivo que você quer trocar estiver aberto no Excel ou no leitor de PDF, o sistema avisa. Feche o arquivo e tente de novo, ou salve com outro nome.

A aba **Documentos & Pendências** guarda documentos da cooperativa e marca os vencidos. Há um filtro que mostra só pendências e vencimentos. Cada perfil altera só os documentos dos registros com que trabalha: o **Financeiro** cuida dos da cooperativa e das vendas, e os de cooperados ficam com o **Administrador** e o **Gestor / Diretoria**.

### Sincronização

Só é usada quando há mais de um computador, as **estações**. As estações trocam arquivos `.coopera-data` por pendrive. Os passos de ativação estão no [Roteiro de atualização](atualizacao.md), etapa 6. No uso diário:

- **Exportar Pacote** grava as novidades desta estação num arquivo. Na estação principal (a Sede), o arquivo leva também o que ela recebeu das outras estações. Se nem tudo couber, a tela diz quantos lançamentos faltam: importe o comprovante da outra estação e exporte de novo.
- **Importar Pacote** lê o arquivo de outra estação e grava um comprovante, para devolver a ela.
- Para um lançamento de um posto chegar a outro, o caminho é sempre pela Sede: o posto exporta, a Sede importa e depois exporta para o outro posto.
- **Preparar adesão de estação** só funciona na Sede. Se ela tiver lançamentos que ficam só nela (títulos, reservas, preços fixados e outros), a tela lista quais são antes de continuar: a estação nova não vai vê-los. Continue lançando esses módulos sempre na mesma estação. Se a Sede se perdeu, revogue o dispositivo dela em **Sincronização**: a estação em que você fez isso passa a preparar adesões e a fixar preços. Ela não conhece os preços que a Sede perdida já tinha fixado: confira os documentos antes de fixar de novo.
- **Conflitos em aberto** lista o que duas estações mudaram ao mesmo tempo. Escolha **Manter Estado Local** ou **Aceitar Estado Remoto**. Resolva de preferência na Sede, antes de exportar: a decisão dela vale para todas, e o conflito aberto num posto se fecha sozinho quando o próximo pacote da Sede é importado. Se um posto decidir diferente da Sede sobre as mesmas mudanças, vale a da Sede. Se o posto mudar o registro depois disso, a Sede é perguntada de novo. Quando um dos lados excluiu o registro, a tela mostra **REGISTRO EXCLUÍDO**: escolher esse lado apaga o registro.

### Cópias de Segurança

Veja a seção 8.

### Auditoria

Lista tudo o que foi criado, alterado ou inativado, com quem fez e quando. **Filtrar** procura por período ou por operador. **Ver Detalhes do Evento** mostra o antes e o depois; de CPF, telefone, endereço e outros dados pessoais aparece só que mudaram. Uma tentativa de entrada com nome que não existe mostra só as primeiras letras digitadas. **Exportar CSV** e **Exportar Excel (XLSX)** geram planilhas.

**Conferir Números** refaz as contas de vendas, caixa, títulos, preços fixados, pesagem, aceites e devoluções, entregas de uma venda em mais de uma estação, origem do produto vendido, contribuições, estoque, custódia e ligações entre registros a partir dos dados gravados e mostra o que não fecha. Só o Administrador e o Gestor usam, e nada é alterado. Use antes de uma assembleia, de um fechamento e depois de atualizar uma versão antiga: o [roteiro de atualização](atualizacao.md) diz o que fazer com cada ponto.

### Operadores

Só o Administrador vê esta tela.

- **+ Novo Operador** cadastra uma pessoa com o perfil adequado (seção 3).
- **Redefinir Senha**: o Administrador digita uma senha temporária (pelo menos 10 caracteres) e a entrega à pessoa, que troca essa senha no primeiro acesso.
- **Inativar / Ativar** bloqueia quem saiu da cooperativa, sem apagar o histórico dessa pessoa.

---

## 5. Do recebimento à venda

O produto só pode ser vendido depois de entrar no estoque da cooperativa. O caminho é este:

1. **Recebimentos → Registrar entrega**: escolha o cooperado, a origem e o produto, informe o peso e clique em **Registrar para conferência**.
2. Selecione a entrega na lista **A conferir** e clique em **Conferir**. A quantidade aceita fica **em custódia**, guardada em nome do cooperado.
3. **Estoque → Custódia → + Autorizar Liberação**: informe quanto passa para a cooperativa e o documento que autoriza (por exemplo, o termo assinado com o cooperado).
4. **Vendas → + Nova Venda**: agora o produto aparece como disponível.

O **+ Registrar Colheita** (em Produção) só anota a colheita para os relatórios e indicadores. Ele não coloca produto no estoque. Para não digitar tudo de novo, selecione a colheita em Produção e clique em **Registrar entrega**: o passo 1 abre já preenchido (a origem fica em branco quando ainda não está cadastrada).

## 6. Rotina sugerida

| Quando | O que fazer |
|---|---|
| Todo dia de entrega | Registrar a produção ou o recebimento de cada cooperado |
| A cada venda | Registrar a venda e, quando o dinheiro chegar, o **Pagamento** |
| Toda semana | Fazer uma cópia de segurança num **pendrive** e guardá-lo fora do computador |
| Todo mês | Conferir o caixa com o extrato do banco (aba **Conciliação**) e tirar os relatórios do mês |
| Na assembleia | Extrato individual de cada cooperado e prestação de contas |

## 7. Dúvidas comuns

- **Errei um valor.** Conforme a tela, use **Editar**, **Corrigir**, **Anular** ou **Estornar**. Nada some de verdade: a correção fica registrada na **Auditoria**. Se outra pessoa mudou o mesmo custo, lançamento ou colheita enquanto a sua lista estava aberta, o programa avisa, não grava e mostra o valor atual: confira e, se ainda for preciso, corrija de novo. Os cadastros de cooperados, produtos, compradores e operadores e os dados da cooperativa seguem a mesma regra.
- **A venda diz "Estoque insuficiente".** O produto ainda não foi liberado para a cooperativa. A mensagem mostra quanto há em custódia; siga a seção 5.
- **O botão está apagado.** Pare o mouse sobre ele: a dica diz o que falta, por exemplo selecionar uma linha da tabela ou um perfil com permissão.
- **Esqueci minha senha.** Peça ao Administrador que use **Redefinir Senha** na tela **Operadores**.
- **O Administrador esqueceu a senha.** Não há como recuperar sem uma cópia de segurança e a senha dela. Por isso, mantenha pelo menos dois Administradores.

## 8. Cópias de segurança

Os dados ficam só neste computador. Se o computador quebrar ou for roubado, só a cópia salva o trabalho.

- **Backup Rápido** cria uma cópia na pasta padrão quando a última tem mais de 7 dias. Vale o dia em que a cópia foi feita, e não o dia em que o arquivo foi trazido para este computador. Só contam as cópias dos dados deste computador: a trazida de outro continua na lista e pode ser restaurada, mas não substitui a daqui. Depois de restaurar uma cópia, ela passa a contar, e as mais novas que ela deixam de contar. Depois de aderir à Sede, faça uma cópia nova: as de antes guardam os dados antigos.
- **Criar na Pasta Padrão** cria uma cópia agora, no próprio computador.
- **Escolher Destino / Pendrive...** grava a cópia (arquivo `.coopera-backup`) onde você escolher. Use esta opção toda semana e guarde o pendrive **fora** do computador.
- Não copie os arquivos da pasta de dados à mão. Use sempre as opções acima: elas gravam a cópia completa e conferida.

### Proteger as cópias com frase-senha

Sem proteção, quem encontrar o pendrive consegue ler os dados da cooperativa. O Administrador pode ligar a proteção em **Cópias de Segurança**:

1. Clique em **Proteger com Frase-senha...** e leia o aviso.
2. O programa sorteia 7 palavras. Use **Imprimir as Duas Folhas...** ou copie à mão, em duas folhas, o código da folha e as palavras.
3. Digite as palavras a partir do papel e clique em **Ligar Proteção**.
4. Faça uma cópia nova no pendrive. As cópias antigas não mudam: recolha os pendrives que ainda as têm.

Guarde as duas folhas em lugares diferentes, longe do computador e do pendrive. **Sem a folha e sem o computador original, ninguém recupera a cópia**, nem quem fez o programa.

- Neste computador, nada muda no dia a dia: as cópias saem protegidas e abrem sem pedir a frase.
- Em outro computador, o programa pede a frase e mostra o código da folha certa. Depois de restaurar, as próximas cópias dali seguem protegidas pela mesma folha, se ele ainda não tiver outra.
- Use **Trocar Frase-senha...** quando alguém que conhece a frase deixar a diretoria ou se uma folha sumir. A troca vale só para as cópias novas; as antigas continuam abrindo com a frase antiga.

### Restaurar uma cópia

1. Para uma cópia deste computador, escolha-a na lista e clique em **Restaurar Cópia Selecionada**. Para uma cópia do pendrive, clique em **Selecionar Arquivo .coopera-backup...** e escolha o arquivo: a restauração começa ali mesmo, sem passar pela lista.
2. Se a cópia for protegida e este computador não tiver a chave, digite as 7 palavras da folha indicada.
3. Confira na tela a data da cópia e o nome da cooperativa.
4. Se a cópia veio de outra instalação, marque a caixa em que você confirma que ela é confiável e digite a sua senha.
5. Digite **RESTAURAR** e clique em **Substituir e Restaurar Dados**.

Antes de substituir os dados, o sistema confere o arquivo e cria uma **cópia de emergência** dos dados atuais. Assim, uma restauração errada também tem volta.

**Computador trocado.** Se a base sincroniza e o computador quebrou, foi roubado ou será trocado, restaure a cópia no computador novo e abra **Sincronização**. A faixa amarela diz o que fazer:

- **Na estação principal, ou se só existe um computador:** o Administrador usa **Recomeçar em nova geração**. Os dados da cópia continuam. Depois, cada posto precisa aderir de novo, com um código preparado aqui. O que um posto tem e a cópia não tem sai numa planilha, para conferir e lançar de novo à mão.
- **Num posto:** peça à estação principal um pacote em **Preparar adesão de estação**, com a identidade do computador novo, e use **Readesão com troca dos dados**. **Antes** de lançar de novo o que saiu na planilha, use **Revogar dispositivo**, na estação principal, para o computador antigo do posto: um pacote dele esquecido num pen drive ainda entraria, e o lançamento ficaria em dobro.
- **Se o posto voltar ao computador antigo, já consertado, ou restaurar outra vez a mesma cópia:** a estação principal não aceita a mesma identidade duas vezes. Em **Readesão com troca dos dados**, a tela cria uma identidade nova; prepare o pacote com ela.
- **Se a estação principal se perdeu e não há cópia dela:** a cópia de um posto, restaurada num computador novo, pode tomar o lugar. O Administrador revoga ali a estação principal perdida e usa **Recomeçar em nova geração**. Os outros postos aderem de novo a esta, com código.
- **Se o posto tem registros que ficam só nele** (títulos, custódia, entregas e os outros módulos listados no aviso da tela **Sincronização**), a readesão não é aceita com essa base. A cópia restaurada serve para consulta, e o posto volta à rede como estação nova, numa instalação sem dados.
- **Não lance mais nada no computador antigo**, mesmo que ele volte a funcionar: as outras estações não aceitam os lançamentos da estação principal antiga, e os de um posto antigo só entram enquanto ele não for revogado.

**Modo de consulta.** Numa rede de estações, a cópia restaurada pode estar atrás do que as outras já receberam. Por isso a base fica em **modo de consulta** até a recuperação terminar. A tela de confirmação avisa antes se isso vai acontecer com a cópia escolhida. Enquanto durar, uma faixa amarela no alto de todas as telas diz o próximo passo, o nome do botão e em qual estação usá-lo, e os botões que gravariam lançamentos novos ficam apagados. Dá para ver as telas, gerar relatórios e fazer cópias. Quem recupera é o Administrador ou o Gestor, em **Sincronização**. Quando o passo é em outra estação, clique lá em **Mostrar ações avançadas** e escolha esta estação em **Dispositivo**; os outros perfis veem a quem pedir.
