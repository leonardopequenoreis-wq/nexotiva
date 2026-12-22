# Notas de versão do Nexotiva

Este arquivo resume, para quem usa o Nexotiva, o que muda em cada versão e o que fazer ao atualizar. A numeração segue o [Versionamento Semântico](https://semver.org/lang/pt-BR/): `MAJOR.MINOR.PATCH`. O histórico das versões 0.1 a 0.9 está no [roadmap](docs/roadmap.md).

## [Não lançado]

- O código passa a ser publicado no repositório público `nexotiva`, com análise estática pelo CodeQL e avaliação contínua pelo OpenSSF Scorecard.
- O projeto recebeu o selo **passing** do [OpenSSF Best Practices](https://www.bestpractices.dev/projects/18466), mostrado no README.
- O Ruff passa a verificar também regras de segurança, datas sem fuso, tratamento de exceções e código morto, além do estilo.
- Fuzzing com o Atheris a cada pull request, sobre a leitura de CPF e CNPJ, de valores em reais e quantidades, e a validação de caminhos.
- Correção: a verificação que identifica instruções SQL de escrita deixa de levar tempo exponencial diante de comentários malformados (ReDoS apontado pelo CodeQL).
- Correção: CPF, CNPJ e documento do comprador aceitam só os dígitos 0 a 9. Antes, um CPF digitado com dígitos de outros sistemas de escrita (arábicos, de largura total) passava na validação e escapava da checagem de duplicidade e da busca.
- Correção: a coleta de lixo do Python passa a rodar só na thread da interface. Antes ela podia rodar durante a cópia de segurança e a restauração, em segundo plano, e destruir telas fechadas fora da thread do Qt, com risco de o programa fechar sozinho no meio da restauração.
- Venda com recebimento registrado nesta estação não pode mais ser cancelada antes do estorno das baixas (decisão de 21/12/2026). A tela mostra o valor recebido e explica que um Gestor ou Administrador estorna as baixas em **Baixas**; depois disso, o cancelamento fica liberado. Vale também para a venda criada como **Pago Integralmente**.
- Correção: nas telas de baixas e nas dicas das tabelas, observações, motivos, comprovantes, nomes e descrições aparecem como texto simples. Um texto com marcação (por exemplo <b>) não muda mais de cor nem de estilo.
- Correção: as 12 categorias financeiras padrão deixam de ser criadas numa simples consulta (inclusive pelo perfil Consulta). Elas são criadas no primeiro lançamento, baixa com caixa, estorno ou geração da adesão, com registro na auditoria.
- Correção: a data de recebimentos, estornos e lançamentos de caixa não pode ser futura nem anterior à venda ou à baixa estornada. A tela avisa quando a data cai num mês anterior. A trava de mês fechado fica para depois do piloto (decisão de 21/12/2026).
- Segurança: a trava de escrita do banco passa a reconhecer PRAGMA de escrita, VACUUM e ATTACH, e um "--" dentro de nome entre aspas duplas não esconde mais o resto da instrução.
- Segurança: a exceção do Gitleaks nos testes vale só para as senhas sintéticas conhecidas; qualquer outro segredo genérico colado num teste volta a ser acusado.
- Diagnóstico: os avisos nativos do Qt (por exemplo, timer criado em outra thread) passam a ir para o log técnico, com o mesmo filtro de dados sensíveis.
- Correção: a importação de extrato OFX ou CSV com valor gigante, data impossível ou CSV malformado mostra uma mensagem clara em vez de "Erro inesperado". Valores do extrato aceitam só os dígitos 0 a 9 e respeitam o teto do caixa. Novo alvo de fuzzing para os extratos.
- Novo em **Baixas**: **Compensar estorno duplicado**. Quando a mesma baixa é estornada em duas estações e as duas lançam a saída no caixa, um Gestor ou Administrador lança, com motivo e registro na auditoria, a entrada que compensa a saída a mais. O alerta "Baixa estornada mais de uma vez" passa a aparecer só quando há saída de caixa a compensar.
- Segurança: o SECURITY.md registra que o log técnico grava a pilha das exceções já higienizada, para permitir o diagnóstico sem acesso à máquina.
- Correção: os seletores de cooperado com busca (por exemplo, em **Relatórios**) não geram mais o aviso do Qt "inconsistent changes reported by source model" ao recarregar a lista. A busca digitada só é aplicada depois que a lista termina de mudar, sem risco de o filtro mostrar itens trocados.
- Cada arquivo-fonte passa a declarar o detentor dos direitos autorais e a licença Apache-2.0 (identificador SPDX), e um teste confere os arquivos novos.
- Novo em **Cópias de Segurança**: **Proteger com Frase-senha**. A cópia passa a sair cifrada e só abre neste computador ou com as 7 palavras de uma folha de recuperação impressa. A proteção é opcional e vem desligada; sem ela, o programa avisa antes de gravar no pendrive. Versões anteriores do Nexotiva não abrem uma cópia protegida.
- Correção: o botão **Registrar entrega**, em **Recebimentos**, volta a abrir o formulário. Antes, o clique não fazia nada; só funcionavam o atalho Ctrl+N e o botão da tela **Produção**.
- Correção: os avisos mostram valores e quantidades no formato brasileiro ("R$ 999,00" e "1.250,0 kg", em vez de "R$ 999.00" e "1250.000 kg"), e as tabelas de recebimentos, custódia, reservas, operações e conta do cooperado passam a separar os milhares.
- Correção: um campo numérico inválido é chamado pelo nome certo ("Valor monetário inválido", "Quantidade inválida", "Percentual inválido").
- Correção: não é mais possível registrar um documento para cooperado, venda ou operação que não existe ou foi excluída.
- Correção: apertar Enter num formulário não cancela mais nem apaga o que foi digitado. Na **Contagem Física**, o Enter passa para o próximo produto.
- Correção: em telas comuns de notebook (1366×768), a lista de **Títulos** mostra pelo menos cinco linhas; antes ficava quase escondida.
- O programa abre mais rápido, mostra o aviso "Abrindo Nexotiva…" enquanto carrega e não pisca mais janelas soltas na abertura.
- Relatórios de períodos longos são gerados em segundo plano: a janela continua respondendo até o fim. O tempo de geração é o mesmo, e ainda não há botão para cancelar.
- Correção: em janelas pequenas, os botões passam para a linha de baixo e a página rola, em vez de cortar ou sobrepor controles.
- As barras de rolagem ficaram visíveis, inclusive a horizontal e a do menu lateral, e as caixas de seleção perderam a borda dupla.
- Correção: o histórico de **Entradas e saídas** do estoque segue a data mostrada na tela, e não a hora em que o registro foi feito.
- Correção: a liberação de custódia não passa mais do saldo do próprio cooperado. Antes, era possível liberar em nome de uma pessoa o produto guardado para outra.
- Correção: uma entrega com produto já liberado para venda só pode ser estornada depois de revogar a liberação. Antes, a custódia ficava negativa e o produto continuava à venda. Se a sua base já tem esse caso, revogue a liberação em **Estoque → Custódia**.
- Correção: **Recebimentos**, a **Posição em custódia**, a planilha e o comprovante passam a descontar o que já foi liberado. A posição avisa quando a soma dos cooperados não bate com o estoque.
- Correção: ao registrar a entrega a partir da **Produção**, uma origem ainda não cadastrada fica em branco, com aviso. Antes, o sistema escolhia outra origem do cooperado sem avisar.
- Correção: em **Entradas e saídas**, o estorno de recebimento aparece como saída, em vermelho.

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
