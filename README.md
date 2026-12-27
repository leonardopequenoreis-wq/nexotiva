# Nexotiva

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)
[![UI](https://img.shields.io/badge/UI-PySide6_(Qt6)-41CD52.svg)](https://doc.qt.io/qtforpython-6/)
[![Database](https://img.shields.io/badge/Database-SQLite_WAL-003B57.svg)](https://www.sqlite.org/wal.html)
[![Code Style: Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/leonardopequenoreis-wq/nexotiva/badge)](https://scorecard.dev/viewer/?uri=github.com/leonardopequenoreis-wq/nexotiva)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/18466/badge)](https://www.bestpractices.dev/projects/18466)

**Nexotiva — Gestão Cooperativa Inteligente**

O **Nexotiva** é um aplicativo desktop para Windows voltado a cooperativas rurais, agroextrativistas, da agricultura familiar e da sociobiodiversidade. A equipe pode registrar produção e entregas, acompanhar estoque e vendas, controlar o caixa e emitir relatórios no próprio computador.

O trabalho diário funciona **sem internet**. Os dados ficam em um banco SQLite local. Quando a cooperativa opera com mais de uma estação, pode importar e exportar pacotes de sincronização entre computadores pareados, sem depender de um servidor do Nexotiva.

> O projeto era anteriormente chamado COOPERA. Por compatibilidade, o pacote Python continua com o nome `coopera`, o banco padrão do Windows fica em `%LOCALAPPDATA%\COOPERA\coopera.db` e os arquivos usam as extensões `.coopera-backup` e `.coopera-data`. Consulte o [manual da marca](docs/branding/MANUAL_IDENTIDADE_NEXOTIVA.md).

> **In English:** Nexotiva is an offline-first Windows desktop application (Python, PySide6, SQLite) for rural, agroextractivist and family-farming cooperatives in the Brazilian Amazon. It covers members, production, inventory, sales, cash and reports, and works without internet. The documentation is in Brazilian Portuguese because it is written for those cooperatives, but issues, pull requests and security reports in English are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and the release notes in [CHANGELOG.md](CHANGELOG.md).

## Funcionalidades disponíveis no desktop

| Área | O que a equipe pode fazer |
| --- | --- |
| **Cooperados e produção** | Cadastrar cooperados, organizar o catálogo de produtos e registrar a produção e as entregas. |
| **Recebimentos e qualidade** | Registrar e conferir entregas, acompanhar a custódia, inspecionar a qualidade e organizar coletas e expedições. |
| **Estoque** | Acompanhar estoque próprio, custódia, reservas e histórico de entradas, saídas e ajustes. |
| **Comercialização** | Cadastrar compradores, registrar vendas e pagamentos, gerir contratos de fornecimento e acompanhar ofertas e entregas. Há fluxos para mediação comercial e vendas particulares, conforme o perfil. |
| **Financeiro e custos** | Acompanhar o fluxo de caixa, títulos a pagar e a receber, contribuições, conciliação bancária, custos diretos e indiretos e indicadores econômicos. |
| **Análise e planejamento** | Consultar indicadores de gestão e simular cenários de preço, margem e capital de giro. |
| **Relatórios e documentos** | Emitir PDFs, exportar dados em CSV ou XLSX conforme o relatório e acompanhar documentos e pendências. Há exportação de dados pseudonimizados para pesquisa. |
| **Acesso e auditoria** | Configurar contas com os perfis Administrador, Gestor, Financeiro, Técnico e Consulta, e acompanhar a trilha de auditoria conforme as permissões. |
| **Backup e sincronização** | Criar e restaurar cópias de segurança locais e trocar pacotes de sincronização protegidos entre estações pareadas. |

A disponibilidade das ações depende do perfil do operador e dos módulos habilitados para a cooperativa.

## Android (projeto futuro)

O desenvolvimento do aplicativo Android ainda não começou. A proposta é criar um **caderno de campo digital** para o cooperado registrar produção, custos, vendas e outras saídas no celular, mesmo sem sinal.

Quando houver conexão, a ideia é que o cooperado possa enviar um arquivo criptografado à cooperativa pelo WhatsApp ou por e-mail. A equipe da cooperativa importaria esse arquivo no Nexotiva desktop. Nesse fluxo, a conexão seria usada para enviar o arquivo e o Nexotiva dispensaria um servidor próprio.

---

## Requisitos do Sistema

- **Sistema Operacional:** Windows 10 ou Windows 11 (64-bit) *(núcleo de aplicação compatível com Python 3.11+ multiplataforma)*
- **Python:** 3.11 ou superior (64-bit)
- **Memória RAM:** 2 GB mínimo (4 GB recomendado)
- **Armazenamento:** 500 MB livres. O programa do Windows ocupa cerca de 85 MB; o restante é para a base, os relatórios e as cópias de segurança

---

## Instalação e Execução (Ambiente de Desenvolvimento)

### 1. Clonar o repositório

```powershell
git clone https://github.com/leonardopequenoreis-wq/nexotiva.git
cd nexotiva
```

### 2. Criar e ativar o ambiente virtual

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 3. Instalar dependências

```powershell
pip install -e ".[dev]"
```

*(Alternativamente: `pip install -r requirements.txt` e, em seguida, `pip install --no-deps -e .`)*

### 4. Aplicar migrações do banco de dados

Por padrão, o banco SQLite local é criado em `%LOCALAPPDATA%\COOPERA\coopera.db` (Windows) ou `~/.coopera/coopera.db` (outros sistemas), podendo ser sobrescrito via `COOPERA_DATA_DIR` / `COOPERA_DB_PATH`.

```powershell
alembic upgrade head
```

### 5. Executar a aplicação

```powershell
python -m coopera.main
```

Ou utilizando o script auxiliar:

```powershell
python scripts/run_dev.py
```

### 6. (Opcional) Povoar dados sintéticos de demonstração

Para avaliação local com dados fictícios (cooperados, produtos, produção e lançamentos de exemplo):

```powershell
python scripts/seed_data.py
```

---

## Testes Automatizados e Qualidade

O projeto mantém isolamento estrito de testes (prevenindo acesso acidental a bases reais) e conformidade total com o Ruff.

### Linting

```powershell
ruff check .
```

### Execução da suíte de testes (Windows)

```powershell
.\.venv\Scripts\python.exe -B scripts\run_synthetic_tests.py
```

---

## Segurança e Desenvolvimento Seguro (SSDLC)

O Nexotiva foi construído seguindo práticas de **Secure Software Development Life Cycle (SSDLC)**, com foco em integridade financeira, privacidade e defesa em profundidade para ambientes desktop *offline-first*:

- **Referências adotadas:** **NIST SP 800-218 (SSDF)**, **OWASP ASVS / Cheat Sheet Series**, controles explícitos para classes **MITRE CWE** (CWE-22, CWE-79/80, CWE-89, CWE-208, CWE-284/862, CWE-400/409, CWE-1236), **RFC 8785 (JCS)**, **RFC 2104 (HMAC-SHA256)**, **Windows DPAPI** e diretrizes da **LGPD (Lei nº 13.709/2018)**.
- **Revisão Final de Segurança (FSR):** antes do empacotamento Windows, o código passa por revisões independentes de segurança, suíte de testes adversariais automatizados e validação de conformidade de licenças.

Consulte a documentação completa de controles, referências, limitações conhecidas e divulgação responsável em **[SECURITY.md](SECURITY.md)**.

---

## Empacotamento Windows (`.exe`)

Para gerar uma distribuição autônoma no diretório `dist/Nexotiva/` via PyInstaller (`--onedir`, preservando o vínculo dinâmico do PySide6/Qt6 e incluindo `LICENSE`, `NOTICE`, `LICENSES/LGPL-3.0.txt` e `LICENSES/GPL-3.0.txt`):

Use um ambiente Python só para o build, instalado pelo `requirements.lock` (as mesmas versões, conferidas por hash, que a CI testou):

```powershell
python -m venv .venv-build
.\.venv-build\Scripts\python.exe -m pip install --require-hashes -r requirements.lock
.\.venv-build\Scripts\python.exe scripts/build_exe.py
```

Antes de chamar o PyInstaller, o `build_exe.py` confere se cada pacote instalado tem exatamente a versão do `requirements.lock`. Se algum faltar ou divergir, o build para e lista as diferenças. O programa é sempre compilado do zero, sem aproveitar código de uma geração anterior.

O que entra no pacote está numa lista fechada, em `scripts/package_contents.py`. Do Qt vão só os módulos que o programa usa, todos sob LGPLv3; o teclado virtual, que é GPLv3, fica de fora. O build para se faltar um arquivo da lista, se aparecer um que não está nela ou se algum componente estiver sem aviso em `LICENSES/THIRD_PARTY.txt`. O `package_release.py` repete a conferência dos arquivos e dos avisos antes de criar o ZIP. Ao mudar uma dependência, gere os avisos de novo com `scripts/generate_third_party_licenses.py`, no ambiente do build.

Com o mesmo interpretador que gerou o executável, empacote a distribuição em uma pasta nova.

```powershell
.\.venv-build\Scripts\python.exe scripts/package_release.py dist/release-0.10.1
```

A pasta de saída inclui `Nexotiva-Windows.zip`, o inventário CycloneDX 1.6 do ambiente de build em `Nexotiva-build.cdx.json` e `SHA256SUMS.txt` para verificar os dois arquivos. O SBOM descreve os pacotes Python instalados no ambiente de build e contém o SHA-256 do executável empacotado.

Em uma máquina Windows sem banco de dados prévio, o executável oferece inicialização guiada na primeira abertura (ou pode ser provisionado via linha de comando com `Nexotiva.exe --init-db`). Para consultar a versão ou as opções de linha de comando disponíveis, utilize `Nexotiva.exe --version` ou `Nexotiva.exe --help`.

Para o uso diário, consulte o [manual do usuário](docs/manual_do_usuario.md). Para atualizar uma instalação existente, siga o [roteiro de atualização](docs/atualizacao.md), passo a passo: cópia de segurança, `--migrate`, administrador, conferência das unidades do histórico, conferência dos saldos e sincronização. O roteiro foi ensaiado sobre uma cópia de base no esquema `004_production_costs`.

**Pagamentos em mais de uma estação.** Atualize todas as estações para a mesma versão antes de retomar a troca de arquivos. Cada recebimento é uma baixa própria: duas estações podem receber a mesma venda sem conflito, e as baixas se somam. Recebido a mais e possível duplicidade aparecem como **Conferir** e são resolvidos em **Baixas** por estorno ou conferência. Vendas parciais antigas sem saldo confirmado ficam bloqueadas até um Gestor ou Administrador atestar o total recebido. Consulte a etapa 5 do [roteiro de atualização](docs/atualizacao.md).

Na atualização de qualquer base anterior para a revisão atual (`024_sale_ledger_sync_metadata`), guarde uma cópia de segurança verificada, encerre todas as instâncias abertas e execute `Nexotiva.exe --migrate` usando a conta Windows que opera a base (em PowerShell, confirme a saída e o código de retorno com `.\Nexotiva.exe --migrate | Out-Host; $LASTEXITCODE`; as linhas `INFO` são o andamento normal da migração). A migração `009` verifica previamente se há cooperados ativos com CPF duplicado (ignorando pontuação) e interrompe o processo de forma segura sem apagar registros caso encontre conflitos, exibindo apenas os dígitos finais mascarados para regularização manual. Na restauração de uma cópia anterior, o Nexotiva verifica a cópia e migra o banco em uma área privada antes de substituir a base ativa, exigindo novo login ao final. A política de confirmação de origem se aplica a essa operação. Depois de migrar uma base que já tinha movimentos de estoque, entre como administrador e abra Estoque → Posição de Saldos → **Conferir unidade do histórico**. Os registros antigos não têm unidade e as saídas desses produtos ficam bloqueadas até a conferência; a tela confirma todos os registros de um produto de uma vez, com a evidência consultada, e cada registro recebe auditoria própria. Consulte o [guia de recebimento em custódia](docs/receiving.md) para conferir unidades legadas e preparar a troca entre estações.

---

## Arquitetura e Estrutura do Projeto

```text
coopera/
├── docs/                    # Arquitetura, modelo de dados, offline-first e roadmap
├── scripts/                 # Utilitários (run_dev, seed_data, build_exe, testes)
├── src/
│   └── coopera/
│       ├── application/     # Serviços de aplicação, DTOs e protocolo sync v0.9
│       ├── domain/          # Entidades puras, value objects, cálculos e exceções
│       ├── infrastructure/  # SQLite/SQLAlchemy 2.0, Alembic, repositórios e transporte
│       ├── presentation/    # Interface gráfica PySide6 (views, diálogos, tema)
│       ├── utils/           # Formatação, validação, serialização e logging seguro
│       ├── config.py        # Configurações tipadas da aplicação
│       └── main.py          # Ponto de entrada
├── tests/                   # Testes unitários, de integração e isolamento
├── alembic.ini              # Configuração do Alembic
├── LICENSES/                # Textos integrais de terceiros (LGPL-3.0 e GPL-3.0)
├── LICENSE                  # Licença Apache 2.0
├── NOTICE                   # Atribuições e avisos de terceiros
├── SECURITY.md              # Política de segurança, SSDLC e referências adotadas
├── pyproject.toml           # Metadados, dependências e regras Ruff/Pytest
└── requirements.txt         # Lista de dependências
```

Documentação adicional:
- [Manual do usuário](docs/manual_do_usuario.md): primeiro uso, perfis, cada tela, rotina e cópias de segurança
- [Arquitetura do Sistema](docs/architecture.md)
- [Modelo de Dados](docs/data-model.md)
- [Princípios Offline-First](docs/offline-first.md)
- [Guia de Desenvolvimento](docs/development.md)
- [Roadmap](docs/roadmap.md)

---

## Contribuição

Contribuições são bem-vindas! Antes de abrir um Pull Request:
1. Siga a separação de camadas definida em [AGENTS.md](AGENTS.md) e [docs/architecture.md](docs/architecture.md).
2. Utilize `Decimal` para qualquer cálculo monetário.
3. Inclua testes automatizados e garanta `ruff check .` sem alertas.

---

## Licença

Este projeto é distribuído sob a **Licença Apache, Versão 2.0** — consulte o arquivo [LICENSE](LICENSE) para os termos completos e [NOTICE](NOTICE) para avisos de atribuição.

> **Aviso sobre componentes de terceiros:** a interface gráfica utiliza **PySide6 / Qt for Python**, distribuído sob **LGPLv3**. Em distribuições binárias (como pacotes gerados via PyInstaller), mantenha o vínculo dinâmico (`--onedir`) e inclua os respectivos avisos de licença conforme descrito em [NOTICE](NOTICE).

## Contribuições

Consulte [como contribuir](CONTRIBUTING.md) e o [guia de publicação](docs/publication.md).
