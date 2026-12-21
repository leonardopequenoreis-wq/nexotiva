# NEX-BRAND-002 v0.1 — Manual de Identidade Visual da Nexotiva

**Documento:** `NEX-BRAND-002`  
**Versão:** `v0.1` (Etapa 1 — Entrega para revisão e aprovação humana no **Gate G2**)  
**Data:** 01/12/2026  
**Documento vinculante de origem:** `NEX-BRAND-001 v0.2` (Gate G1 aprovado com `DEC-01`–`DEC-05`)  
**Status de marca registrada:** nome oficial **Nexotiva** sem símbolo de marca registrada até eventual concessão formal pelo INPI.

> [!IMPORTANT]
> **Escopo desta entrega (Gate G2):** este manual e os **8 ativos vetoriais SVG mestres** vinculados abaixo constituem a especificação visual e normativa oficial da marca **Nexotiva**. Nenhuma alteração foi realizada no código-fonte, dependências ou repositório da aplicação. A incorporação ao código (`Etapa 2`) ocorrerá somente após aprovação explícita do **Gate G2**.

---

## Prancha de Inspeção dos 8 Ativos Vetoriais Mestres (Renderização Real `PySide6.QtSvg`)

### Catálogo de arquivos vetoriais mestres (Gate G2)
Todos os ativos abaixo são de autoria original do projeto (licença Apache-2.0, zero dependências externas, zero filtros raster) e compartilham a mesma geometria Bézier unificada:

1. [nexotiva_symbol.svg](../../src/coopera/presentation/assets/brand/nexotiva_symbol.svg) — Símbolo isolado colorido (`128×128`)
2. [nexotiva_logo_horizontal.svg](../../src/coopera/presentation/assets/brand/nexotiva_logo_horizontal.svg) — Logotipo horizontal compacto para cabeçalho da UI (`380×96`)
3. [nexotiva_logo_horizontal_assinatura.svg](../../src/coopera/presentation/assets/brand/nexotiva_logo_horizontal_assinatura.svg) — Logotipo horizontal principal com assinatura institucional (`490×124`)
4. [nexotiva_logo_vertical.svg](../../src/coopera/presentation/assets/brand/nexotiva_logo_vertical.svg) — Logotipo vertical para capas de relatórios e abertura (`340×228`)
5. [nexotiva_logo_negativo_verde.svg](../../src/coopera/presentation/assets/brand/nexotiva_logo_negativo_verde.svg) — Versão negativa em branco sobre verde institucional `#075E3B` (`380×104`)
6. [nexotiva_logo_monocromatico.svg](../../src/coopera/presentation/assets/brand/nexotiva_logo_monocromatico.svg) — Versão monocromática escura para impressão P&B (`380×96`)
7. [nexotiva_symbol_app_icon.svg](../../src/coopera/presentation/assets/brand/nexotiva_symbol_app_icon.svg) — Ícone de aplicativo desktop/mobile em squircle branco (`256×256`)
8. [nexotiva_onda_apoio.svg](../../src/coopera/presentation/assets/brand/nexotiva_onda_apoio.svg) — Elemento gráfico de apoio em fita ondulada (`600×90`)

---

## 1. História e Conceito da Marca

A **Nexotiva** nasce da evolução do software **COOPERA** (`v0.1`–`v0.9.1`), concebido para fortalecer a gestão econômico-produtiva, financeira e patrimonial de cooperativas rurais agroextrativistas, associações da agricultura familiar e comunidades produtoras com operação 100% *offline-first*.

A transição para **Nexotiva** consolida uma identidade institucional moderna, clara, confiável e escalável para múltiplos segmentos cooperativistas, sem apagar sua trajetória científica e comunitária original. O conceito da marca apoia-se em quatro pilares:
- **Conexão real:** integrar produção, estoque, vendas, finanças e pessoas em um fluxo único e rastreável.
- **Autonomia operacional:** tecnologia robusta que funciona no campo mesmo sem conectividade contínua.
- **Rigor e transparência:** precisão monetária (`Decimal`), auditoria rastreável e linguagem clara ao produtor.
- **Crescimento sustentável:** equilíbrio entre solidez institucional, produtividade econômica e valorização territorial.

---

## 2. Construção Semântica do Nome

O nome **Nexotiva** é um neologismo institucional formado pela síntese de três raízes semânticas:

| Raiz | Significado no ecossistema |
|---|---|
| **Nexo** | Conexão, integração entre cooperados, produção, finanças e tomada de decisão |
| **Ativa** | Ação, produtividade, vitalidade econômica e protagonismo comunitário |
| **Coletiva** | Cooperação, governança compartilhada e fortalecimento mútuo |

- **Grafia oficial:** `Nexotiva` (inicial maiúscula, demais minúsculas em texto corrido e no wordmark). Nunca grafar como `NEXOTIVA` em prosa comum (exceto títulos estilizados ou metadados técnicos) nem `NexoTiva`.
- **Identificador técnico (novos componentes):** `nexotiva`.
- **Nota de uso jurídico:** é vedado o uso do símbolo de marca registrada enquanto não houver certificado de registro expedido pelo INPI.

---

## 3. Conceito Geométrico do Símbolo

O símbolo da Nexotiva é a estilização geométrica minimalista da letra **N**, construída como uma fita contínua em movimento diagonal ascendente da base esquerda para o topo direito:
- **Vetor ascendente:** traduz progresso, organização produtiva e crescimento econômico sustentável.
- **Curvaturas suaves e espessura harmoniosa:** comunicam fluidez, acolhimento e acessibilidade sem rigidez burocrática.
- **Minimalismo absoluto:** é **proibido** adicionar ornamentos literais ou clichês visuais (folhas, árvores, tratores, sementes, gráficos financeiros, circuitos eletrônicos, nós de rede ou setas).

---

## 4. Inspiração na Fita de Möbius

A geometria das duas dobras contínuas do símbolo inspira-se topologicamente na **fita de Möbius** — uma superfície contínua que representa:
- **Continuidade e retroalimentação:** o ciclo integrado entre produção, comercialização, receita, sobras e reinvestimento cooperativo.
- **Integração sem rupturas:** a transição cromática contínua entre o azul tecnológico (base esquerda) e o verde-lima produtivo (topo direito) simboliza a união entre tecnologia confiável e produção sustentável.
- **Profundidade sutil:** a leitura tridimensional é obtida apenas por gradientes limpos e sombras discretas nas dobras (na versão colorida) ou por recorte/filete de separação limpo nas versões negativa e monocromática.

---

## 5. Construção Vetorial

### 5.1. Grade e `viewBox` mestre
- **Símbolo isolado (`nexotiva_symbol.svg`):** `viewBox="0 0 128 128"`, ocupando a área útil `x ∈ [6, 124]`, `y ∈ [21, 104]` com margem equilibrada de segurança.
- **Arquitetura em 3 caminhos Bézier cúbicos (`<path>`):**
  1. `PATH_LEFT` (braço ascendente esquerdo): gradiente `nexGradLeft` (`#0B5FA5 → #06779B → #008D91`).
  2. `PATH_RIGHT` (braço ascendente direito): gradiente `nexGradRight` (`#1D7A4A → #4FA832 → #A7D400`).
  3. `PATH_CENTER` (dobra diagonal central): gradiente `nexGradCenter` (`#008D91 → #2E8B57 → #1E6B42`), sobreposto aos braços laterais com duas sombras sutis (`nexFoldShade`, opacidade máxima `0.28`) exclusivamente na versão colorida.
- **Compatibilidade técnica:** SVG 1.1 / SVG Tiny 1.2 compatível nativamente com `PySide6.QtSvg.QSvgRenderer`, navegadores modernos, ferramentas vetoriais (Inkscape/Illustrator) e exportação para `.ico` / `.png` sem filtros raster (`feGaussianBlur`, `feDropShadow`).

---

## 6. Proporções do Logotipo

| Variante | `viewBox` | Razão de aspecto | Relação geométrica |
|---|---|---|---|
| **Símbolo isolado** | `0 0 128 128` | `1 : 1` | Módulo base `U = 128` |
| **Horizontal compacto** | `0 0 380 96` | `3,96 : 1` | Símbolo (`0,72 U`) à esquerda + espaçamento `18 u` + wordmark `Nexotiva` (`52 px` Bold) |
| **Horizontal com assinatura** | `0 0 490 124` | `3,95 : 1` | Símbolo (`0,82 U`) + filete vertical `#2E8B57` (`2 px`) + `Nexotiva` (`56 px` Bold) + assinatura (`13,5 px` SemiBold, tracking `+2,2`) |
| **Vertical** | `0 0 340 228` | `1,49 : 1` | Símbolo centralizado (`1,0 U`) + wordmark centralizado (`46 px`) + assinatura (`11,8 px`) |
| **Negativo verde** | `0 0 380 104` | `3,65 : 1` | Cartucho `#075E3B` (`rx = 14`), símbolo e texto `#FFFFFF` com dobra `#E2F2EA` |
| **Ícone de aplicativo** | `0 0 256 256` | `1 : 1` | Squircle branco (`232×232`, `rx = 52`, borda `#E6E6E6`) + símbolo centralizado (`1,40 U`) |

---

## 7. Área de Proteção (Respiro Mínimo)

Para preservar legibilidade e presença visual, nenhum texto, borda, ícone ou elemento gráfico deve invadir a **área de proteção mínima**:
- **Referência geométrica:** metade da altura do caractere `"x"` minúsculo do wordmark **Nexotiva** (`0,5 × altura-x`), equivalente a **`16 u`** no `viewBox 128×128` do símbolo isolado em todos os quatro lados.
- **No cabeçalho da interface desktop:** margem mínima horizontal de `16 px` à esquerda/direita e `8 px` acima/abaixo do logotipo.

---

## 8. Dimensões Mínimas

| Aplicação | Largura / Altura mínima digital | Largura mínima impressa | Regra de corte |
|---|---|---|---|
| **Símbolo isolado (favicon / tray / janela)** | `16 × 16 px` | `10 mm` | Sem wordmark; usar versão `.ico` dedicada para `16/24/32 px` |
| **Símbolo isolado (UI / cards)** | `24 × 24 px` | `12 mm` | — |
| **Logotipo horizontal compacto** | `110 px` de largura | `28 mm` | Abaixo de `110 px`, substituir pelo símbolo isolado |
| **Logotipo horizontal com assinatura** | `240 px` de largura | `55 mm` | Abaixo de `240 px`, **omitir obrigatoriamente** a assinatura `"GESTÃO COOPERATIVA INTELIGENTE"` |
| **Logotipo vertical** | `140 px` de largura | `35 mm` | Abaixo de `140 px`, remover assinatura ou usar horizontal compacto |

---

## 9. Paleta Cromática

### 9.1. Paleta institucional e auditoria matemática WCAG 2.2
Contrastes verificados pela fórmula W3C de luminância relativa (`≥ 4,5:1` texto normal AA; `≥ 3,0:1` UI/texto grande AA; `≥ 7,0:1` AAA):

| Cor | HEX | RGB | vs. `#FFFFFF` | vs. `#075E3B` | vs. `#0F172A` | Uso autorizado |
|---|---|---|---:|---:|---:|---|
| **Verde institucional** | `#075E3B` | `7, 94, 59` | **7,86:1 (AAA)** | 1,00:1 | 2,27:1 | Sidebar, botões primários (texto branco), títulos principais |
| **Azul tecnológico** | `#0B5FA5` | `11, 95, 165` | **6,57:1 (AA+)** | 1,19:1 | 2,72:1 | Ações secundárias tecnológicas, links, foco em fundo claro, badges Sync |
| **Verde produtivo** | `#2E8B57` | `46, 139, 87` | **4,25:1 (UI)** | 1,85:1 | 4,21:1 | Filetes, ícones, bordas gráficas; **proibido em texto pequeno sobre branco e proibido como fundo de texto branco na sidebar** |
| **Verde-azulado** | `#008D91` | `0, 141, 145` | **4,02:1 (UI)** | 1,95:1 | 4,44:1 | Transição do símbolo e elemento de apoio; **proibido em texto pequeno sobre branco** |
| **Verde-lima** | `#A7D400` | `167, 212, 0` | **1,74:1 (Falha)** | **4,51:1 (AA)** | **10,25:1 (AAA)** | Gradiente do símbolo, filete de item ativo e anel de foco na sidebar `#075E3B`; **nunca sobre branco** |
| **Amarelo-âmbar** | `#F2B705` | `242, 183, 5` | **1,82:1 (Falha)** | 4,32:1 | **9,82:1 (AAA)** | Borda/fundo de destaque complementar com texto `#0F172A`; **nunca texto sobre branco** |
| **Cinza neutro** | `#E6E6E6` | `230, 230, 230` | 1,25:1 | **6,29:1 (AA)** | **14,30:1 (AAA)** | Divisores decorativos, superfícies secundárias e contorno de cards; **não usar em controles interativos sobre branco** |
| **Cinza de controle** | `#64748B` | `100, 116, 139` | **4,76:1 (AA / UI)** | 1,65:1 | **3,75:1 (UI)** | Bordas de campos de entrada, seletores, tabelas e botões secundários sobre fundo branco (WCAG 1.4.11 ≥ 3,0:1) |
| **Branco** | `#FFFFFF` | `255, 255, 255` | 1,00:1 | **7,86:1 (AAA)** | **17,85:1 (AAA)** | Fundo de cards/diálogos, texto ativo sobre `#075E3B` e `#0B5FA5` |

### 9.2. Pares de cor oficiais da barra lateral (`#075E3B`)
- **Fundo da sidebar:** `#075E3B`
- **Item padrão:** texto `#E2E8F0` sobre `#075E3B` (**6,29:1 AA**)
- **Item em hover:** texto `#FFFFFF` sobre `#0E7149` (**5,95:1 AA**)
- **Item ativo:** texto `#FFFFFF` sobre `#114D34` (**9,77:1 AAA**) + filete lateral esquerdo de `4 px` em `#A7D400` (**4,51:1 AA** sobre `#075E3B`)
- **Foco por teclado:** contorno `2 px solid #A7D400` (**4,51:1 AA**)
- **Rodapé do usuário:** superfície `#05472C`, nome `#FFFFFF` (**10,6:1 AAA**), perfil `#A7D400` (**6,1:1 AA**), ação Sair `#FCA5A5` (**5,8:1 AA**)

### 9.3. Cores semânticas (estritamente separadas das cores de marca)
- **Sucesso / Receita:** texto `#15803D` (`5,13:1`), fundo `#DCFCE7`, ícone `✓`.
- **Erro / Despesa / Destrutiva:** texto `#B91C1C` (`6,47:1`), fundo `#FEE2E2`, ícone `✕`.
- **Alerta / Atenção:** texto `#92400E` (`7,07:1`), borda `#F2B705`, fundo `#FEF3C7`, ícone `⚠`.
- **Informação / Tecnologia:** texto `#0B5FA5` (`6,57:1`), fundo `#DBEAFE`, ícone `ℹ`.

---

## 10. Gradientes

O gradiente oficial da Nexotiva é exclusivo para o **símbolo principal** e o **elemento gráfico de apoio** (`nexotiva_onda_apoio.svg`), sendo vedado seu uso como fundo de textos longos, tabelas ou botões operacionais:

| Parada (Stop) | Posição | Cor HEX | Papel cromático |
|---|---:|---|---|
| 1 | `0%` | `#0B5FA5` | Tecnologia e confiança (base esquerda) |
| 2 | `35%` | `#008D91` | Integração e fluidez |
| 3 | `65%` | `#2E8B57` | Produção sustentável |
| 4 | `100%` | `#A7D400` | Crescimento e vitalidade (topo direito) |

- **Direção no símbolo:** diagonal ascendente (`x1=10%, y1=95% → x2=85%, y2=10%`), segmentada nos três planos da fita para preservar a dobra central.
- **Direção na onda de apoio:** horizontal suave (`x1=0% → x2=100%`).

---

## 11. Tipografia (`DEC-03` — Estratégia Híbrida Oficial)

Conforme decisão **`DEC-03`** aprovada no Gate G1, a Nexotiva adota **tipografia híbrida** para conciliar identidade institucional forte e máxima legibilidade tabular em telas `1366×768` e `980×620`:

| Contexto de uso | Família oficial | Pesos | Tamanho mínimo | Observação técnica |
|---|---|---|---|---|
| **Wordmark, cabeçalhos, títulos de telas, títulos de cards, botões principais** | **Montserrat** (SIL OFL 1.1) | `400`, `500`, `600`, `700`, `800` | `13 px` (`12 px` em rótulos auxiliares) | Empacotada localmente em TTF na Etapa 2; carregada via `QFontDatabase.addApplicationFont` (100% offline). |
| **Tabelas densas (`QTableWidget`/`QTableView`), campos numéricos, valores monetários (`R$`), datas e filtros tabulares** | **Segoe UI** (sistema Windows) | `400`, `600`, `700` | `12 px` | Evita expansão horizontal excessiva de colunas financeiras em `980×620`. |
| **Fallback universal** | `Segoe UI`, `Arial`, `sans-serif` | `400`, `600`, `700` | `12 px` | Acionado automaticamente caso a fonte local não esteja carregada (ex.: ambientes mínimos). |

- **Licenciamento (SSDLC):** os arquivos TTF da fonte Montserrat devem ser obtidos exclusivamente da fonte oficial (SIL Open Font License 1.1), acompanhados de `LICENSES/OFL-1.1-Montserrat.txt` e menção explícita em `NOTICE`.

---

## 12. Assinaturas Institucionais

| Tipo | Texto oficial exato | Uso recomendado |
|---|---|---|
| **Nome curto** | **Nexotiva** | Cabeçalho da interface, barra de título de janelas secundárias, botões, referências curtas |
| **Denominação institucional** | **Nexotiva — Gestão Cooperativa Inteligente** | Login, tela inicial/Sobre, capa de relatórios, cartões, apresentações |
| **Slogan oficial** | **Tecnologia que fortalece quem produz.** | Materiais institucionais, tela de boas-vindas, rodapé de apresentações |
| **Denominação científica** | **Nexotiva — Plataforma inteligente de gestão econômico-produtiva de cooperativas com arquitetura offline-first e roadmap para inteligência artificial local.** | Artigos, relatórios técnicos, editais e documentos de pesquisa *(sempre distinguindo o escopo atual v0.9.1 do roadmap futuro de IA local)* |
| **Nota de continuidade histórica** | *Anteriormente denominado COOPERA (v0.1–v0.9.1).* | Tela "Sobre", `README.md` e documentação científica para rastreabilidade |

---

## 13. Aplicações Positivas e Negativas

- **Aplicação positiva (preferencial):** logotipo colorido (`nexotiva_logo_horizontal.svg` ou `nexotiva_logo_horizontal_assinatura.svg`) sobre fundo branco puro (`#FFFFFF`) ou cinza muito claro (`#F8FAFC`).
- **Aplicação negativa institucional:** `nexotiva_logo_negativo_verde.svg` (branco `#FFFFFF` com dobra `#E2F2EA`) sobre fundo verde institucional `#075E3B` (contraste `7,86:1` AAA).
- **Aplicação negativa sobre fundos escuros neutros:** admitida exclusivamente sobre `#0F172A` ou `#1E293B` usando o símbolo e wordmark em branco puro `#FFFFFF`.
- **Proibição:** nunca aplicar a versão colorida (gradiente verde/azul) diretamente sobre fundo verde `#075E3B`, azul `#0B5FA5` ou fotografias sem cartucho branco/contraste adequado.

---

## 14. Aplicações Monocromáticas

Para impressoras térmicas, jato de tinta P&B, carimbos, ofícios formais e documentos de baixo consumo de tinta:
- Usar [nexotiva_logo_monocromatico.svg](../../src/coopera/presentation/assets/brand/nexotiva_logo_monocromatico.svg) (`#1E293B` + dobra `#475569` com filete de separação branco `#FFFFFF`).
- Em impressão estritamente 1-bit (preto 100% sem meios-tons), manter ambos os braços em `#000000` preservando o filete branco de separação (`stroke="#FFFFFF"`) na dobra central para manter a leitura da fita.

---

## 15. Aplicações Incorretas (Proibições Absolutas)

É **expressamente proibido**:
1. Distorcer, esticar ou achatar desproporcionalmente o símbolo ou o wordmark.
2. Rotacionar, espelhar horizontalmente ou inverter a direção diagonal ascendente do símbolo.
3. Alterar as cores do gradiente oficial ou substituir as cores institucionais por paletas não homologadas.
4. Adicionar folhas, árvores, tratores, gráficos, circuitos, setas, sombras projetadas pesadas (`drop-shadow`), contornos externos ou efeitos de brilho/relevo.
5. Aplicar texto verde-lima (`#A7D400`), amarelo-âmbar (`#F2B705`), verde produtivo (`#2E8B57`) ou verde-azulado (`#008D91`) em tamanho pequeno sobre fundo branco.
6. Exibir a assinatura `"GESTÃO COOPERATIVA INTELIGENTE"` abaixo da largura mínima de `240 px` (ou `55 mm`).
7. Inserir o símbolo de marca registrada ao lado do nome **Nexotiva** antes de registro formal no INPI.
8. Utilizar emojis Unicode na barra lateral, cabeçalho ou cards principais em substituição aos ícones vetoriais lineares da Nexotiva.

---

## 16. Identidade Desktop (`PySide6` / Windows)

- **Estrutura visual da janela principal:**
  - **Barra lateral recolhível à esquerda:** aberta por padrão, fundo `#075E3B`, logotipo negativo `nexotiva_logo_negativo_verde.svg`, ícones lineares SVG monocromáticos (`18×18 px`, traço `1,75 px`), pares de cor validados da Seção 9.2 e cartão de usuário no rodapé (`#05472C`). Pode ser recolhida e reaberta por botão dedicado no cabeçalho (`Ctrl+B`).
  - **Cabeçalho superior:** fundo branco `#FFFFFF`, borda inferior `#E6E6E6`, botão de recolher/abrir barra lateral, logotipo compacto `nexotiva_logo_horizontal.svg` (exibido quando a barra lateral está recolhida para manter presença contínua da marca sem duplicação nem compressão do título em `980×620`), título da tela ativa com prioridade horizontal e contexto da cooperativa elidido à direita com tooltip.
  - **Área de conteúdo:** fundo `#F8FAFC`, cards em `#FFFFFF` com borda `1 px solid #E6E6E6` e raio `10 px`, campos/botões secundários/tabelas com borda `#64748B` (`≥ 3,0:1`, WCAG 1.4.11), tabelas com `Segoe UI` (`DEC-03`) e piso `12 px`.
- **Empacotamento e identificação no Windows (`DEC-01` e `DEC-04`):**
  - Executável oficial: **`Nexotiva.exe`** dentro de **`Nexotiva-Windows.zip`**.
  - Ícone multi-resolução: `nexotiva_app.ico` (`16, 24, 32, 48, 64, 128, 256 px`) derivado de `nexotiva_symbol_app_icon.svg`.
  - Compatibilidade transparente: leitura automática da base existente em `%LOCALAPPDATA%\COOPERA\coopera.db`, preservação integral de `.coopera-backup`, `.coopera-data`, `COOPERA_*` e prefixos HMAC/DPAPI (`DEC-04`).
- **Tela "Sobre":** exibirá o logotipo horizontal com assinatura, versão da aplicação, slogan, nota histórica *"Anteriormente denominado COOPERA (v0.1–v0.9.1)"* e resumo de licenças (Apache-2.0 + Montserrat SIL OFL 1.1).

---

## 17. Identidade Mobile (Diretrizes de Roadmap Futuro)

> [!NOTE]
> O aplicativo mobile (**Diário de Campo Android**) e os recursos de **IA local / NLP** pertencem ao **roadmap futuro** e **não integram** o escopo funcional da versão desktop atual (`v0.9.1`). As diretrizes abaixo garantem consistência visual quando essa frente for iniciada.

- **Ícone adaptativo (Android Adaptive Icon):** foreground com `nexotiva_symbol.svg` dentro da zona segura central (`66%` da área de `108 dp`) e background branco puro `#FFFFFF`.
- **Splash screen mobile:** fundo branco `#FFFFFF` (ou `#075E3B` na variante escura futura), símbolo centralizado e wordmark na base.
- **Ergonomia de campo:** alvos de toque mínimos de `48×48 dp`, alto contraste para leitura sob luz solar direta e operação 100% offline sincronizável via pacotes assinados.

---

## 18. Design System (`DEC-05`)

Arquitetura centralizada em `src/coopera/presentation/styles/` (mantendo namespace `coopera` na Fase 1 conforme `DEC-02`):

| Módulo | Responsabilidade |
|---|---|
| `tokens.py` | Dataclasses imutáveis (`ColorTokens`, `TypographyTokens`, `SpacingTokens`, `RadiusTokens`, `ElevationTokens`, `ThemeSpec`) com `LIGHT_THEME` (ativo) e contratos estruturais `DARK_THEME` e `HIGH_CONTRAST_THEME` preparados sem ativação na UI (`DEC-05`). |
| `palette.py` | Fachada retrocompatível apontando para `LIGHT_THEME.colors` (zero quebra em imports existentes). |
| `fonts.py` | Carregamento offline de Montserrat TTF + fallback seguro para `Segoe UI` (compatível com `offscreen`). |
| `theme.py` | Geração de QSS unificado a partir de `ThemeSpec`, substituindo estilos inline duplicados. |

- **Escala de espaçamento:** múltiplos de `4 px` (`4, 8, 12, 16, 20, 24, 32`).
- **Raios de borda:** `6 px` (inputs/botões), `10 px` (cards/diálogos), `14 px` (cartuchos de marca), `999 px` (badges).
- **Tema ativo nesta entrega (`DEC-05`):** exclusivamente **Tema Claro (`LIGHT_THEME`)**.

---

## 19. Acessibilidade

- **Meta normativa:** conformidade com **WCAG 2.2 nível AA** (`≥ 4,5:1` texto normal; `≥ 3,0:1` texto grande e componentes gráficos; `≥ 7,0:1` AAA em textos principais e valores financeiros críticos).
- **Independência de cor (WCAG 1.4.1):** todo indicador semântico (receita/despesa, entrada/saída no Kardex, alerta, erro, sincronização) combina cor + texto/sinal (`+`/`-`) + ícone.
- **Navegação por teclado e leitores de tela:** ordem lógica de `Tab`, foco visível (`2 px solid #0B5FA5` em fundo claro e `2 px solid #A7D400` na barra lateral `#075E3B`), `accessibleName` em controles sem texto visível e piso tipográfico de `12 px`.
- **Rigor epistêmico:** a conformidade operacional completa **não é declarada previamente**; será validada empiricamente na Etapa 5 com capturas em `1366×768` e `980×620`, auditoria automática de contraste e teste com Narrador em Windows real.

---

## 20. Aplicações em Documentos Científicos

- **Citação institucional e científica:** utilizar *Nexotiva — Plataforma inteligente de gestão econômico-produtiva de cooperativas com arquitetura offline-first* (mencionando o roadmap de IA local apenas quando contextualizado como evolução planejada, nunca como recurso já entregue na v0.9.1).
- **Rastreabilidade bibliográfica:** na primeira ocorrência em artigos, relatórios ou teses que referenciem versões anteriores, incluir a nota: *"Nexotiva (anteriormente denominado COOPERA, versões v0.1–v0.9.1)"*.
- **Figuras e diagramas:** exportar o símbolo ou logotipo em SVG vetorial ou PNG `300 DPI` (`2048 px`), preservando a área de proteção e utilizando a versão monocromática quando o periódico exigir impressão em preto e branco.

---

## 21. Aplicações em Materiais Institucionais

- **Relatórios PDF/XLSX exportados pelo software:** cabeçalho limpo com `nexotiva_logo_horizontal.svg` (ou variante com assinatura em capas A4), filete horizontal `#E6E6E6` e rodapé institucional `Nexotiva — Gestão Cooperativa Inteligente · Documento gerado offline`.
- **Capa de relatórios, apresentações e cartão de visita:** uso contido do elemento gráfico de apoio [nexotiva_onda_apoio.svg](../../src/coopera/presentation/assets/brand/nexotiva_onda_apoio.svg) na base da peça (altura máxima `12%` da altura total), nunca atrás de parágrafos de texto ou tabelas de dados.

---

## 22. Governança e Versionamento da Marca

- **Versionamento semântico da identidade:** `NEX-BRAND-002 vMAJOR.MINOR`:
  - `MINOR`: ajustes finos de documentação, novos exemplos de aplicação ou expansão de biblioteca de ícones sem alterar o símbolo mestre.
  - `MAJOR`: qualquer alteração no símbolo "N", paleta principal ou tipografia oficial — exige aprovação humana formal.
- **Fonte única da verdade:** a partir da Etapa 2, os SVGs mestres e este manual residirão versionados no repositório (`src/coopera/presentation/assets/brand/` e `docs/branding/MANUAL_IDENTIDADE_NEXOTIVA.md`).
- **Regra de rastreabilidade:** nenhuma alteração em arquivos da marca pode remover licenças (`LICENSES/OFL-1.1-Montserrat.txt`, `NOTICE`) ou quebrar os contratos de compatibilidade `DEC-04`.

---

## Checklist de Aprovação Humana — Gate G2

Para autorizar o início da **Etapa 2** (implementação do Design System em `presentation/styles/`, empacotamento da fonte Montserrat OFL 1.1, incorporação dos SVGs mestres e ícones lineares da barra lateral em branch dedicada `feat/rebranding-nexotiva`), confirme a aprovação dos itens abaixo:

- [ ] **Geometria do símbolo "N" em fita contínua** (prancha acima e [nexotiva_symbol.svg](../../src/coopera/presentation/assets/brand/nexotiva_symbol.svg)) aprovada.
- [ ] **Variações oficiais** (horizontal compacto, horizontal com assinatura, vertical, negativo verde, monocromático, ícone app e onda de apoio) aprovadas.
- [ ] **Paleta WCAG 2.2 e pares de cor ajustados da barra lateral `#075E3B`** aprovados.
- [ ] **Manual de Identidade Visual (`NEX-BRAND-002 v0.1`, 22 capítulos)** aprovado para versionamento no repositório na Etapa 2.
- [ ] **Autorização formal para iniciar a Etapa 2** (criação do branch `feat/rebranding-nexotiva` e implementação do Design System + ativos vetoriais).
