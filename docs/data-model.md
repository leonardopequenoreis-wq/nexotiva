# Modelo de Dados do Nexotiva

## 1. Visão Geral e Modelo Conceitual

O modelo de dados do **Nexotiva** foi estruturado para atender ao princípio **offline-first** e garantir que futuras integrações com coletores de campo e o aplicativo móvel Android ocorram sem necessidade de reestruturação do banco.

```mermaid
erDiagram
    COOPERATIVE ||--o{ MEMBER : "associa"
    MEMBER ||--o{ FINANCIAL_TRANSACTION : "realiza"
    FINANCIAL_CATEGORY ||--o{ FINANCIAL_TRANSACTION : "classifica"
    USER ||--o{ AUDIT_LOG : "executa"

    COOPERATIVE {
        string id PK
        string trade_name
        string legal_name
        string cnpj
        string city
        string state
        boolean is_active
    }

    MEMBER {
        string id PK
        string internal_code
        string name
        string cpf
        string phone
        string community
        date admission_date
        boolean is_active
        datetime deleted_at
    }

    FINANCIAL_CATEGORY {
        string id PK
        string name
        string category_type
        boolean is_active
    }

    FINANCIAL_TRANSACTION {
        string id PK
        date transaction_date
        string description
        numeric amount
        string transaction_type
        string category_id FK
        string member_id FK
        string payment_method
    }

    PRODUCT {
        string id PK
        string code
        string name
        string category
        string default_unit
        boolean is_active
    }

    AUDIT_LOG {
        string id PK
        datetime timestamp
        string user
        string action
        string entity_name
        string entity_id
        text details_json
    }
```

---

## 2. Metadados de Sincronização (`SyncMixin`)

Todas as tabelas operacionais herdam um conjunto de atributos fundamentais para operação distribuída:

| Campo | Tipo | Descrição |
| :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | Chave primária UUID v4 canônica gerada no cliente local. Evita colisões de ID gerados offline em múltiplos dispositivos. |
| `created_at` | `DATETIME` | Timestamp UTC da criação do registro no dispositivo de origem. |
| `updated_at` | `DATETIME` | Timestamp UTC da última modificação do registro. |
| `deleted_at` | `DATETIME (NULL)` | Marcação de deleção lógica (*soft delete*). Registros deletados continuam existindo para propagação de exclusão a outros dispositivos. |
| `version` | `INTEGER` | Contador sequencial para controle de concorrência otimista e detecção de conflitos de sincronização. |
| `device_id` | `VARCHAR(64)` | Identificador do nó originador (ex: `desktop-main`, `android-coop-01`). |
| `sync_status` | `VARCHAR(32)` | Estado de sincronismo: `LOCAL_ONLY`, `PENDING`, `SYNCED`, `CONFLICT`. |

---

## 3. Dicionário das Principais Tabelas

### 3.1 `members` (Cooperados Rurais)
* Armazena os dados cadastrais dos cooperados vinculados à cooperativa.
* Campos essenciais: `name` (obrigatório), `internal_code` (código de identificação interna na cooperativa), `cpf` (validado com algoritmo oficial), `community` (comunidade tradicional, lote ou polo produtivo), `admission_date` e `is_active` (controle de desativação sem perda de registros contábeis históricos).

### 3.2 `financial_transactions` (Movimentações Financeiras)
* Registra todas as receitas e despesas.
* **Armazenamento de Valor**: Coluna `amount NUMERIC(12, 2)` mapeada para `decimal.Decimal` no Python.
* Coluna `transaction_type`: `ENTRADA` ou `SAIDA`.
* Coluna `member_id`: Chave estrangeira opcional vinculando a receita ou despesa a um cooperado específico (ou `NULL` para movimentações institucionais da cooperativa).
* Coluna `payment_method`: Dinheiro, PIX, Transferência, Boleto, Cheque ou Outro.

### 3.3 `financial_categories` (Plano de Contas Simplificado)
* Categorias padronizadas para cooperativas agroflorestais:
  * **Entradas**: Venda de Produtos Florestais/Agroflorestais, Taxa de Administração/Mensalidade, Captação de Fomento/Doação, Prestação de Serviços Comunitários, Outras Receitas.
  * **Saídas**: Aquisição de Insumos e Sementes, Transporte e Frete, Combustíveis e Lubrificantes, Manutenção de Equipamentos, Despesas Administrativas, Capacitações e Diárias de Campo, Outras Despesas Operacionais.

### 3.4 `audit_logs` (Trilha de Auditoria Imutável)
* Registra `timestamp`, `user`, `action` (CREATE, UPDATE, ACTIVATE, DEACTIVATE, DELETE), `entity_name`, `entity_id` e `details_json`.
