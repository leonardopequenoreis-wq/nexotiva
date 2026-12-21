# Arquitetura do Sistema Nexotiva

## 1. Visão Geral da Arquitetura

O sistema **Nexotiva** adota uma arquitetura em camadas concêntricas inspirada em Clean Architecture e Domain-Driven Design (DDD) simplificado, adequada a aplicações desktop offline-first que demandam alta confiabilidade, manutenibilidade e baixo acoplamento.

```
┌────────────────────────────────────────────────────────┐
│             Apresentação (PySide6 / Qt)                │
│  - MainWindow, DashboardView, MembersView, FinanceView │
│  - Dialogs, Componentes Visuais (Sidebar, StatCard)    │
└───────────────────────────┬────────────────────────────┘
                            │ DTOs (Data Transfer Objects)
                            ▼
┌────────────────────────────────────────────────────────┐
│             Camada de Aplicação (Services)             │
│  - MemberService, FinanceService, DashboardService     │
│  - Orquestração de casos de uso e autorização          │
└───────────────────────────┬────────────────────────────┘
                            │ Entidades / Comandos
                            ▼
┌────────────────────────────────────────────────────────┐
│               Camada de Domínio (Core)                 │
│  - Entidades puras: Member, FinancialTransaction, etc. │
│  - Cálculos econômicos puros com Decimal               │
│  - Objetos de Valor e Exceções de Domínio              │
└───────────────────────────┬────────────────────────────┘
                            │ Interfaces de Persistência
                            ▼
┌────────────────────────────────────────────────────────┐
│            Camada de Infraestrutura (Data)             │
│  - Repositórios: MemberRepository, FinanceRepository   │
│  - ORM SQLAlchemy 2.0 & Migrações Alembic              │
│  - Banco SQLite local (%LOCALAPPDATA%/Coopera)         │
│  - Trilha de Auditoria (AuditLog)                      │
└────────────────────────────────────────────────────────┘
```

---

## 2. Detalhamento das Camadas

### 2.1 Camada de Apresentação (`coopera.presentation`)
* **Tecnologia**: PySide6 (Qt 6 for Python).
* **Responsabilidade**: Renderização de widgets, captura de eventos do usuário, validação sintática em formulários e exibição de dados formatados.
* **Regra Inviolável**: Nenhuma tela ou diálogo acessa o banco de dados diretamente ou emite instruções SQL. Toda interação com dados ocorre por meio de chamadas a métodos de serviços de aplicação (`MemberService`, `FinanceService`, `DashboardService`), recebendo e enviando exclusivamente **DTOs**.

### 2.2 Camada de Aplicação (`coopera.application`)
* **Responsabilidade**: Implementação dos casos de uso do sistema (ex: cadastrar cooperado, listar lançamentos filtrados, calcular resumo do período).
* **Isolamento**: Converte entidades de domínio para DTOs antes de repassar à camada de apresentação, prevenindo vazamento de instâncias ORM para a interface visual.
* **Auditoria**: Dispara registros automáticos no repositório de auditoria para toda operação mutacional (criação, edição, inativação).

### 2.3 Camada de Domínio (`coopera.domain`)
* **Responsabilidade**: Contém as regras de negócio intrínsecas, validações semânticas e cálculos matemáticos.
* **Independência**: Não possui dependência de frameworks externos como PySide6 ou SQLAlchemy.
* **Cálculos com `Decimal`**: Todas as operações de soma de receitas, despesas, apuração de saldo e margens operam com tipos `Decimal`, garantindo precisão contra imprecisões de ponto flutuante.

### 2.4 Camada de Infraestrutura (`coopera.infrastructure`)
* **Tecnologia**: SQLite + SQLAlchemy 2.0 (modo declarativo Mapped) + Alembic.
* **Otimizações SQLite**:
  * `PRAGMA foreign_keys = ON`: Integridade referencial estrita.
  * `PRAGMA journal_mode = WAL`: Write-Ahead Logging para alta eficiência de leitura/gravação concorrente e resiliência contra corrupção em desligamentos repentinos.
* **Repositórios**: Encapsulam queries SQLAlchemy (`select`, `where`, `join`) e convertem modelos ORM para entidades puras de domínio.

---

## 3. Diretório de Dados e Armazenamento

Em conformidade com as boas práticas do Windows, o banco de dados não é armazenado no diretório do executável (que pode exigir permissões de administrador), mas sim no diretório de dados locais do usuário:

* **Local padrão Windows**: `%LOCALAPPDATA%\Coopera\coopera.db`
* **Substituição para testes/dev**: Suporta variável de ambiente `COOPERA_DB_PATH`.
* **Diretório de backups**: `%LOCALAPPDATA%\Coopera\backups\`
