# Pacote para revisão da autoridade independente B0.1-R

O pacote reúne o runtime, as dependências permitidas, o código da etapa 07 já existente e o plano de ensaio. O estado `review_only` identifica um artefato para revisão estática no Host. A configuração do Windows Sandbox mantém a rede desativada, monta a entrada somente para leitura, usa uma saída exclusiva e fica sem comando automático de logon.

## Preparar e verificar no Host

Em um checkout limpo, execute o módulo `tests.experimental_authority_package` com o Python de testes do projeto, a partir da raiz do repositório.

```powershell
python -B -m tests.experimental_authority_package package --base-dir <diretorio-existente> --site-packages <dependencias-locais>
python -B -m tests.experimental_authority_package verify <diretorio-da-sessao-gerado>
```

A preparação cria uma sessão nova e a saída permanece vazia. A conferência no Host valida a configuração, os mapeamentos e o SHA-256 dos arquivos do pacote. Os hashes detectam alterações em relação ao manifesto recebido. Use também o SHA-256 do próprio manifesto, fornecido com o pacote para revisão, para conferir a cópia.

## O que a revisão deve decidir

- O caso `T1` da etapa 08 usa uma conta descartável sem atribuição de direitos. Ele mede os privilégios do controlador e o SID e nível do token de thread durante a impersonação. Não executa a criação dos filhos do controle e do AppContainer, nem consulta o perfil. O lançador e o controlador auxiliares são encerrados e a conta é removida após confirmação. O relatório é `C:\out\independent-t1.json`.

- Conferir os destinos no `.wsb` e os únicos direitos candidatos na matriz do plano. Ambos são limitados ao SID descartável do controlador no convidado.
- A etapa 07 oferece o modo explícito `-Independent`. O provisionador deve iniciar o controlador padrão com um handle local retido do lançador e entregar uma única linha JSON pela entrada privada. Os campos são `host_session_id`, `guid`, `launch_id`, `controller_sid`, `launcher_process_handle`, `launcher_pid` e `launcher_creation_time_100ns`. A etapa confere sessão, papéis, PID e criação pelo handle. O token primário é lido do processo retido e precisa ter o SID do lançador previsto. A credencial do lançador e o número do handle ficam fora dos relatórios.
- A variante confinada roda após o controle comum e usa o mesmo token do lançador. A etapa mede a DACL dos objetos e avalia separadamente os direitos do controlador, do lançador e, quando aplicável, do token do AppContainer suspenso. Uma concessão a um observador ou uma falha de medição reprova a fase. O relatório independente é gravado em `C:\out\independent-creation-probe.json`. A etapa termina os filhos ainda suspensos. O provisionador retém a responsabilidade por terminar o lançador e reverter a política de privilégios. [API AccessCheck da Microsoft](https://learn.microsoft.com/en-us/windows/win32/api/securitybaseapi/nf-securitybaseapi-accesscheck).
- A etapa 08 recebe um caso explícito. Ela cria uma conta local padrão exclusiva, inventaria os direitos LSA diretos e adiciona somente a diferença autorizada para o caso. Confere os privilégios no token do novo logon e duplica para o controlador somente consulta limitada e sincronização sobre o lançador retido. Após confirmar os términos, retira apenas os direitos introduzidos, compara o inventário com o inicial e remove o perfil e a conta. [Administração de direitos LSA](https://learn.microsoft.com/windows/win32/secmgmt/managing-account-permissions).
- A saída `authority-provisioner.json` identifica os privilégios no token e o estado da reversão. Se a entrega do handle, a prova ou o término falhar, preserve também `independent-creation-probe.json` quando presente. Término inconclusivo mantém os recursos e bloqueia a reversão automática até revisão. Os relatórios omitem credenciais e valores de handles.
- Após aprovação da execução, começar por P0 em convidado novo, depois das etapas 01, 02 e 06. Manter um caso por sessão. P1 e P2 dependem de erro 1314 no caso anterior e revisão explícita. A retirada para demonstrar minimalidade (P3) ainda não está automatizada. A entrega entre contas, acesso às pastas como conta padrão, aberturas reais por observadores, pai e reversão LSA exigem confirmação física. O pacote de revisão segue sem comando automático de logon.
- A classificação desta entrega depende de verificações no Host. A criação suspensa, a separação de identidades, a contenção real e a reversão da política exigem a rodada física descrita no plano.

[Plano do ensaio](superpowers/plans/2026-11-21-ensaio-criacao-autoridade-b01r.md).
