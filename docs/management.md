# Ferramentas de gestão profissional

## Análise Gerencial

Use a entrada **Análise Gerencial** para escolher um período de até 366 dias e atualizar os indicadores. O quadro compara o fluxo líquido com o intervalo anterior de mesma duração e mostra separadamente as vendas confirmadas na data comercial.

O gráfico apresenta entradas e saídas financeiras por mês. Clique em um mês ou use as setas do teclado para filtrar os lançamentos que explicam seus valores. A tabela mensal oferece os mesmos números do gráfico. Use **Mostrar todo o período** para remover a seleção mensal. Busca por descrição, categoria e identificador e filtro por tipo permitem conferir o resultado. A lista de lançamentos usa páginas de 250 registros.

O ranking apresenta despesas por categoria e faturamento por produto. Se os itens comerciais ainda estiverem incompletos na sincronização, a diferença entre o total das vendas e a composição dos itens fica identificada para conciliação.

A exportação Excel contém resumo, evolução mensal, composição e lançamentos identificados. Alterações no período exigem atualizar a análise antes da exportação. A permissão FINANCE_READ controla o acesso e SALES_READ controla a inclusão dos dados comerciais. A exportação exige REPORT_EXPORT.

## Planejamento

Use **Planejamento** para simular uma operação com quantidade, unidade, preço, custos, encargos percentuais, margem-meta, caixa inicial e prazos. O cálculo apresenta receita projetada, custos, resultado, margem, preço para a meta e quantidade de equilíbrio.

A agenda considera uma entrada no prazo de recebimento e um pagamento conjunto de custos e encargos no prazo informado. O capital adicional é o maior déficit dessa agenda depois de considerar o caixa inicial. Essas premissas ficam visíveis na tela e na planilha exportada. Operações com múltiplas parcelas precisam de cenários próprios.

Os encargos são definidos pelo analista para o cenário. O preço sugerido é verificado com as regras de arredondamento em centavos usadas no resultado. Custos fixos se referem ao montante atribuído à operação na quantidade informada. O equilíbrio depende de contribuição unitária positiva.

Use **Guardar cenário para comparar**, altere as premissas e calcule novamente. A comparação permanece durante a navegação do mesmo operador. Um novo login limpa as premissas e os cenários. Ao alterar uma premissa, calcule novamente para exportar valores atualizados. COSTS_READ controla o cálculo e REPORT_EXPORT controla a exportação.

## Precisão e desempenho

Os cálculos financeiros usam Decimal e quantidades com até três casas. A conversão para dimensões inteiras do gráfico ocorre somente na pintura. A análise abre uma transação de leitura SQLite para que os totais e a composição comercial representem a mesma fotografia.

As consultas gerenciais usam lotes e evitam consultas por linha. Filtros e paginação reaproveitam a fotografia carregada. O teste de consulta mede o número de consultas, com limite independente do número de linhas. Desempenho temporal e uso de memória devem ser medidos no volume e equipamento do piloto.

## QA automatizada

Os testes exercitam os módulos pelos serviços e pela navegação Qt, com dados sintéticos. Há casos de renderização em 980×620, 1280×720 e 1440×900, nomes acessíveis dos campos, gráfico vazio, teclado, seleção de mês, busca, paginação de 250/251 registros, atualização do período, troca de operador e exportação.

Os testes de domínio cobrem precisão, metas de margem, encargos arredondados, datas relativas de caixa, quantidades inválidas e valores não finitos. A conciliação compara as séries do gráfico e os lançamentos de origem.

Use scripts/run_synthetic_tests.py com o Python externo autorizado, PYTHONPATH removido e QT_QPA_PLATFORM=offscreen. No Windows, escolha um diretório temporário exclusivo curto dentro de C:/CooperaQA para que as árvores descartáveis dos testes de confinamento respeitem o limite de caminho. Preserve os logs fora da árvore interna removida pelo runner.
