# Notas de versão do Nexotiva

Este arquivo resume, para quem usa o Nexotiva, o que muda em cada versão e o que fazer ao atualizar. A numeração segue o [Versionamento Semântico](https://semver.org/lang/pt-BR/): `MAJOR.MINOR.PATCH`. O histórico das versões 0.1 a 0.9 está no [roadmap](docs/roadmap.md).

## Próxima versão

Correções pedidas pela auditoria independente feita sobre a 0.10.1. O banco não muda. O pacote de adesão passa a levar a lista do que a estação principal já tem; por isso, para um posto aderir de novo num computador novo, as duas estações precisam estar nesta versão.

### Correções

- **Computador trocado:** a cópia de segurança restaurada em outro computador, numa base que sincroniza, ficava em modo de consulta para sempre. Agora a tela **Sincronização** mostra a saída. Na estação principal, ou em quem trabalha com um computador só, o Administrador usa **Recomeçar em nova geração**: os dados da cópia continuam, a numeração começa de novo e o computador antigo deixa de ser aceito. Os postos aderem de novo e reconhecem a estação principal no computador novo. Num posto, a saída é a **Readesão com troca dos dados**, com um pacote preparado na estação principal. Vale também quando a troca se repete: voltar ao computador consertado, restaurar outra vez a mesma cópia ou perder a estação principal de novo. Se a identidade do computador já participou, a tela cria outra. A planilha da readesão traz tudo o que a estação principal não tem: lançamentos, recebidos que ainda esperavam uma decisão e cadastros que chegaram ao posto sem lançamento próprio. O que foi para ela não volta sozinho numa recuperação seguinte. Quando é um posto que toma o lugar da estação principal, ela só é completa se esse posto aderiu nesta versão ou depois; se aderiu numa anterior, pode faltar uma mudança que a antiga estação principal tinha recusado ou perdido.
- **Cadastro repetido na recuperação:** se um posto devolvia, por exemplo, um cooperado com o CPF de outro já cadastrado na estação principal, nada entrava e a base não era mais liberada. Agora só esse lançamento é recusado, a tela diz qual foi, e o resto entra. Um lançamento feito na própria estação nunca é recusado assim, nem o cadastro sobre o qual ela já tinha lançado: o recusado é o repetido, mesmo que seja mais antigo, e quer ele venha de um cadastro novo ou de uma mudança.
- **Posto revogado durante a recuperação:** revogar um posto que já tinha devolvido lançamentos, antes de aplicá-los, prendia a base para sempre. Agora o programa avisa quantos não entraram e pede para usar **Aplicar eventos guardados** antes. Quem revogar mesmo assim recebe uma planilha com eles, inclusive as versões diferentes das desta base, e a recuperação segue. As bases que já estavam presas assim também voltam a ter saída.
- **Cópia devolvida danificada:** se o arquivo guardado se perdia, a base só saía com o arquivo original. Agora basta pedir a devolução de novo ao mesmo posto; e, se os lançamentos já tinham entrado, o arquivo não faz mais falta.
- **Lançamentos que ninguém mais tem:** quando faltam lançamentos desta estação e nenhuma outra pode devolvê-los, o Administrador pode usar **Recomeçar em nova geração**, em vez de "procure o responsável técnico". O que faltou precisa ser lançado de novo à mão.
- **Comprovante recusado depois da recuperação:** quando a estação principal tinha muitos lançamentos para mandar de novo, o posto confirmava além do que ela lembrava ter enviado, e a troca com ele parava. O comprovante agora é aceito até o último número lançado na estação.
- **Privacidade da venda particular entre computadores:** a baixa da contribuição de uma venda particular levava para as outras estações a política, a taxa, o nome do cooperado e o motivo. Lá, o **Financeiro**, a **Consulta** e o extrato em PDF mostravam esses dados a quem não podia vê-los. Agora esse detalhe não é mais gravado no caixa: fica só no título, na estação que fez a baixa. Valor, data, tipo e categoria continuam iguais em todas as estações.
- **Lançamentos antigos:** ao exportar o próximo pacote, o programa retira o detalhe do caixa desta estação e corrige as que já o receberam. O histórico interno de sincronização não é reescrito: nele o texto antigo continua, e ainda viaja se não tinha sido enviado. O pacote é cifrado, e nenhuma tela mostra esse histórico ao **Financeiro** ou à **Consulta**.
- **As outras contribuições** passam a dizer o tipo da venda no caixa, como "Contribuição operacional sobre venda mediada". As que outra estação enviou com o texto antigo ficam como "detalhe reservado" para o **Financeiro** e a **Consulta**, e fora do extrato em PDF do cooperado, que avisa. Voltam a aparecer quando a outra estação, já atualizada, mandar um pacote.
- **Aceite além do vendido:** com um aceite desfeito depois de a parte recusada ter sido reposta, o comprador podia aceitar 140 kg numa venda de 100 kg, e o contrato contava os 140. Agora o aceite que passa do vendido é recusado, e a mensagem diz quanto cabe.
- **Saída de hoje com produto de amanhã:** uma entrada com a data de amanhã podia ser vendida com a data de hoje. O dia ficava negativo, e a contagem física criava um produto que não existe. Agora toda saída é conferida dia a dia, a contagem de hoje é recusada quando há movimentação com data posterior (a janela aceita a data dela), e a coleta concluída antes do dia agendado entra com a data em que foi concluída.
- **Liberação com data antiga:** um cooperado podia ter produto liberado com data anterior à própria entrega, à custa do que era de outro. Agora vale o saldo dele em cada dia. O estorno de uma entrega segue a mesma regra.
- **Duas correções da mesma entrega:** quando duas estações corrigiam a mesma entrega, o preço podia ser fixado nas duas, e a cooperativa ficava devendo em dobro. Agora a entrega em conciliação não pode ter o preço fixado até ser resolvida.
- **Venda sem contribuição:** a venda com baixa na hora aceitava a origem do produto e nunca gerava a contribuição, sem avisar. Agora ela recusa a origem e explica o caminho. Antes de gravar uma venda assim, o programa avisa se há produto de cooperado liberado e contribuição em vigor.
- **Perda em outra estação:** quando a unidade do produto tinha espaço, como "saca 50 kg", a perda registrada em outra estação era lida como zero, e a parte perdida contava como entregue ao comprador. Agora ela conta em qualquer unidade, inclusive nos registros que já existem.
- **Devolução antes da entrega:** a mercadoria podia voltar ao estoque com data anterior à da entrega. Agora vale o que o comprador tinha em cada dia, e o programa diz a partir de que data a devolução cabe.
- **Extrato de um período passado:** a conta do cooperado descontava a contribuição que ainda estava em aberto e, na tabela, mostrava-a como paga ou retida por causa do que foi feito depois. Agora a cobrança, o pagamento, a retenção e os estornos contam pelas datas deles, na tela e no PDF. A devolução e o aceite desfeito depois do período continuam refazendo a contribuição também no extrato antigo, porque são correções. Um extrato antigo, tirado de novo, pode mostrar **Reconhecida** onde dizia **Paga**; os valores não mudam.
- **Ponto de coleta com nome comprido:** o recebimento não era gerado, e a coleta ficava parada. Agora ele é gerado com o nome inteiro do ponto.
- **Contratos e ofertas:** não aceitam mais comprador, cooperado ou produto inativo. No **Balanço de Oferta**, "KG" e "kg" ficam numa linha só; em duas, o mesmo estoque aparecia duas vezes. O contrato antigo em "KG" passa a aceitar a venda em "kg".
- **Código de produto repetido:** a mensagem diz de qual produto é o código e o que fazer. Código e unidade em branco não são mais gravados vazios.
- **Venda por R$ 0,00:** a contribuição ficava "Pendente de preço" para sempre. Agora a venda sem preço não aceita a origem do produto e explica o caminho. Para a que já ficou presa, **Conferir Números** diz como resolver.
- **Conferir Números** passa a apontar o que a versão anterior possa ter deixado: aceites acima do vendido, estoque negativo hoje, liberação anterior à entrega, correções repetidas, contribuição presa sem preço e origem que não gerou contribuição. A mensagem diz onde acertar.
- **Licenças do pacote:** o pacote do Windows levava o teclado virtual do Qt, que o programa não usa e que tem outra licença (GPL), e não citava componentes como o OpenSSL. O teclado e outras partes sem uso saíram, e o pacote ficou cerca de 54 MB menor. O `LICENSES/THIRD_PARTY.txt` traz os avisos e os textos das licenças do que restou. Do runtime da Microsoft e das partes menores embutidas no Qt, ele traz o nome, a licença e o endereço do texto oficial.

**Atualize todas as estações** e troque um pacote com cada uma antes de preparar a adesão de uma estação nova. A que ficar na versão anterior continua enviando o detalhe.

## [0.10.1] — dezembro de 2026

Versão de testes. Corrige os oito achados da auditoria completa feita sobre a 0.10.0. Nenhum deles alterava valores gravados. O banco continua na revisão `024_sale_ledger_sync_metadata`, e os pacotes de sincronização são os mesmos da 0.10.0.

### Correções

- **Restaurar sobre uma base danificada:** o programa recusava a cópia boa e dizia que ela estava corrompida, quando o dano era da base em uso. Agora a cópia entra no lugar, e o arquivo danificado fica guardado inteiro na pasta `recovery`. A troca só acontece com o dano comprovado: arquivo preso, disco cheio ou disco que não respondeu cancelam a restauração e deixam a base como estava.
- **Arquivo de dados danificado:** o programa confere o arquivo ao abrir e avisa antes do login. Quando não consegue abri-lo, ou quando o dano está no cadastro de usuários e impede o login, mostra os passos para recuperar os dados, em vez de "Incompatibilidade de Esquema" e do comando `--migrate`, que ali não resolvia. Se uma cópia de segurança for pedida nessa situação, o aviso fala do arquivo de dados, e não da cópia.
- **Disco cheio, arquivo preso por outro programa ou sem permissão:** o login, as gravações, as telas, as cópias de segurança, os arquivos exportados e a sincronização dizem a causa e o que fazer, em vez de só "Tente de novo" ou de um texto em inglês.
- **Planilha que não saía:** um caractere invisível, colado de outro programa numa descrição ou no nome de um produto, impedia a exportação de todo o período. Ele vira espaço ao digitar e ao exportar, e os registros antigos também passam a sair.
- **Descrição de lançamento, título e custo** aceita até 255 letras. Se o texto colado não couber, o programa avisa. Descrições antigas mais longas continuam inteiras.
- **Primeira abertura:** enquanto a base é criada, aparece "Preparando a base de dados".
- **Catálogo de Produtos** cabe em tela pequena com zoom de 150%.
- **Calendário** em português também num Windows em outro idioma.

### Projeto e código

- Testes novos para os limites que a auditoria mostrou sem conferência: custo do vendido com reentrega, preço mínimo na margem exata, dígito do CNPJ e leitura de extratos em CSV.

## [0.10.0] — dezembro de 2026

Versão de testes, ainda não indicada para uso com dados reais de cooperativas. O banco continua na revisão `024_sale_ledger_sync_metadata`, a mesma da 0.9.4.

### Em resumo

- **Conferir Números**, na **Auditoria**, refaz as contas gravadas e aponta o que não fecha.
- **Corrigir** e **Anular** em **Produção**, **Financeiro** e **Custos de Produção**, com motivo e sem apagar o registro.
- **Vendas** com entrega em partes: o estoque baixa a cada entrega, e a contribuição nasce do aceite do comprador.
- **Cópias de segurança** com frase-senha, opcional, e aviso quando a cópia não guarda os dados atuais.
- **Sincronização** com três ou mais estações: a Sede repassa o que recebe, aceita uma estação nova mesmo já em uso e é a única que fixa preço.
- Custódia, estoque, origem do produto e datas têm limites contra vender, liberar ou pagar duas vezes a mesma mercadoria.
- Cooperados com o mesmo nome não se confundem mais, e as telas avisam quando algo não é gravado.

### Antes de atualizar

1. Faça e confira uma cópia em **Cópias de Segurança** e guarde os relatórios já entregues: alguns números de períodos passados mudam se o relatório for gerado de novo (margem, **Balanço de Oferta**, e **Entradas** e **Saídas** com estorno).
2. Feche o Nexotiva em todas as estações e atualize **todas** antes de voltar a trocar pacotes. Uma estação ainda na 0.9.4 recusa o pacote da versão nova com "Estrutura de pacote inválida", sem gravar nada: atualize-a e importe de novo.
3. Se a base vem de uma versão anterior à 0.9.4, rode `Nexotiva.exe --migrate` na conta do Windows que usa a base. Da 0.9.4 para cá, esse comando não é necessário.
4. Depois de abrir, use **Auditoria → Conferir Números**. A 0.9.4 deixava gravar alguns erros que esta versão impede, e o roteiro diz o que fazer com os mais comuns.
5. Só ligue **Proteger com Frase-senha** depois de atualizar todos os computadores: as versões anteriores não abrem uma cópia protegida.

O passo a passo completo está no [roteiro de atualização](docs/atualizacao.md).

### Novidades

- Novo em **Cópias de Segurança**: **Proteger com Frase-senha**. A cópia passa a sair cifrada e só abre neste computador ou com as 7 palavras de uma folha de recuperação impressa. A proteção é opcional e vem desligada; sem ela, o programa avisa antes de gravar no pendrive. Versões anteriores do Nexotiva não abrem uma cópia protegida.
- Auditoria ganha **Conferir Números**: o programa refaz as contas gravadas a partir dos registros e aponta o que não fecha, sem alterar nada.
- **Conferir Números** também aponta item do extrato conciliado com dinheiro estornado, anulado ou de outro valor.
- **Conferir Números** passa a refazer também a pesagem, os aceites e devoluções, a origem do produto vendido e as contribuições.
- Novo em **Conferir Números**: **Ligações entre registros** acusa registro que aponta para outro que não existe mais.
- **Conferir Números** acusa a linha do extrato conciliada com um lançamento do sentido contrário (entrada com saída).
- Novo em **Produção** e **Financeiro**: **Corrigir** e **Anular**, com motivo obrigatório. A colheita ou o lançamento errado sai dos totais e dos relatórios, e o registro continua guardado. Lançamento que veio de uma venda, de um título, de um custo ou já conferido com o banco é corrigido na origem, e a tela diz onde.
- Novo em **Custos de Produção**: **Corrigir** e **Anular**, com motivo e registro na auditoria. Antes, a edição não pedia motivo e um custo lançado por engano não tinha como ser anulado.
- Novo em **Vendas**: **Entregar depois, em partes**, ao criar a venda. O estoque só baixa em cada entrega, o aceite do comprador pode ser registrado, a contribuição do cooperado nasce do aceite, e a venda pode ser vinculada a um contrato. O cancelamento devolve só o que saiu.
- Novo em **Entregas**: **Desfazer Aceite**, para Gestor ou Administrador, com motivo. O contrato volta atrás e a contribuição ainda não cobrada é cancelada; depois, o aceite pode ser refeito ou a venda cancelada.
- Novo em **Origem do Produto**: **Retirar Origem** desfaz uma origem informada por engano, com motivo e registro na auditoria. O que o comprador já aceitou continua valendo; depois da primeira entrega, só Gestor ou Administrador pode retirar.
- Novo em **Baixas**: **Compensar estorno duplicado**. Quando a mesma baixa é estornada em duas estações e as duas lançam a saída no caixa, um Gestor ou Administrador lança, com motivo e registro na auditoria, a entrada que compensa a saída a mais. O alerta "Baixa estornada mais de uma vez" passa a aparecer só quando há saída de caixa a compensar.
- Novo em **Vendas**: ao cancelar uma venda, o programa avisa quando o produto passou por uma **Contagem Física** depois da saída e pede para contar de novo. Se a contagem encontrou no armazém um produto que nunca saiu, o cancelamento o somava ao saldo pela segunda vez, sem aviso. O cancelamento não é bloqueado. As contagens sem diferença feitas antes desta versão, ou em outra estação, não geram o aviso.
- Novo em **Vendas**: o botão **Compradores** abre a lista, para corrigir os dados, inativar e reativar um comprador.
- A **Auditoria** passa a mostrar o valor anterior e o novo nas edições de cooperado, produto, comprador, custo, operador, colheita e lançamento. CPF, telefone, endereço e outros dados pessoais aparecem só como alterados, sem o conteúdo.
- Novo em **Sincronização**: a Sede que já tem títulos, custódia, entregas, contratos e outros lançamentos que ficam só nela volta a preparar a adesão de uma estação. Antes, ela recusava, e também não conseguia trazer os postos de volta depois de recomeçar a sincronização. A tela lista o que a outra estação não vai ver. A estação que tem lançamentos assim continua sem poder entrar.
- Novo na **Sincronização**: a estação principal (a Sede) repassa a cada estação o que recebeu das outras. Antes, o que um posto lançava chegava à Sede e parava nela. **Atualize todas as estações antes de trocar pacotes**: a versão anterior recusa o pacote com lançamentos repassados, sem gravar nada.
- **Exportar Pacote** leva até 2.000 lançamentos (antes, 500) e avisa quantos ficaram para o próximo pacote. Antes, o que passava do limite ficava de fora sem aviso.
- **Importar Pacote** avisa quando a Sede não aceitou um lançamento de outra estação, e qual foi.

### O que muda no dia a dia

- Com mais de uma estação, o preço do produto é fixado só na Sede. Antes, a Sede e um posto podiam fixar e pagar a mesma mercadoria. A Sede passa a listar em **Estoque → Custódia** também as liberações feitas nos postos, para fixar o preço delas, e **Conferir Números** avisa quando a liberação foi revogada no posto depois do preço.
- Venda com recebimento registrado nesta estação não pode mais ser cancelada antes do estorno das baixas. A tela mostra o valor recebido e explica que um Gestor ou Administrador estorna as baixas em **Baixas**; depois disso, o cancelamento fica liberado. Vale também para a venda criada como **Pago Integralmente**.
- A data de recebimentos, estornos e lançamentos de caixa não pode ser futura nem anterior à venda ou à baixa estornada. A tela avisa quando a data cai num mês anterior. A trava de mês fechado fica para depois do piloto.
- O recebimento e a liberação de custódia novos não trazem mais o primeiro cooperado da lista já escolhido. É preciso selecionar a pessoa.
- O cadastro de comprador começa em "Selecione o tipo". Antes, quem não mexia no campo cadastrava um comprador institucional.
- No **Financeiro**, a categoria do lançamento precisa ser escolhida; a primeira da lista não vem mais marcada. A **Auditoria** mostra em português os campos que apareciam em inglês.
- Em **+ Apontar Perda / Ajuste**, o tipo de operação precisa ser escolhido. Antes vinha **Perda**, e um Enter na quantidade gravava uma perda sem querer.
- Em **Financeiro**, "Saldo do Período" passa a se chamar **Resultado do Período**, e no **Painel Inicial**, "Saldo do Mês" passa a **Resultado do Mês**. O número é o mesmo: entradas menos saídas. O texto "Falta em todo o período" dava a entender que faltava dinheiro em caixa.
- O estorno de um pagamento ou de um recebimento não soma mais em **Entradas** nem em **Saídas**. Ele aparece à parte, como **Estorno**, e continua contando no saldo. Vale para o caixa, o Painel Inicial, a Análise Gerencial, os relatórios e a planilha. O saldo não muda. Com duas estações, o estorno de título feito antes desta versão continua somando em **Entradas** ou **Saídas** na estação que só o recebeu.
- Mudou a conta da **margem** em **Indicadores** e no boletim econômico: ela desconta só o custo do que foi vendido. O custo do que ainda não foi vendido aparece à parte, e produto sem venda mostra "Sem venda" em vez de "Prejuízo". **Os números de períodos já emitidos mudam** se o relatório for gerado de novo.
- Mudou a conta do **Balanço de Oferta**, em **Contratos**: o saldo é o que há no armazém, mais o que os cooperados ainda vão entregar, menos o que falta entregar aos compradores. Antes, o que já tinha sido entregue contava como oferta.
- Título parcelado: as parcelas vencem **todo mês, no mesmo dia** (no último dia, se o mês for mais curto). O intervalo em dias continua disponível.
- A devolução depois do aceite reduz a contribuição do cooperado na proporção devolvida; o valor da venda não muda. Se o produto é entregue de novo, a contribuição volta para o mesmo cooperado, e não para o próximo da lista. Se ela já foi cobrada ou retida, é preciso desfazer a cobrança antes.
- A reserva de estoque vencida libera o produto sozinha no dia seguinte ao prazo e fica na lista como **Expirada**. Antes, ela segurava o estoque até alguém liberar à mão.
- Ao inativar um cooperado, o programa avisa o que ele ainda tem guardado, por conferir ou em aberto, com os valores, e pede a confirmação.
- O contrato cumprido por **Entrega Manual** aparece como **informado à mão**. A oferta de um cooperado só entra em contrato aberto e de produto que está nele.
- No perfil **Consulta / Fiscal**, o CPF de cooperados e compradores aparece só em parte (`***.456.789-**`), na tela, nos relatórios e na **Auditoria**, mesmo quando foi digitado no título ou no número de um documento.
- **Vendas** começa mostrando o ano atual, e **Títulos**, o que está em aberto de qualquer ano mais o que é do ano atual. O novo filtro **Período** mostra todo o histórico. Em **Vendas**, uma linha avisa quantas vendas antigas ficaram fora da lista e quantas ainda têm valor a receber ou pagamento a conferir.

### Melhorias de uso

- Cooperados com o mesmo nome não se confundem mais. Listas e escolhas mostram nome, comunidade e código interno e, se ainda assim ficarem iguais, uma parte do CPF (para quem pode vê-lo) ou uma referência. Vale para liberação, origem da venda, laudos, entregas, contratos, documentos, coleta, títulos e caixa. A janela da baixa mostra quem recebe. Quando a coluna é estreita, o corte tira parte do nome e mantém o que separa as pessoas.
- Ao cadastrar um cooperado com nome que já existe, a tela mostra quem já está cadastrado e pergunta se é outra pessoa.
- Antes de restaurar, a tela avisa se a cópia escolhida deixará a base em modo de consulta. Nesse modo, uma faixa no alto do programa diz o próximo passo, o botão e a estação, e ficam apagadas as ações que a base recusaria. Antes, a pessoa só descobria ao tentar gravar.
- Em **Estoque → Custódia**, a lista mostra quanto de cada liberação já tem preço e quanto falta. A janela **Fixar Preço** mostra o cooperado e o produto e sugere só o que falta. Se o laudo do produto estiver reprovado, a lista diz isso e o botão fica apagado.
- A primeira entrega de um item sem origem completa mostra a quantidade sem origem e oferece informá-la, quando há política de contribuição valendo. Antes, a contribuição deixava de ser apurada sem aviso.
- Pagar um título ou lançar uma saída que deixe o caixa negativo mostra antes quanto há, quanto sai e quanto fica, e pergunta se é para seguir. Nada é impedido: pode faltar lançar uma entrada ou o saldo inicial.
- **Recebimentos** pergunta antes de gravar outra entrega do mesmo cooperado, produto e dia, e a **Contagem Física** mostra o que vai mudar no estoque antes de gravar.
- **Conferir Números** não prende mais a janela enquanto refaz as contas.
- Os detalhes da **Auditoria** aparecem em português também nos eventos de sincronização, recuperação e vínculo entre estações, e a recuperação mostra o nome da estação.
- A liberação de custódia leva para as outras estações o identificador do cooperado, e não só o nome. Dois cooperados com o mesmo nome, ou um nome trocado depois, não deixam mais dúvida sobre de quem é o produto. A tela continua mostrando só o nome.
- **Aplicar Contagem** diz que a contagem foi gravada e em quantos produtos o estoque mudou. A tabela da contagem mostra as quantidades no formato das outras telas ("72,0" e "5.028,5").
- Ao ativar a sincronização, a mensagem diz onde fica **Preparar adesão de estação**. Quem já pode estornar baixas não recebe mais o conselho de pedir a um Gestor ou Administrador. A lista de compradores mostra CPF e CNPJ com pontuação, e a nova venda mostra as quantidades como as outras telas.
- As quantidades usam um formato só em telas, avisos e papéis ("20,0 kg", "20,125 kg"). Antes, a recusa de uma venda dizia "108,000 kg" e o extrato, "20,00 kg".
- Encerrar uma política de contribuição, reconhecer uma contribuição e inativar ou reativar um operador perguntam com "Não" já escolhido.
- Em **Financeiro**, a coluna Categoria ficou mais larga, e "Repasse / Pagamento a Cooperados" aparece inteira. As contagens usam ponto nos milhares ("9.114") nas telas, no painel, em **Conferir Números** e nos relatórios em PDF.
- A versão do programa aparece em Propriedades → Detalhes do `Nexotiva.exe`.
- O programa abre mais rápido, mostra o aviso "Abrindo Nexotiva…" enquanto carrega e não pisca mais janelas soltas na abertura.
- Relatórios de períodos longos são gerados em segundo plano: a janela continua respondendo até o fim. O tempo de geração é o mesmo, e ainda não há botão para cancelar.
- **Financeiro**, **Vendas** e **Estoque** abrem mais rápido: cada aba é lida quando é aberta, e não todas de uma vez.
- O demonstrativo financeiro e o relatório de produção em PDF saem em menos tempo quando o período tem muitos lançamentos. Nas listas longas, o cabeçalho da tabela se repete de tempos em tempos.
- A base de pesquisa em Excel e as listas com CPF fazem menos consultas ao banco.
- Nos PDFs, as assinaturas não ficam mais divididas entre duas páginas, o "R$" não se separa do valor, e a tabela da **Prestação de Contas das Contribuições** não corta mais palavras.
- Em janela estreita, as colunas das tabelas encolhem antes de aparecer a rolagem lateral, e **Títulos** mostra **Situação** e **Em Aberto** logo depois da descrição. As páginas de **Relatórios**, **Contratos & Oferta** e **Contribuição** cabem na menor janela sem rolar para o lado.
- Em **Entregas** da venda, a coluna "Entregue" passa a se chamar **Aceito**, com uma explicação do que sai do estoque e de como a parte recusada volta.
- As barras de rolagem ficaram visíveis, inclusive a horizontal e a do menu lateral, e as caixas de seleção perderam a borda dupla.
- Painel e Estoque usam a mesma regra de **Estoque baixo ou zerado**; os quadros do Financeiro e dos Títulos dizem que não seguem os filtros; entradas e saídas do estoque mostram **+** e **-**.

### Correções

#### Vendas, entregas e compradores

- Em **Vendas → Baixas**, uma falha ao atestar um saldo antigo agora é avisada, na leitura ou na gravação. Antes, a janela não dizia nada e a pessoa podia achar que tinha gravado.
- Uma venda entregue por outra estação não pode mais ser cancelada antes de a devolução ser registrada na estação que entregou. Antes, o cancelamento ignorava a entrega e o produto sumia do estoque. Se essa parte se perdeu ou não vai voltar, um Gestor ou Administrador pode cancelar com motivo, registrado na auditoria.
- A entrega de uma venda desconta o que outra estação já entregou, e a devolução desconta o que já voltou em outra. A tela **Entregas** mostra essa quantidade. Antes, uma venda de 100 kg podia baixar 160 kg do estoque. Se duas estações entregarem antes de sincronizar, **Conferir Números** passa a apontar a venda nas duas, e faz o mesmo com a devolução lançada duas vezes. Se o que a outra estação entregou se perdeu, um Gestor ou Administrador pode repor a mercadoria, com motivo.
- A entrega de uma venda não gasta mais a reserva de outro comprador. A lista mostra só as reservas daquele produto que são do comprador da venda ou de ninguém, com o nome e o prazo.
- Cancelar uma venda que já teve devolução ou recusa devolve ao estoque só o que ainda estava com o comprador. Antes, a parte devolvida entrava duas vezes. Se a sua base já tem esse caso, confira o saldo com uma **Contagem Física**.
- A devolução pede antes o aceite da entrega. Assim a mesma mercadoria não volta ao estoque como devolução e também como recusa.
- A venda avisa quando há um item digitado e não adicionado, e pergunta antes de registrar um recebimento igual (mesmo valor e data).
- Quando a operação comercial é gravada e a contribuição não é apurada, a tela diz as duas coisas e permite tentar de novo, sem lançar a operação outra vez.
- Produto devolvido e entregue de novo ao mesmo comprador não conta mais como produto a mais. Também o produto só devolvido deixa de baixar o custo da venda. Antes, o custo do vendido diminuía e a margem aumentava sem motivo.
- A entrega ou a devolução de uma venda não aceita data anterior à venda, e a data de ingresso do cooperado não pode estar no futuro.
- A **Origem do Produto** de uma venda não aceita mais quilos do que o cooperado liberou, nem a mesma liberação em duas vendas. Antes, a contribuição podia ser cobrada sobre produto que não era dele. O preço fixado segue o mesmo limite.
- A entrega de uma operação intermediada não aceita data anterior à operação.

#### Recebimentos, estoque e custódia

- O botão **Registrar entrega**, em **Recebimentos**, volta a abrir o formulário. Antes, o clique não fazia nada; só funcionavam o atalho Ctrl+N e o botão da tela **Produção**.
- A estação que não registrou a liberação de custódia não consegue mais estornar a entrega que a sustenta. A liberação feita em outra estação passa a contar no saldo do cooperado e na **Posição em custódia**, e o aviso diz onde revogá-la.
- O laudo de qualidade **Reprovado** não bloqueava a liberação nem o preço, porque a tela não perguntava de qual entrega ele era. Agora ela pergunta, e mostra a entrega na lista de laudos. A entrega estornada deixa de travar as outras do mesmo cooperado, e o laudo acompanha a entrega corrigida, mesmo que a correção troque o produto. A tela avisa quando há um laudo mais novo valendo, quando já existe liberação ou preço, e quando se estorna uma entrega reprovada.
- Uma venda, perda, entrega ou liberação com data antiga é recusada quando não havia produto naquele dia, ou quando faltaria produto em algum dia depois. A mensagem mostra o dia e pede para registrar antes a entrada que falta. Antes, só o saldo de hoje era conferido. Venda cancelada e liberação revogada deixam de contar desde o dia em que foram feitas, para poderem ser lançadas de novo com a data certa. O estorno de uma entrega de cooperado segue a mesma regra na custódia.
- Lançar uma **Contagem Física** antiga depois de outra mais nova do mesmo produto não desconta mais a mesma falta duas vezes: a antiga é recusada. Também é recusada a contagem de um dia em que valia uma venda depois cancelada. As contagens sem diferença feitas antes desta versão, ou em outra estação, não entram nessa verificação.
- Um preço fixado que já é origem de uma venda não pode mais ser cancelado, nem pelo título. A mensagem diz qual é a venda e o que desfazer antes: retirar a origem ou, se já houve entrega, cancelar a venda. **Conferir Números** passa a apontar os casos antigos.
- O preço fixado sobre uma entrega usa sempre a unidade da entrega, e confirmar um preço em branco mostra uma mensagem em vez de erro.
- O histórico de **Entradas e saídas** do estoque segue a data mostrada na tela, e não a hora em que o registro foi feito.
- A liberação de custódia não passa mais do saldo do próprio cooperado. Antes, era possível liberar em nome de uma pessoa o produto guardado para outra.
- Uma entrega com produto já liberado para venda só pode ser estornada depois de revogar a liberação. Antes, a custódia ficava negativa e o produto continuava à venda. Se a sua base já tem esse caso, revogue a liberação em **Estoque → Custódia**.
- **Recebimentos**, a **Posição em custódia**, a planilha e o comprovante passam a descontar o que já foi liberado. A posição avisa quando a soma dos cooperados não bate com o estoque.
- Ao registrar a entrega a partir da **Produção**, uma origem ainda não cadastrada fica em branco, com aviso. Antes, o sistema escolhia outra origem do cooperado sem avisar.
- Em **Entradas e saídas**, o estorno de recebimento aparece como saída, em vermelho.
- Uma liberação de custódia com preço fixado e título em aberto só pode ser revogada depois de cancelar o título. Antes, liberar e fixar de novo gerava um segundo pagamento pelo mesmo produto. Cancelar o título cancela também a fixação.
- A **Contagem Física** com data passada é comparada com o saldo daquele dia, e não com o de hoje.
- Produto inativo que ainda tem saldo continua no **Estoque**, marcado como inativo. Cooperado e produto inativos continuam nos filtros de relatórios e de produção.
- A liberação de custódia que já é origem de uma venda não pode mais ser revogada. Antes, o produto vendido voltava a aparecer como guardado em nome do cooperado.
- O preço só pode ser fixado sobre produto entregue e aceito, uma vez só, e a entrega com preço fixado e pagamento em aberto não pode ser estornada antes de cancelar o título.
- O histórico do estoque chama a revogação de custódia de **Revogação de Liberação**, e não mais de liberação.
- A entrega estornada ou por conferir de um cooperado inativado depois pode ser corrigida e conferida.
- A aba **Custódia** mostra o motivo real quando não consegue carregar, e a entrega mediada não diz mais "Preço inválido" quando a falha é na consulta da contribuição.
- O saldo e as entradas e saídas do estoque usam o mesmo dia que aparece na tela, também para o que foi lançado à noite ou sem data informada.
- Repetir uma contagem física ou uma reserva com dados diferentes é recusado, em vez de devolver o resultado da primeira. A data da fixação de preço não pode ser anterior à da entrega nem à da liberação do cooperado.

#### Financeiro, títulos e conciliação

- Sair do programa com um título selecionado em **Financeiro** não grava mais um erro no registro interno.
- O extrato do cooperado de um período mostra a dívida que voltou a ficar em aberto por um estorno feito dentro dele. Antes, ela sumia da **Conta Individual** e do PDF. O extrato também passa a dizer quais títulos do período foram cancelados depois dele: eles ficam fora da soma, e isso explica a diferença de um extrato já entregue.
- A **Conciliação** não aceita mais ligar um lançamento do banco a uma baixa que não passou pelo caixa, como a contribuição descontada no acerto. Registre no **Fluxo de Caixa** o dinheiro que entrou ou saiu e concilie com ele. **Conferir Números** aponta os casos antigos.
- Um extrato CSV com aspas abertas é recusado, com o número da linha. Antes, a despesa seguinte entrava na descrição da anterior, e a tela dizia que a importação tinha dado certo. Descrições que ocupam mais de uma linha continuam aceitas.
- No OFX, dois depósitos iguais em contas diferentes não são mais tratados como repetidos. As importações feitas antes desta versão não guardaram a conta: um lançamento igual a outro daquela época, com a mesma descrição, ainda conta como repetido, e a tela avisa para conferir. O CSV não informa a conta, e por isso continua sem essa distinção.
- **Estornar Última Baixa** pula a contribuição retida no acerto e estorna a última baixa de verdade. Antes, com uma retenção por último, a baixa anterior não podia ser estornada.
- Um estorno do caixa não pode mais ser usado como pagamento de um custo, e um custo não passa mais para um produto inativo.
- Um lançamento de caixa só aceita categoria do próprio tipo (entrada ou saída). Lançamentos antigos com a categoria trocada continuam podendo ser corrigidos.
- As 12 categorias financeiras padrão deixam de ser criadas numa simples consulta (inclusive pelo perfil Consulta). Elas são criadas no primeiro lançamento, baixa com caixa, estorno ou geração da adesão, com registro na auditoria.
- A importação de extrato OFX ou CSV com valor gigante, data impossível ou CSV malformado mostra uma mensagem clara em vez de "Erro inesperado". Valores do extrato aceitam só os dígitos 0 a 9 e respeitam o teto do caixa. Novo alvo de fuzzing para os extratos.
- A baixa de um título sem origem conhecida entra em "Outras Receitas" ou "Outras Despesas Operacionais", e a tela permite escolher a categoria. Antes, uma conta de energia podia entrar como outra despesa.
- Editar um custo não desfaz mais a ligação dele com o lançamento de caixa.
- A conciliação bancária só aceita o mesmo valor e o mesmo sentido, não concilia o que foi estornado nem usa o mesmo dinheiro duas vezes.
- Estornar a retenção de uma contribuição não desfaz mais a de outra de mesmo valor, e cancelar o título devolve a contribuição para nova cobrança.
- Títulos recusam vencimento ou baixa antes da emissão e parcela de R$ 0,00; o caixa realizado não inclui lançamento com data futura; meio centavo sobe em todas as telas.
- A baixa de um título e o seu estorno só se desfazem na estação que os registrou. Antes, a outra estação podia anular um dos dois como lançamento avulso, e o saldo dela mudava sozinho.
- **Vincular Cooperado** não apaga mais o vínculo de um cooperado inativo ao salvar. O lançamento que veio da baixa de um título fica sempre no nome do cooperado do título.
- No extrato em CSV, "Valor Bloqueado" ou "Saldo" não é mais lido no lugar de "Valor", e as colunas separadas de Crédito e Débito são aceitas. Com duas colunas de valor possíveis, o arquivo é recusado em vez de o programa adivinhar.
- No extrato em CSV, a saída marcada com "Déb", "Db", "-" ou na coluna "Deb_Cred" não entra mais como entrada, e o arquivo gravado na codificação do Windows não perde mais as saídas. Se nada no arquivo diz o lado, o programa pergunta antes de importar. Linhas de saldo e de total são puladas. Atenção: um CSV já importado em versão anterior pode aparecer de novo como **Pendente** se for importado outra vez, porque a descrição ou o documento agora são lidos corretamente.
- Em **Títulos**, a lista vazia com **Apenas vencidos** marcado fala do filtro, e não de falta de cadastro. Uma contribuição maior que o saldo do acerto não pode mais ser escolhida para retenção.
- O filtro de ano do **Financeiro** e da **Produção** alcança o registro mais antigo.
- A importação do extrato recusa, com explicação, o valor com o ponto de milhar fora do lugar, o lançamento de OFX sem data ou sem valor e o arquivo OFX que foi baixado pela metade. Antes, o valor podia ser lido errado e o lançamento sumia sem aviso.
- Duas pessoas ligando custos ao mesmo pagamento, ao mesmo tempo, não conseguem mais usar mais do que o valor pago.

#### Relatórios, indicadores e contribuições

- **Produção** mostra os totais do produto escolhido no filtro e avisa quando há colheita sem preço.
- A prestação de contas das contribuições separa o que já foi recebido do que está pendente. Antes, a contribuição recebida continuava como pendente.
- O extrato de um período mostra a posição do cooperado no último dia dele, com as dívidas anteriores ainda em aberto. O extrato também separa colheita de entrega e mostra o que foi aceito, liberado e o que segue em custódia.
- Nos indicadores, produto com prejuízo não mostra mais ponto de equilíbrio zero; quando falta colheita ou venda, a tela diz isso. O cálculo só arredonda no final.
- Os relatórios em PDF voltam a ter as linhas para assinatura.
- No **Extrato Individual**, a contribuição cancelada aparece riscada e com a situação, e há um total só das que valem. As entregas mostram também o que o cooperado trouxe e o que foi recusado, com o motivo.
- A **Prestação de Contas** não soma mais a base das contribuições canceladas e ganhou linhas para assinar.
- A nota do **Ponto de Equilíbrio** passa a dizer que todo custo com alocação **Proporcional (Rateio)** conta como fixo. A conta não mudou.
- Quando um relatório não pode ser gravado (pasta sem permissão, disco cheio), a tela explica o que fazer em vez de mostrar "Falha inesperada" com o texto técnico.
- O preço mínimo do **Planejamento** é sempre o menor que alcança a margem. Em alguns casos ele saía um pouco acima.

#### Sincronização entre estações

- O aviso ao preparar a adesão de uma estação dizia que o preço podia ser fixado de novo na outra. Só a Sede fixa preço.
- A adesão de uma estação nova não falha mais quando a Sede tem uma entrega corrigida (estornada e lançada de novo). Se o pacote estiver incompleto, a mensagem diz o que falta.
- Uma Sede que já era usada antes de ligar a sincronização volta a gravar depois de restaurar uma cópia. Antes, os lançamentos antigos eram dados como perdidos e a liberação era recusada para sempre.
- Uma estação com cópias protegidas por frase-senha consegue voltar à sincronização. Antes, a cópia de segurança obrigatória era dada como corrompida.
- Um pacote que não pôde ser gravado não conta mais como enviado.
- Só a Sede prepara adesão. Antes, um posto também podia, e o que a estação nova lançava parava nele e nunca chegava à Sede, sem aviso.
- Um posto que entra na rede depois de a Sede juntar versões iguais de um registro recebe as mudanças seguintes. Antes, abria um conflito que ninguém tinha causado, ou ficava esperando com o dado antigo.
- A Sede restaurada não fica mais sem saída quando dois postos devolvem versões diferentes de um lançamento que ela perdeu. **Aplicar eventos guardados** avisa e oferece deixar essas versões de fora, junto com o que depende delas; tudo sai na planilha de **Recomeçar em nova geração**, para relançar o que valer. Também passa a ser possível recuperar uma cópia feita com um conflito de sincronização ainda aberto.
- Depois de mudanças simultâneas no mesmo registro, uma estação podia terminar com outro valor, sem aviso. Agora o pacote e o comprovante da Sede dizem qual versão ficou valendo, e o posto a segue quando a Sede já recebeu tudo o que ele tem do registro. As exceções estão em `docs/offline-first.md`, em Limites conhecidos. Atualize todas as estações para a mesma versão.
- Depois de resolver um conflito, a estação volta a gravar normalmente. Antes, todo lançamento seguinte era recusado. Uma base que já ficou assim volta a funcionar no primeiro lançamento feito nesta versão.
- Um conflito já resolvido não volta mais como conflito novo na outra estação. Vale a decisão da Sede, e o conflito que ainda estava aberto num posto se fecha sozinho quando ela chega. Só uma mudança que a Sede ainda não viu abre nova pergunta, e nenhuma é descartada sem pergunta.
- O conflito avisa quando um dos lados excluiu o registro. Antes, aceitar esse lado apagava o registro sem aviso.
- A Sede restaurada de uma cópia anterior a um conflito volta a funcionar depois da recuperação com os postos. Antes, ficava só para consulta. Ainda fica assim em dois casos: quando ela já tinha recusado um lançamento de um posto (código repetido, por exemplo) e quando a cópia tem um conflito aberto e o posto mudou o registro depois.
- Resolver um conflito numa venda desta estação não impede mais o cancelamento dela.
- Os conflitos e as pendências da **Sincronização** mostram nomes em português, valores e datas no formato brasileiro e o nome do cooperado, do produto ou do comprador, em vez de códigos.
- Quando duas estações conferem a mesma entrega com quantidades diferentes, a decisão do conflito acerta também o estoque, em todas as estações. Antes, a entrega ficava certa e o saldo do produto podia ficar diferente em cada uma. O acerto aparece na auditoria.
- A conferência feita num posto e o estorno feito na estação principal, recebidos no mesmo pacote por outro posto, deixam de ser recusados.

#### Cópias de segurança

- Uma cópia danificada não conta mais como "em dia". O programa lê a mais nova até o fim; se estiver estragada, vale a anterior, e a cópia automática é refeita.
- Uma cópia de segurança antiga trazida de outro lugar (pendrive, e-mail, outro computador) não conta mais como "em dia". Vale a data gravada dentro da cópia, a mesma que a lista mostra. Antes valia a data do arquivo, e a cópia automática podia ficar até 7 dias sem ser feita. Uma cópia com data no futuro, feita com o relógio errado, também não conta.
- A limpeza das cópias automáticas só apaga as que foram feitas neste computador. Antes, uma cópia automática trazida de outro computador podia ser apagada sem aviso.
- Uma cópia de segurança feita em outro computador, mesmo recente, não conta mais como "em dia". Ela não guarda os dados daqui, e o aviso impedia a cópia automática. O mesmo vale para as cópias feitas antes de a estação aderir à Sede, quando os dados são trocados, e para as mais novas que a cópia restaurada. A tela avisa quando não reconhece nenhuma cópia dos dados atuais. Quem restaurou uma cópia numa versão anterior pode receber, uma vez, o pedido de fazer uma cópia nova.
- A coleta de lixo do Python passa a rodar só na thread da interface. Antes ela podia rodar durante a cópia de segurança e a restauração, em segundo plano, e destruir telas fechadas fora da thread do Qt, com risco de o programa fechar sozinho no meio da restauração.
- Duas cópias de segurança feitas no mesmo segundo não gravam mais uma por cima da outra. A segunda recebe o final "_2".
- O Nexotiva avisa e não fecha enquanto uma cópia de segurança está sendo gravada.
- Se o Windows não conseguir guardar a chave, **Proteger com Frase-senha** explica o que houve, em vez de deixar o cursor em espera.

#### Cadastros, datas e números

- A unidade de um produto não muda mais depois que ele entra num contrato, compromisso, coleta ou custo.
- É possível mudar a função de um administrador já inativo quando só resta um ativo.
- CPF, CNPJ e documento do comprador aceitam só os dígitos 0 a 9. Antes, um CPF digitado com dígitos de outros sistemas de escrita (arábicos, de largura total) passava na validação e escapava da checagem de duplicidade e da busca.
- Não é mais possível registrar um documento para cooperado, venda ou operação que não existe ou foi excluída.
- Colheita, venda, custo, liberação, fixação, entrega, devolução e contagem não aceitam mais data futura, e a liberação não pode ser anterior à entrega.
- Operador inativado continua na lista e pode ser reativado; restaurar uma cópia pela segunda vez no mesmo programa aberto volta a funcionar.
- A data digitada é gravada exatamente como foi escrita ou recusada com explicação; antes, `05/11/2026` podia virar outra data sem aviso. A roda do mouse não muda mais data, número ou lista de quem só está rolando a tela.
- Número com casas a mais, letras ou espaços no meio é recusado com explicação, em vez de arredondado ou adivinhado. Datas anteriores a 2000 são recusadas nos lançamentos.
- Cooperado sem data de ingresso continua sem data ao ser editado; custo de produto inativado pode ser corrigido; laudos e contratos mostram duas casas (99,96% não aparece mais como 100%).
- A colheita corrigida por quem não vê preços (perfil **Técnico**) mantém o preço gravado. Antes, a correção da quantidade apagava o preço e o total.
- Dois cooperados não podem mais ter o mesmo código interno.
- A colheita usa sempre a unidade do cadastro do produto. A colheita antiga em outra unidade ainda pode ser corrigida.
- O programa recusa revogação anterior à liberação, contribuição apurada duas vezes para a mesma operação, laudo ligado à entrega de outro produto ou cooperado, custos que somam mais do que o pagamento e lançamento conciliado marcado como ignorado.
- Um número com mais casas do que o campo guarda é recusado, em vez de arredondado sem avisar.
- Corrigir ou anular um custo, um lançamento ou uma colheita que outra pessoa mudou depois que a lista foi aberta não apaga mais a mudança dela, e o mesmo vale para o cooperado vinculado a um lançamento. O programa avisa, não grava e atualiza a lista.
- O mesmo vale para os cadastros de cooperado, produto, comprador e operador. Editar, inativar ou reativar sobre uma lista antiga não desfaz mais o que outra pessoa mudou no cadastro.
- Os dados da cooperativa e a escolha dos módulos seguem a mesma regra. Se outra pessoa gravou com a janela aberta, o programa avisa e mostra os dados atuais.

#### Auditoria

- A **Auditoria** passa a mostrar quem decidiu um conflito de sincronização e quem recuperou a identidade da estação. Antes, a linha saía como "sistema". As linhas antigas não mudam.
- A **Auditoria** mostra valores e quantidades no formato brasileiro. Antes, 500,25 kg aparecia como 500.250.
- A **Auditoria** mostra em português os códigos de vendas, títulos, custódia, contratos, documentos, coletas e qualidade (por exemplo, "A Pagar" em vez de "PAYABLE"). Os códigos internos da sincronização continuam como estão.
- A **Auditoria** diz quantos itens ficaram fora de uma lista longa ("e mais 2") e mostra todos os números no formato brasileiro.

#### Telas e avisos

- Com o programa aberto na virada do dia, a data no alto da tela muda, e **Auditoria** e **Análise Gerencial** passam a incluir o dia novo. Antes, o que era lançado depois da meia-noite ficava fora da lista, sem aviso.
- Sair da conta e escolher «Encerrar» na tela de login agora fecha o programa. Antes ele continuava aberto sem nenhuma janela, com a base em uso, e os últimos registros só passavam para o arquivo principal na próxima abertura.
- Ao atualizar uma lista, a escolha acompanha o registro. Antes, um lançamento novo no alto, ou um título pago que saía do filtro, deixava escolhido o registro de outra pessoa. **Revogar Autorização** e **Cancelar Título** passam a dizer de quem é.
- A janela que pede o motivo e outras que pedem um texto quebram a frase longa em linhas. Antes, elas podiam ficar mais largas do que a tela de um notebook.
- Nas telas de baixas e nas dicas das tabelas, observações, motivos, comprovantes, nomes e descrições aparecem como texto simples. Um texto com marcação (por exemplo <b>) não muda mais de cor nem de estilo.
- Os seletores de cooperado com busca (por exemplo, em **Relatórios**) não geram mais o aviso do Qt "inconsistent changes reported by source model" ao recarregar a lista. A busca digitada só é aplicada depois que a lista termina de mudar, sem risco de o filtro mostrar itens trocados.
- Os avisos mostram valores e quantidades no formato brasileiro ("R$ 999,00" e "1.250,0 kg", em vez de "R$ 999.00" e "1250.000 kg"), e as tabelas de recebimentos, custódia, reservas, operações e conta do cooperado passam a separar os milhares.
- Um campo numérico inválido é chamado pelo nome certo ("Valor monetário inválido", "Quantidade inválida", "Percentual inválido").
- Apertar Enter num formulário não cancela mais nem apaga o que foi digitado. Na **Contagem Física**, o Enter passa para o próximo produto.
- Em telas comuns de notebook (1366×768), a lista de **Títulos** mostra pelo menos cinco linhas; antes ficava quase escondida.
- Em janelas pequenas, os botões passam para a linha de baixo e a página rola, em vez de cortar ou sobrepor controles.
- Clicar no cabeçalho para ordenar por valor, quantidade ou data segue o número e a data. Antes, seguia o texto ("R$ 90,00" vinha depois de "R$ 1.000,00").
- O formulário de colheita não apaga mais o total digitado e pergunta quando o total não bate com quantidade × preço. O de lançamento pergunta antes de fechar com dados não gravados.
- Gravação confirmada nunca é apresentada como falha. Se só a tela não atualizar, o aviso diz "Gravado", e o formulário não reabre: antes, confirmar de novo duplicava venda, recebimento, caixa, custo ou colheita.
- Quando os dados não podem ser lidos, a tela mostra "—" e um aviso, em vez de zeros ou números antigos. Quando algo não é gravado, a tela sempre avisa, sem texto técnico.
- A tecla Tab sai das tabelas; código e data ordenam pelo valor; arquivo aberto no Excel ou no leitor de PDF gera um aviso claro; a planilha da Análise Gerencial traz datas de verdade.
- **Backup Rápido** e a espera depois de várias senhas erradas não travam mais a janela.
- A recusa de um caminho de arquivo é explicada em português e não mostra mais o caminho interno.
- Quando a leitura falha, nenhuma tela mantém a contagem antiga ("3 lançamentos exibidos", "1 registro") ao lado do aviso.
- Em **Compradores** e na regularização da unidade do estoque, se a lista não puder ser recarregada depois de gravar, a tela diz que já gravou. Reativar um comprador aparece na **Auditoria** como reativação.
- O motivo de uma correção, anulação ou cancelamento de coleta com menos de 3 letras é avisado antes de a janela fechar, sem perder o que foi escrito.
- O programa abre mesmo quando a pasta de instalação tem "%" no nome, e o cabeçalho mostra o nome novo da cooperativa quando só os módulos deixam de ser gravados.

### Segurança

- Nenhuma vulnerabilidade com identificador público (CVE) foi corrigida no código do Nexotiva nesta versão.
- A biblioteca `mako`, que vai no executável, passou da 1.4.1 para a 1.4.3, que corrige a CVE-2026-102991 (leitura de arquivo fora da pasta de modelos). O Nexotiva não usa a parte afetada. As demais bibliotecas são as mesmas da 0.9.4.
- Quem instala o Nexotiva a partir do código recebe a `cryptography` 50.0.0 ou mais nova. O mínimo anterior, 44.0.0, aceitava versões com falhas conhecidas; o executável já trazia a 51.0.1, sem nenhuma.
- Se o programa cair no meio de uma cópia ou restauração, a próxima abertura apaga o que ficou na pasta temporária. Antes, uma base inteira sem cifra podia ficar no computador para sempre, mesmo para quem usa cópia com frase-senha. A cópia que outra janela estiver fazendo não é tocada.
- Em **Documentos & Pendências**, cada perfil altera só os documentos dos registros com que trabalha. Antes, o **Financeiro** podia validar e remover documentos de cooperados. A tela explica por que o botão está apagado.
- O log técnico esconde a frase-senha com todas as palavras, também quando ela está entre aspas. Sem aspas, esconde até o fim da linha. Antes, só a primeira palavra era escondida.
- Para quem não pode ver vendas particulares, uma venda particular responde como a que não existe. A chave das cópias protegidas só é entregue a quem faz ou restaura cópias, e a senha e a frase-senha saem da memória da tela ao fim da restauração. Uma estação não pode mais assumir a identidade de outra.
- A trava de escrita do banco passa a reconhecer PRAGMA de escrita, VACUUM e ATTACH, e um "--" dentro de nome entre aspas duplas não esconde mais o resto da instrução.
- Nenhuma gravação pode mais sair na auditoria em nome de "administrador" sem alguém logado.
- Na **Auditoria**, uma tentativa de entrada com um nome que não existe guarda só o começo do que foi digitado, e o CPF fica coberto também na coluna e no filtro de operador.
- Um texto cadastrado não consegue mais colocar num PDF uma imagem guardada no computador. O PDF também passa a ser gerado quando o Windows não informa nenhuma tela.
- As senhas digitadas são apagadas quando a janela fecha, e sair da troca obrigatória de senha com Esc fica na **Auditoria**. Um erro inesperado no login vai para o log técnico, sem a senha.

### Projeto e código

- O executável passa a ser sempre compilado do zero. Antes, a geração podia aproveitar código compilado numa geração anterior.
- A verificação automática das bibliotecas passa a consultar também a base OSV. A do PyPI, usada até aqui, não tinha o aviso do `mako`.
- O código passa a ser publicado no repositório público `nexotiva`, com análise estática pelo CodeQL e avaliação contínua pelo OpenSSF Scorecard.
- O projeto recebeu o selo **passing** do [OpenSSF Best Practices](https://www.bestpractices.dev/projects/18466), mostrado no README.
- O Ruff passa a verificar também regras de segurança, datas sem fuso, tratamento de exceções e código morto, além do estilo.
- Fuzzing com o Atheris a cada pull request, sobre a leitura de CPF e CNPJ, de valores em reais e quantidades, e a validação de caminhos.
- Correção: a verificação que identifica instruções SQL de escrita deixa de levar tempo exponencial diante de comentários malformados (ReDoS apontado pelo CodeQL).
- Correção: a instalação pelo `requirements.txt` passa a trazer a biblioteca `cryptography`, usada na sincronização e nas cópias protegidas, e o `NOTICE` a cita.
- A exceção do Gitleaks nos testes vale só para as senhas sintéticas conhecidas; qualquer outro segredo genérico colado num teste volta a ser acusado.
- Os avisos nativos do Qt (por exemplo, timer criado em outra thread) passam a ir para o log técnico, com o mesmo filtro de dados sensíveis.
- O SECURITY.md registra que o log técnico grava a pilha das exceções já higienizada, para permitir o diagnóstico sem acesso à máquina.
- Cada arquivo-fonte passa a declarar o detentor dos direitos autorais e a licença Apache-2.0 (identificador SPDX), e um teste confere os arquivos novos.

## [0.9.4] — dezembro de 2026

Versão de testes, ainda não indicada para uso com dados reais de cooperativas. O banco fica na revisão `024_sale_ledger_sync_metadata`.

### Antes de atualizar

1. Faça e confira uma cópia de segurança em **Backup**.
2. Feche o Nexotiva em todas as estações.
3. Rode `Nexotiva.exe --migrate` na conta do Windows que usa a base e confira se termina sem erro.
4. Atualize **todas** as estações para a 0.9.4 antes de voltar a trocar arquivos de sincronização.

O passo a passo completo está no [roteiro de atualização](docs/atualizacao.md).

### Novidades

- **Recebimentos de vendas em parcelas ("baixas").** Cada recebimento vira um registro próprio. Duas estações podem receber a mesma venda sem conflito: os valores se somam. Recebimento a mais e possível duplicidade aparecem como **Conferir** em **Vendas → Baixas**.
- **Estorno de baixa.** Gestor ou Administrador pode estornar um recebimento informando o motivo. Quando houve dinheiro em caixa, o estorno lança a saída correspondente.
- **Saldo atestado.** Vendas parciais antigas, que não registravam quanto já foi recebido, ficam bloqueadas até um Gestor ou Administrador atestar o total recebido, com a origem da informação.
- **Primeiro uso.** A Configuração Inicial pede o nome da cooperativa, a cidade e a UF.

### Melhorias de uso

- Ao fechar pela janela, o Nexotiva pergunta se você quer sair e avisa que tudo já está gravado.
- Cancelar uma venda com itens pergunta antes de descartar; o botão padrão é "Não".
- A troca obrigatória de senha no primeiro acesso pede só a nova senha e a confirmação.
- **Operadores** mostra o último acesso também do administrador recém-criado.
- **Estoque**: as entradas, saídas e saldo deixaram de contar duas vezes a liberação de custódia.
- A linha selecionada nas tabelas fica destacada em verde forte, inclusive no Windows 11.
- Campos que apareciam cortados foram ajustados, e os formulários de colheita e de lançamento financeiro deixaram de ter rolagem lateral.
- Mensagens mais claras quando não há saldo para vender, quando falta um campo obrigatório e quando não há produto cadastrado.

### Correções

- **Dados ao fechar:** ao sair, o Nexotiva grava no arquivo principal do banco tudo o que estava pendente. Antes, uma cópia feita só do arquivo `.db` podia sair sem os lançamentos mais recentes.
- **Categorias financeiras entre estações:** no pareamento, a estação nova recebe as categorias padrão da estação que gerou o pacote de adesão, em vez de criar as suas. Antes, os lançamentos de caixa de uma estação nova podiam ficar parados na sincronização.
- **Sincronização:** eventos de tipos não reconhecidos ficam retidos para revisão, e não são aplicados nem descartados sem aviso. A tela de sincronização ganhou "Tentar aplicar de novo".
- Correções das auditorias de segurança de dezembro de 2026, incluindo controle de acesso por perfil, restauração de cópias e validação de arquivos importados.

### Segurança

- Nenhuma vulnerabilidade com identificador público (CVE) foi corrigida no código do Nexotiva nesta versão.
- Dependência de testes: `pytest` passa a exigir a versão 9.0.3 ou superior (CVE-2025-71176). Isso não afeta o executável distribuído.
