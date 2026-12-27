# Guia de Desenvolvimento do Nexotiva

Instruções para configuração do ambiente de desenvolvimento, execução, testes, migrações e compilação do executável.

---

## 1. Configuração do Ambiente

O projeto requer **Python 3.11+ (64-bit)** e utiliza `venv` para isolamento de pacotes.

```powershell
# Criação do ambiente virtual
python -m venv .venv

# Ativação no PowerShell
.\.venv\Scripts\Activate.ps1

# Instalação das dependências
python -m pip install -e ".[dev]"
```

---

## 2. Executando a Aplicação

### Modo Desenvolvimento
```powershell
python scripts/run_dev.py
```
ou executando o módulo principal:
```powershell
python -m coopera.main
```

### Povoamento Opcional com Dados Sintéticos de Demonstração
Para carregar dados fictícios de exemplo (cooperados sintéticos, produtos, entregas e transações financeiras):
```powershell
python scripts/seed_data.py
```

---

## 3. Gerenciamento do Banco de Dados e Migrações (Alembic)

O esquema do banco de dados SQLite é versionado através do Alembic:

* **Aplicar migrações pendentes**:
  ```powershell
  alembic upgrade head
  ```
* **Criar uma nova migração após alterar modelos**:
  ```powershell
  alembic revision -m "descricao_da_alteracao"
  ```
* **Reverter última migração** (somente desenvolvimento, em banco sintético):
  ```powershell
  alembic downgrade -1
  ```
  > **Atenção (A12):** a descida dos esquemas 013 a 018 apaga os dados de títulos, contribuições, custódia,
  > reservas, entregas, documentos, extrato, contratos, coleta, fixação, laudos e perfil de módulos
  > (`drop_table`). Faça backup antes e nunca rode a descida no banco de uma cooperativa. O aplicativo não
  > oferece a descida ao usuário.

---

## 4. Testes Automatizados

A suíte de testes cobre regras de domínio, cálculos com `Decimal`, serviços de aplicação, persistência SQLite e integridade da interface gráfica. Os checks de CI executam unitários e integração separadamente. O bootstrap sintético valida o contrato de teste com um duplo do sistema operacional.

No Windows, instale as dependências na .venv do repositório antes de executar os comandos abaixo. O executor cria uma sessão sintética descartável e mantém a entrada operacional da B0.1-R bloqueada. Se a guarda lexical rejeitar o caminho temporário padrão, configure TEMP e TMP na sessão do PowerShell para um diretório de testes dedicado, com caminho aceito pelo validador lexical.

* **Executar a suíte ampliada, incluindo os ensaios experimentais do controlador**:
  ```powershell
  .\.venv\Scripts\python.exe -B scripts\run_synthetic_tests.py
  ```
* **Executar apenas testes unitários**:
  ```powershell
  .\.venv\Scripts\python.exe -B scripts\run_synthetic_tests.py unit
  ```
* **Executar apenas testes de integração**:
  ```powershell
  .\.venv\Scripts\python.exe -B scripts\run_synthetic_tests.py integration
  ```

### Fuzzing (Atheris)

O workflow `Fuzzing` roda, a cada pull request, alvos do [Atheris](https://github.com/google/atheris) sobre o código que lê texto digitado: CPF e CNPJ (`fuzz/fuzz_documentos.py`), valores em reais e quantidades (`fuzz/fuzz_valores.py`) e a validação lexical de caminhos (`fuzz/fuzz_caminhos.py`). Cada alvo diz no início quais propriedades confere. Nos pull requests cada um roda 60 segundos; na execução semanal, 10 minutos. Uma entrada que quebra uma propriedade fica anexada à execução como artefato `crashes-<alvo>`.

O Atheris só tem pacote para Linux. Para rodar um alvo numa máquina Linux ou no WSL:

```bash
python -m pip install --require-hashes --no-deps -r fuzz/requirements.txt
PYTHONPATH=src python fuzz/fuzz_valores.py -max_total_time=60
```

No Windows, `tests/unit/test_fuzz_harnesses.py` confere as mesmas propriedades com casos de borda, sem o Atheris.

---

## 5. Qualidade e Linting (Ruff)

Utilizamos o **Ruff** para análise estática de código e conformidade de estilo:

* **Verificar problemas de código**:
  ```powershell
  ruff check .
  ```
* **Corrigir automaticamente problemas aplicáveis**:
  ```powershell
  ruff check --fix .
  ```

O conjunto de regras fica em `pyproject.toml`. Além do estilo, ele inclui regras que apontam defeitos e riscos de segurança (flake8-bandit, flake8-datetimez, tryceratops, pylint, entre outras). Cada exceção está anotada ali com o motivo, e cada `# noqa` no código diz por que aquela linha é intencional. A CI recusa o pull request com qualquer alerta.

---

## 6. Geração do Executável Windows (.exe) com PyInstaller

Para gerar a distribuição autônoma que funciona sem requerer Python instalado na máquina final:

```powershell
# Ambiente só para o build, com as versões travadas (o script recusa qualquer outro)
python -m venv .venv-build
.\.venv-build\Scripts\python.exe -m pip install --require-hashes -r requirements.lock

# Gerar o executável, sempre do zero
.\.venv-build\Scripts\python.exe scripts/build_exe.py
```

O comando produzirá:
* Diretório: `dist/Nexotiva/`
* Arquivo executável: `dist/Nexotiva/Nexotiva.exe`
* Recursos incluídos: `alembic.ini` e diretório de migrações embutido.

A receita é uma só: o `build_exe.py` chama o PyInstaller com o `COOPERA.spec`. O que pode ir no pacote está em `scripts/package_contents.py`:

* `QT_FILES`: os arquivos do Qt que o programa usa. Se o código passar a importar outro módulo do Qt, acrescente-o aqui depois de conferir a licença dele.
* `PYTHON_PACKAGES` e `BINARY_COMPONENTS`: de onde vem cada pacote e cada DLL. Um arquivo sem componente, ou um componente sem aviso em `LICENSES/THIRD_PARTY.txt`, para o build.
* `LICENSES/components/`: os textos de licença do que vem embutido em DLLs, como OpenSSL, SQLite e FreeType. Ao mudar a versão do Python ou do Qt, confira se ainda são os mesmos.
