# Custody and recovery fixes — Implementation Plan

**Goal:** Corrigir V-01, V-02 e V-03 autorizados após o parecer de validação de prontidão.

**Architecture:** Manter a stack e os fatos existentes. Detectar concorrência pela raiz da linhagem de recebimento, usando estado derivado e resolução por recusa/estorno auditados. Na cópia privada de um restore, marcar a geração como RECOVERY_INCOMPLETE; impedir continuidade causal insegura em todos os caminhos de escrita/troca, permitindo autenticação, consulta e backup. Agrupar totais pela identidade do produto.

**Tech Stack:** Python, PySide6, SQLAlchemy, SQLite; nenhuma dependência nova.

**Spec:** Nexotiva_Validacao_Prontidao_2026-12-03.md, V-01/V-02/V-03, e autorização “corrija e verifique após correçao”. A retomada coordenada após restore permanece procedimento técnico explícito; esta correção não implementa um novo protocolo de recuperação.

## Restrições

- Trabalhar no checkout indicado com as alterações anteriores preservadas; sem commits, PRs, releases ou alterações de licença.
- Testar somente com dados sintéticos e runner/bootstrap existentes. Nunca acessar bancos de produção.
- Não criar outro checkout a partir de HEAD, que não contém as implementações locais auditadas. Preservar manifesto inicial e evidências em pasta própria C:\CooperaQA.
- Sem migração de schema: usar estados existentes e sinalização derivada de concorrência.

## Revisão de riscos

- Correções em ramos diferentes da mesma raiz não podem duplicar custódia.
- Conciliação deve permitir recusa de pendentes e estorno de aceitos sem liberar conflito causal não resolvido.
- Restore não pode cair no modo legado, emitir lote pronto, ACK ou evento com geração explicitamente informada.
- Login, consulta e backup devem funcionar em recuperação; UI precisa explicar o bloqueio.
- Produto renomeado ou unidade com grafia equivalente deve conservar identidade nos totais.

## Etapas

- [ ] Reconfirmar regressões e acrescentar ensaios de resolução e ramificação.
- [ ] V-03: consolidar por produto/unidade e incluir identificador, preservando nomes nos lotes.
- [ ] V-01: derivar concorrência da linhagem e bloquear efeitos ambíguos na UI, saldo, comprovante e serviço; permitir compensação auditada.
- [ ] V-02: marcar restore e aplicar proteção uniforme, sem fallback legado; mostrar estado na UI e documentar limite de recuperação.
- [ ] Executar ensaios restritos, revisar independentemente o patch e corrigir achados.
- [ ] Executar suíte completa, Ruff e diff check; preservar manifestos e relatório final.
