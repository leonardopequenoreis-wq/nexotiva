# Recebimento de produção em custódia

Abra **Recebimentos → Registrar entrega**. Selecione cooperado, origem e produto. Cadastre nova origem quando for necessário distinguir a unidade produtiva ou comunidade. Informe a data da entrega e escolha pesagem com bruto/tara ou medição direta. Datas futuras são recusadas, com tolerância de um dia para diferença de fuso. O registro aparece na fila **A conferir**. Uma proposta pendente tem comprovante provisório.

Administrador e gestor podem abrir a proposta e informar a quantidade aceita. A recusa total ou parcial exige motivo. Use **Todos os recebimentos** para consultar as decisões, o saldo em custódia e salvar o comprovante correspondente. O técnico pode registrar e consultar suas propostas.

Uma entrega recusada ou estornada aceita uma única correção (**Corrigir**). Se a correção também precisar ser refeita, corrija a própria correção; assim a cadeia fica rastreável.

## Posição em custódia

A aba **Posição em custódia** mostra o saldo guardado por produto e unidade, cooperado e origem (aceito menos liberado para venda), com o número de entregas e a data da última. Entregas pendentes, recusadas e estornadas ficam fora. Unidades diferentes nunca são somadas na mesma linha. Entregas em conciliação aparecem indicadas e ficam fora do saldo até a resolução. **Exportar posição** gera planilha com totais por produto, linhas por cooperado e origem e a lista de lotes. O técnico vê somente as entregas que registrou.

O saldo de cada cooperado é uma conta só, em `domain/custody.py`: soma do aceito nas entregas válidas menos as liberações ativas. A liberação (**Estoque → Custódia**) não passa do saldo do próprio cooperado. O estorno de uma entrega é recusado enquanto houver liberação que dependa dela; revogue a liberação antes. A liberação não pergunta de qual entrega o produto sai: na tela, sai primeiro da mais antiga.

O aviso **Confira a custódia** aparece quando a soma dos cooperados não bate com a custódia do estoque. As causas conhecidas são uma liberação feita em outra estação, por uma versão anterior a 25/12/2026, que não dá para ligar a um só cooperado (por exemplo, dois com o mesmo nome) e uma base anterior a esta regra, com liberação sem entrega. Nesse segundo caso, revogar a liberação acerta o saldo. A autorização fica só na estação onde foi lançada, mas a saída de estoque dela chega às outras com o identificador e o nome do cooperado: por ela, o saldo, o limite da liberação e a trava do estorno contam também o que outra estação liberou. A saída gravada antes de 25/12/2026 só tem o nome. Se ele não identifica um só cooperado, a liberação conta contra todos os que podem ser o dono, até ser revogada: libere na estação que a registrou. A revogação só se faz na estação que registrou a liberação. Enquanto as estações não trocam pacotes, uma não sabe o que a outra liberou: sincronize antes de liberar ou estornar.

## Comprovante

O comprovante traz o código curto (primeiros 8 caracteres do identificador) e o identificador completo, situação, titular, origem, produto, data da entrega, data e autor do registro, medição, quantidades aceita, recusada e liberada para venda, saldo em custódia na data de emissão, conferente, data da conferência, motivos, estorno quando houver, observação, data de emissão, campos de assinatura do cooperado e do conferente e a identificação da cooperativa cadastrada. É um comprovante interno de custódia e não substitui nota fiscal nem documento oficial. Reimprimir não cria operação nem altera a numeração.

O cooperado continua titular da produção. O UUID do recebimento identifica o lote. O saldo em custódia é registrado no conjunto de fatos do recebimento: quantidade aceita, autoria e data de conferência, e eventual devolução integral com autoria, motivo e data. A consulta deriva o saldo desses fatos e das liberações ativas. A decisão chega à outra base como uma única revisão causal, com a trilha local registrada na mesma transação. **Estornar** registra a devolução integral de um lote aceito, com motivo. Se a decisão estiver em conflito, a linha fica em conciliação até a resolução da sincronização.

## Estoque e registros anteriores

A migração 010 adiciona campos históricos anuláveis. A 011 adiciona origens e recebimentos. Mantenha a cópia verificada e atualize estações que trocam arquivos antes de processar as operações novas.

A tela de estoque avisa quando existem registros antigos com unidade ausente ou incompatível com o cadastro atual. O saldo operacional soma movimentações conhecidas na unidade atual. Depois da migração de uma base com histórico, todos os movimentos antigos ficam sem unidade. O administrador usa **Estoque → Posição de Saldos → Conferir unidade do histórico**: a lista mostra cada produto com a quantidade de registros sem unidade e o período. Escolha o produto, selecione a unidade que o documento mostra (a unidade do cadastro ou outra já registrada no histórico do produto), informe a evidência consultada e confirme a conferência. Todos os registros sem unidade daquele produto recebem a unidade em uma única operação, cada um com revisão de sincronização e auditoria próprias, ligadas pelo mesmo identificador de lote. Se a quantidade de registros mudou desde a abertura da lista, nada é gravado. Para um único registro, selecione-o no histórico e use **Informar a unidade do registro selecionado**. Grafias novas (por exemplo "quilo" para um produto em "kg") são recusadas para que o registro não fique fora de todos os saldos. Saídas legadas sem unidade impedem o uso do saldo em novas saídas ordinárias até a conferência. Saldos de grandezas diferentes exigem conferência física e acerto separado. Data técnica aparece identificada quando a data física está ausente.

Vendas recebidas por sincronização são canceladas na estação que as registrou, que possui a transação completa. Movimentos históricos de venda podem conter preço registrado nos antigos campos de custo. Preserve esse valor como legado de interpretação incerta. Saídas novas deixam o custo desconhecido quando ainda não há custo de estoque validado.

## Contrato da proposta para coleta offline

A proposta abaixo descreve a entrega a conferir. A operação desktop exige sessão autorizada. O app e seu transporte autenticado são etapas posteriores.

```json
{
  "schema_version": 1,
  "command_id": "f23a15cc-0b18-4dd1-81e5-9cdba23d9d10",
  "receipt_id": "7951b028-a73d-41a9-8732-741416a84272",
  "member_id": "4733c609-d8cc-4579-8754-eeeb231bfdde",
  "origin_id": "35bf8ef4-c274-419d-a01d-c9a188f95aab",
  "product_id": "f0cc5b74-ce6b-48ea-9a0f-5d771764d10e",
  "unit": "kg",
  "measurement_mode": "WEIGHED",
  "occurred_on": "2026-12-02",
  "gross_quantity": "120.000",
  "tare_quantity": "20.000"
}
```

Identificadores usam UUID v4 canônico. Quantidades têm até nove dígitos inteiros e três casas decimais em texto. Para `DIRECT`, forneça apenas `measured_quantity`. A unidade tem até 30 caracteres e a observação opcional tem até 500, ambas sem caracteres de controle. Uma proposta repetida com o mesmo identificador, conteúdo e operador devolve o estado já registrado. Conteúdo diferente exige nova proposta. Propostas são conciliadas por operação autenticada, com decisão e devolutiva separadas da confirmação técnica de envio.

Use **Corrigir** para registrar uma nova proposta ligada a uma entrega recusada ou estornada. A referência opcional `previous_receipt_id` identifica o recebimento anterior.

Uma devolutiva traz versão da entrega, situação, indicação de revisão, unidade, líquido, quantidade aceita e recusada, motivo e lote quando há entrada. O lote de exemplo pode ter 90 kg aceitos e 10 kg recusados. Esse cenário está coberto pelo serviço e pelo runner sintético. Homologação presencial depende do piloto.

## Correções concorrentes e totais de custódia

Se estações offline criarem correções da mesma entrega, toda a linhagem é verificada,
incluindo ramos com pais imediatos diferentes. Havendo mais de um registro pendente/aceito
na mesma linhagem, os registros ficam identificados como **Correções concorrentes** e seu
efeito no saldo é suspenso. Conferência positiva e comprovante ficam bloqueados. Os fatos
recebidos são preservados, sem escolha automática de vencedor pela ordem de chegada.

O conferente pode recusar uma duplicata pendente ou estornar uma duplicata aceita, com motivo,
auditoria e evento de sincronização. Quando resta um único ramo ativo, sua custódia volta a
ser apresentada. Conflitos causais continuam exigindo sua resolução própria antes do estorno.
Não crie outra correção de um ramo descartado se já houver outro ramo ativo da mesma entrega.

Fila, extrato e posição usam fotografia transacional consistente. Tela e planilha somam por
identificador do produto e unidade normalizada. O nome cadastral atual identifica os totais;
os lotes preservam o nome registrado na entrega. A aba “Por produto” inclui o UUID completo,
permitindo distinguir produtos mesmo após renomeação ou reutilização de nome.
