# Roteiro de atualização de uma instalação existente

Este roteiro serve para quem já usa uma versão anterior do Nexotiva (antigo COOPERA) e vai passar para a versão atual, que usa o esquema `024_sale_ledger_sync_metadata`. Siga as etapas do seu caso, na ordem.

O roteiro foi ensaiado numa **cópia** de uma base real que estava no esquema `004_production_costs`. O ensaio está descrito no fim deste documento. O ensaio não substitui a sua conferência: compare sempre os números com os seus cadernos e documentos.

## Qual caminho seguir

| A base vem de | O que fazer |
|---|---|
| **0.9.4** (esquema `024_sale_ledger_sync_metadata`) | Etapas 1, 2 e 5. O esquema é o mesmo: a versão nova abre a base direto, sem `--migrate`, e as etapas 3 e 4 não se aplicam. Não pule **Conferir Números**, na etapa 5 |
| Qualquer versão anterior | Todas as etapas, na ordem |

Se não souber de qual versão a base vem, abra a versão nova depois da etapa 1. A janela **"Incompatibilidade de Esquema do Banco de Dados"** quer dizer que a base é mais antiga: siga todas as etapas.

## Antes de começar

- Reserve um momento em que ninguém precise lançar nada no computador.
- Tenha em mãos os documentos de estoque (cadernos, notas, fichas) para conferir as unidades e os saldos.
- Use a **mesma conta do Windows** que costuma abrir o programa. Os dados ficam na pasta dessa conta: `%LOCALAPPDATA%\COOPERA\coopera.db`.
- Para proteger os dados no computador (conta do Windows para cada pessoa, BitLocker, aviso "Proteção da pasta de dados"), veja [Como proteger os dados do Nexotiva no computador](seguranca_do_computador.md).
- Se houver outras estações que trocam pacotes de sincronização com esta, atualize **uma de cada vez** e não troque pacotes enquanto as versões estiverem diferentes.
  - Uma estação ainda na 0.9.4 recusa o pacote da versão nova com a mensagem **"Estrutura de pacote inválida: esperado ['batch.json', 'manifest.json'], recebido ['manifest.json', 'relay.json']"**. O arquivo não está estragado e nada foi gravado: atualize essa estação e importe de novo.

## Etapa 1. Guardar uma cópia de segurança

A versão nova **não abre** uma base de esquema anterior, então a cópia precisa ser feita **antes** de instalar a versão nova.

1. Feche o programa em todas as janelas. Confira no Gerenciador de Tarefas que não sobrou nenhum `Nexotiva.exe` ou `COOPERA.exe` aberto.
2. Se a versão antiga tiver o menu **Cópias de Segurança**, use **Escolher Destino / Pendrive...** para gerar um arquivo `.coopera-backup`.
3. Copie também o próprio arquivo da base. Com o programa fechado, copie a pasta `%LOCALAPPDATA%\COOPERA` inteira para um pendrive ou outra pasta, com a data no nome, por exemplo `COOPERA-antes-da-atualizacao-2026-12-04`. Se existirem `coopera.db-wal` e `coopera.db-shm` junto do `coopera.db`, eles precisam ir juntos.
4. Confira a cópia: o tamanho do `coopera.db` copiado deve ser igual ao do original. Para conferir com mais rigor, compare a impressão digital dos dois arquivos:

   ```powershell
   Get-FileHash "$env:LOCALAPPDATA\COOPERA\coopera.db" -Algorithm SHA256
   ```

   Rode o mesmo comando sobre a cópia. Os dois códigos têm de ser iguais.
5. Guarde a cópia fora do computador (pendrive) até terminar todas as etapas e conferir os saldos.

**Não continue sem a cópia conferida.** Ela é o único caminho de volta se algo der errado.

## Etapa 2. Instalar e atualizar a base

1. Instale ou descompacte a versão nova (`Nexotiva.exe`, que vem em `Nexotiva-Windows.zip`).
2. Se a base vem da 0.9.4, abra o programa normalmente e vá para a etapa 5. Numa base mais antiga, ao abrir a versão nova aparece a mensagem **"Incompatibilidade de Esquema do Banco de Dados"** e o programa fecha. Isso é esperado: ele não mexe na base sem ordem explícita.
   - A mensagem manda rodar `Nexotiva.exe --migrate`, que é o comando do passo seguinte.
3. Com o programa fechado, abra o PowerShell na pasta onde está o `Nexotiva.exe` e rode:

   ```powershell
   .\Nexotiva.exe --migrate | Out-Host; $LASTEXITCODE
   ```

4. Aparecem algumas linhas que começam com `INFO`, uma para cada etapa da atualização. Elas são normais, mesmo que apareçam em vermelho ou com a palavra `NativeCommandError` (isso acontece no PowerShell quando se acrescenta `2>&1` ao comando). O resultado certo termina com uma linha parecida com `Banco de dados Nexotiva provisionado/migrado: 004_production_costs -> 024_sale_ledger_sync_metadata` e o número **0**.
   - O primeiro nome é a versão que a base tinha; o segundo tem de ser `024_sale_ledger_sync_metadata`.
   - Se aparecer um número diferente de 0, **não abra o programa**. Anote a mensagem e veja "Se algo der errado".
   - Rodar o comando de novo numa base já atualizada não muda nada: a linha mostra `024_sale_ledger_sync_metadata -> 024_sale_ledger_sync_metadata` e o número 0.
5. Se a janela "Incompatibilidade de Esquema" ainda estiver aberta de alguma tentativa anterior, feche-a antes de rodar o comando.
6. A migração não apaga registros. Ela cria tabelas novas (sincronização, recebimento, tentativas de acesso) e campos novos, que ficam vazios nos registros antigos.
7. Se a base tiver dois cooperados ativos com o mesmo CPF, a migração para e mostra só os dígitos finais do CPF. Nenhum cooperado é apagado, mas as etapas anteriores da atualização podem já ter ficado aplicadas (no SQLite, a atualização não garante desfazer a mudança de estrutura quando uma etapa para), e a versão antiga deixa de abrir a base. Volte a cópia da etapa 1, corrija o cadastro duplicado na versão antiga e repita.

## Etapa 3. Criar o administrador

Abra o `Nexotiva.exe` normalmente.

- **Base que veio de uma versão sem controle de acesso** (anterior à `005`): não há usuários, e aparece a tela **Configuração Inicial**. Preencha **Nome da Cooperativa**, **Nome Completo do Responsável**, **Nome de Usuário (Login)** e **Senha de Acesso** (mínimo de 10 caracteres), confirme a senha e clique em **Criar Administrador e Iniciar**.
  - Anote a senha em lugar seguro. Não há recuperação de senha sem outro administrador.
- **Base que já tinha usuários**: entre com um administrador que já existia.
- Se aparecer **"Inconsistência Administrativa Crítica"**, a base tem usuários mas nenhum administrador ativo. Pare e peça suporte; não tente contornar.

## Etapa 4. Conferir a unidade do histórico de estoque

**Esta etapa é obrigatória quando a base já tinha movimentações de estoque.**

As versões antigas não guardavam a unidade (kg, litro, saca…) em cada movimentação. Depois da migração, todas as movimentações antigas ficam **sem unidade**. Enquanto elas não forem conferidas:

- o saldo desses produtos aparece como **0** na tela de estoque, com o aviso de registros antigos sem unidade;
- as **saídas** desses produtos ficam bloqueadas.

Os registros **não se perderam**: eles só ficam fora da conta até alguém confirmar a unidade.

Como conferir, entrando como administrador:

1. No menu lateral, abra **Estoque** → aba **Posição de Saldos** → **Conferir unidade do histórico**.
2. A lista mostra cada produto com a quantidade de registros sem unidade e o período.
3. Escolha um produto e selecione a unidade **que o documento mostra** (a do cadastro ou outra já usada no histórico daquele produto).
4. Informe a evidência consultada, por exemplo "caderno de estoque 2025, folhas 3 a 7".
5. Marque a caixa **"Conferi que os N registros de … estão na unidade escolhida"** e clique em **Regularizar produto**. Sem a caixa marcada, nada é gravado.
6. Repita para cada produto da lista, até ela ficar vazia. Depois clique em **Fechar**: a tela de estoque se atualiza e o aviso de registros sem unidade some.

Se um único registro tiver unidade diferente dos demais, selecione-o no histórico e use **Informar a unidade do registro selecionado**. Detalhes em [receiving.md](receiving.md).

Não escolha uma unidade "porque parece certa". Se o documento não mostra a unidade, deixe o produto pendente e decida com quem lançou.

## Etapa 5. Conferir os saldos

**Recebimentos de vendas (revisões 021 a 024)**

- Antes de trocar arquivos, atualize **todos** os computadores para a mesma versão (esquema `024_sale_ledger_sync_metadata`). Um computador com versão anterior a esta pode não reconhecer baixas, estornos ou conferências e recusá-los de vez, o que pode deixar o caixa sem a baixa correspondente: por isso, não troque arquivos com ele antes de atualizá-lo. A partir desta versão, um registro de tipo ainda desconhecido (vindo de uma versão futura) fica **aguardando**, junto com os seguintes da mesma estação, com o aviso “Versão mais nova: atualize esta estação”. Ele não pode ser descartado. Depois de atualizar, abra **Sincronização** e use **Tentar aplicar de novo** nas pendências. A verificação foi feita em bases sintéticas.
- Em uma venda nova, escolha **Aguardando Pagamento** e registre cada parcela em **Pagamento**. Cada recebimento vira uma linha própria no livro de **Baixas** da venda, e o recebido é a soma dessas linhas. Uma venda nova criada como **Pago Integralmente** já grava uma baixa do total, sem lançamento no caixa (lance a entrada no caixa como de costume, se for o caso); se o pagamento não se confirmar, estorne essa baixa.
- Dois computadores podem receber a mesma venda sem trocar arquivos: as baixas se somam, sem conflito. Se a soma passar do total, a venda aparece como **Conferir** ("Recebido a mais"), não aceita novas baixas e mostra o valor excedente. Se duas baixas tiverem o mesmo valor e a mesma data em computadores diferentes, aparece "Possível duplicidade". Com mais de duas baixas suspeitas, ao conferir, o sistema pergunta com qual delas comparar e mostra a estação de cada uma.
- Se uma estação cancelar a venda enquanto outra recebia, a venda cancelada aparece como **Conferir** ("Venda cancelada com recebimento registrado"): estorne a baixa em **Baixas**. Na própria estação, a venda com baixa ativa não pode ser cancelada: estorne as baixas antes.
- Se a mesma baixa for estornada em duas estações com saída no caixa nas duas, aparece "Baixa estornada mais de uma vez": um Gestor ou Administrador usa **Compensar estorno duplicado** em **Baixas**, em uma estação só. Estorno duplicado sem saída de caixa não muda o caixa nem o recebido e não gera alerta.
- Para resolver, um Gestor ou Administrador abre **Baixas**: **Estornar baixa** (com motivo; se a baixa entrou no caixa, sai junto um lançamento "Estorno de recebimento") ou **Conferido: são pagamentos diferentes**. Nada é apagado.
- Em **Títulos**, “A conferir” indica que o valor não entra no total confirmado. Uma venda parcial antiga, sem saldo confirmado, fica bloqueada até um Gestor ou Administrador usar **Atestar saldo antigo** em **Baixas**: a tela mostra o total, as entradas de caixa que citam a venda (a soma pode incluir baixas já estornadas) e a auditoria das baixas antigas, no horário local, e pede o total recebido, a origem e o motivo. O valor não vem preenchido: digite o total conferido nos documentos. Enquanto a venda não for atestada, o livro de **Baixas** mostra "Recebido: a conferir · Saldo: a conferir", e a origem e o motivo do atestado aparecem ao passar o mouse sobre a linha. Se a venda já tem baixas no livro (por exemplo, depois de estornar um atestado errado), informe o total recebido até hoje com essas baixas incluídas: o sistema não as soma de novo. Venda com conflito de sincronização aberto só pode ser atestada depois de resolvido o conflito. Do mesmo modo, venda com "Possível duplicidade" ainda não conferida só pode ser atestada depois de estornar a duplicata ou confirmar que são pagamentos diferentes. Não recrie a venda nem cobre o total.


Depois da etapa 4, compare o saldo de **cada produto** em **Estoque → Posição de Saldos** com o seu controle em papel.

- Os saldos devem bater com as entradas menos as saídas registradas antes da atualização.
- As quantidades aparecem no formato brasileiro, com vírgula nas casas decimais e ponto nos milhares: `1.250,5 kg` quer dizer mil duzentos e cinquenta quilos e meio.
- Se não baterem, **não faça ajuste ainda**. Primeiro confira se a unidade escolhida na etapa 4 estava certa. A conferência de unidade grava auditoria e não há botão para desfazê-la; uma unidade errada se corrige com orientação de suporte, a partir da cópia da etapa 1, se necessário.
- Confira também, por amostra, cooperados, vendas e lançamentos financeiros: as quantidades devem ser as mesmas de antes.

### Conferir Números

**Faça esta conferência em toda base que veio da versão 0.9.4 ou anterior.** Aquelas versões deixavam gravar alguns erros que a atual impede. A atualização não os corrige sozinha, porque só os seus documentos dizem o que aconteceu.

1. Entre como Administrador ou Gestor e abra **Auditoria → Conferir Números**. Nada é alterado.
2. Se aparecer "Tudo confere", siga em frente.
3. Se aparecerem pontos para verificar, trate cada um com os documentos na mão:

| O que aparece | O que houve | O que fazer |
|---|---|---|
| "… com preço fixado, mas só … entregues" ou "os cooperados somam …, o estoque em custódia tem …" | Foi liberado mais produto do que o cooperado tinha entregado | Se a entrega aconteceu e não foi lançada, lance-a em **Recebimentos**. Se a liberação estava errada, cancele o título do cooperado em **Financeiro → Títulos** (o preço é cancelado junto) e depois revogue a liberação em **Estoque → Custódia** |
| "Venda cancelada …: voltaram ao estoque … a mais" | O cancelamento devolveu mais do que tinha saído | Faça uma **Contagem Física** do produto em **Estoque** |
| "o comprador devolveu … a mais do que recebeu" | A devolução foi lançada com quantidade maior que a entregue | Faça uma **Contagem Física** do produto em **Estoque** |
| Título em aberto de um preço cancelado | O preço foi cancelado, e o valor a pagar ficou | Cancele o título em **Financeiro → Títulos** |
| Outro ponto | A própria mensagem diz quais números não batem | Se ela indicar o que fazer, siga-a. Se não indicar, não ajuste por conta própria: guarde a cópia de segurança e peça suporte |

Se parte do que foi liberado já foi vendida, o programa não deixa revogar a liberação. Nesse caso, lance a entrega que faltou ou peça suporte.

Depois da Contagem Física, o estoque fica certo, mas a linha da venda antiga **continua aparecendo** na conferência, porque ela conta o que ocorreu naquela venda. Anote a data da contagem e siga em frente.

Só depois de os saldos baterem, volte a usar o programa no dia a dia.

### Itens de venda antigos sem unidade

As vendas antigas também não tinham unidade em cada item. Elas continuam listadas e com os valores certos. O efeito aparece só em **Indicadores**: para um produto com venda antiga no período escolhido, a quantidade vendida antiga não entra na conta e o **ponto de equilíbrio** aparece como "Revisar unidade". A receita não muda.

Decisão do responsável pelo produto em 7/12/2026: "Deixar como está". Não há tela para conferir a unidade de itens de venda antigos, e nada gravado é alterado: eles continuam sem unidade, com o valor certo na receita. O ponto de equilíbrio desses períodos segue como "Revisar unidade". Se um dia ele for necessário, uma conferência própria pode ser criada depois.

## Etapa 6. Ativar a sincronização (só se for usar)

Se este computador vai trocar dados com outras estações:

1. Faça uma **nova cópia de segurança**, agora pelo menu **Cópias de Segurança** da versão nova (**Criar na Pasta Padrão** ou **Escolher Destino / Pendrive...**).
2. Abra o menu **Sincronização** e clique em **Ativar Sincronização**.
3. Aparece a mensagem "Sincronização ativada nesta estação." Depois de fechá-la, confira que o painel mostra **Geração ativa** com um código, e não "Não ativada" nem "Recuperação necessária".
4. Para incluir outra estação, clique em **Mostrar ações avançadas** e use **Preparar adesão de estação** aqui e **Aderir com código** na outra. Veja [offline-first.md](offline-first.md).

Se o computador trabalha sozinho, não é preciso ativar a sincronização.

## Se algo der errado

| Situação | O que fazer |
| --- | --- |
| A migração terminou com número diferente de 0 | Não abra o programa. Guarde a mensagem. A base pode ter ficado parcialmente atualizada: volte a cópia da etapa 1 (programa fechado, copie os arquivos de volta para `%LOCALAPPDATA%\COOPERA`) e peça suporte. |
| A migração parou por CPF duplicado | Nenhum cooperado foi apagado. Volte a cópia da etapa 1, corrija o cadastro na versão antiga e repita. |
| O programa continua mostrando "Incompatibilidade de Esquema" | A migração não rodou nesta base. Confira se usou a mesma conta do Windows e se o programa estava fechado. |
| Aparece "Arquivo de Dados Danificado" e o programa segue para o login | Não lance nada novo. Entre com o administrador e restaure a última cópia boa em **Cópias de Segurança**. A base danificada fica guardada na pasta `recovery`. |
| Aparece "Arquivo de Dados Danificado" e o programa fecha | Não apague nada. Siga os passos da mensagem: mover o arquivo para outra pasta, abrir o programa, criar a base e um administrador e restaurar a última cópia boa. Os usuários e as senhas voltam com ela. |
| Estoque zerado depois de atualizar | Falta a etapa 4. |
| Saldo diferente do papel depois da etapa 4 | Veja a etapa 5; não lance ajuste antes de entender a diferença. |
| Precisa voltar à versão antiga | Com o programa fechado, recoloque a cópia da etapa 1 e reinstale a versão antiga. Tudo o que foi lançado depois da atualização se perde nesse caso. |

Uma cópia `.coopera-backup` feita numa versão antiga pode ser restaurada na versão nova pelo menu **Cópias de Segurança → Selecionar Arquivo .coopera-backup...**: o programa confere a cópia e a atualiza numa área separada antes de substituir a base. Depois da restauração as unidades do histórico precisam ser conferidas de novo (etapa 4).

O contrário não vale para as cópias protegidas: uma cópia feita com **Proteger com Frase-senha** só abre nas versões que têm esse recurso. Atualize todos os computadores antes de ligar a proteção.

## Como este roteiro foi ensaiado

Em 4 de dezembro de 2026, numa cópia de uma base real no esquema `004_production_costs`, em pasta descartável e sem tocar na base original:

- a versão nova recusou a base antiga com a mensagem de incompatibilidade; o comando `--migrate` terminou com a linha `004_production_costs -> 011_receiving` e saída 0; depois disso o programa aceitou a base;
- a migração `004` → `011` terminou sem erro, sem nenhum registro perdido ou alterado, sem violação de chave estrangeira e sem CPF ativo duplicado;
- a base não tinha usuários, e o administrador foi criado pelo mesmo serviço da tela **Configuração Inicial**;
- antes da etapa 4, três produtos mostravam saldo **0** com unidade pendente; depois da conferência, os saldos ficaram iguais aos calculados diretamente das movimentações antigas;
- a sincronização foi ativada e a varredura de valores numéricos não encontrou problemas.

No mesmo dia, as etapas 2 e 3 foram repetidas com o `Nexotiva.exe` compilado a partir deste código, sobre outra cópia da mesma base. Resultados:
- abrir o programa mostrou a janela "Incompatibilidade de Esquema do Banco de Dados";
- `--migrate` terminou com o número 0;
- repetir o comando não mudou nada;
- abrir de novo mostrou a janela "Configuração Inicial — Nexotiva".

Em seguida, numa terceira cópia, as etapas 2 a 6 foram feitas **pelas telas do executável**, na ordem deste roteiro:
- administrador criado na Configuração Inicial;
- aviso de 11 registros sem unidade em 3 produtos;
- conferência produto a produto, com a caixa de confirmação;
- saldos `215,0`, `100,0` e `10,0 kg`, iguais ao cálculo independente;
- cópia de segurança na pasta padrão;
- sincronização ativada.

Na base resultante: integridade ok, 0 registros sem unidade, uma geração ativa, as mesmas contagens de cooperados, produtos, vendas e lançamentos, e uma entrada de auditoria para o administrador, para cada um dos 11 registros conferidos e para a cópia de segurança.

Em 25 de dezembro de 2026, o caminho foi repetido pelas telas do `Nexotiva.exe` da versão 0.10.0, com bases sintéticas:
- uma base criada na 0.9.4 abriu direto, sem `--migrate`, com o mesmo conteúdo de antes, e **Conferir Números** apontou os erros antigos que ela trazia;
- uma base no esquema `004_production_costs` passou para o `024_sale_ledger_sync_metadata` com `--migrate` e o número 0; depois das etapas 3 e 4, o saldo de cada produto ficou igual à soma das entradas antigas.

**Limitações do ensaio:**
- O executável não estava assinado e não foi testado em outro computador nem por outra conta do Windows.
- Não incluiu a restauração de cópias `.coopera-backup` antigas sobre essa base, nem a adesão de uma segunda estação.
- Vale para aquela base e esta versão do código.
