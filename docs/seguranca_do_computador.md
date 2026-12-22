# Como proteger os dados do Nexotiva no computador

O Nexotiva guarda tudo no próprio computador: cadastro dos cooperados (com CPF), vendas, finanças, cópias de segurança e as chaves da sincronização. Quem conseguir abrir a pasta de dados consegue ler essas informações. Este guia diz o que fazer para que só as pessoas certas consigam.

## O que o Nexotiva já faz sozinho

- **Pasta nova só para você.** Quando o Nexotiva cria uma pasta de dados, de cópias de segurança, de registros ou de sincronização, ela já nasce liberada só para a sua conta do Windows (e para o próprio sistema e os administradores do computador). Outras contas do mesmo computador não conseguem abrir.
- **Pasta que já existia não é mexida.** Se a pasta de dados já existia antes, o Nexotiva não muda as permissões dela. Em vez disso, ele avisa o Administrador logo depois da entrada quando encontra um destes riscos:
  - a pasta está liberada para "Todos", "Usuários", "Usuários autenticados" ou outros grupos amplos;
  - a pasta está num pen drive, cartão de memória ou pasta de rede;
  - o disco usa FAT32 ou exFAT, formatos que não têm permissão por usuário.
- **Pacotes de sincronização protegidos.** Os arquivos trocados entre estações vão criptografados.

## O que você precisa fazer

1. **Uma conta do Windows para cada pessoa.** Não compartilhe a mesma conta do Windows entre operadores. Cada pessoa que usa o computador deve entrar com a própria conta e a própria senha. Dentro do Nexotiva, cada pessoa também tem o seu próprio usuário.
2. **Deixe a pasta de dados no disco do computador.** O lugar padrão (`%LOCALAPPDATA%\COOPERA`) já é protegido pelo Windows. Não aponte a pasta de dados para pen drive, cartão ou pasta de rede. Pen drive é para levar **cópias de segurança**, não para guardar a base em uso.
3. **Ative o BitLocker** (Configurações do Windows → Privacidade e segurança → Criptografia do dispositivo, ou Painel de Controle → Criptografia de Unidade de Disco BitLocker). Com ele, se o notebook for perdido ou roubado, ninguém consegue ler o disco sem a sua senha. Guarde a chave de recuperação do BitLocker num lugar seguro, fora do computador.
4. **Bloqueie a tela ao sair de perto** (tecla Windows + L).
5. **Guarde as cópias de segurança com cuidado.** Um arquivo `.coopera-backup` contém os dados da cooperativa. Ligue a proteção em **Cópias de Segurança → Proteger com Frase-senha...** e guarde a folha de recuperação longe do pen drive. Mesmo protegido, deixe o pen drive guardado, como se fosse um documento importante.

## Se aparecer o aviso "Proteção da pasta de dados"

O aviso mostra qual pasta tem o problema e qual é o risco. O Nexotiva continua funcionando normalmente. Para resolver:

- se a pasta está em pen drive ou rede, faça uma cópia de segurança, volte a usar a pasta padrão e restaure a cópia;
- se a pasta está liberada para outros grupos, peça a quem cuida do computador para deixar a pasta só para a conta de quem usa o Nexotiva (botão direito na pasta → Propriedades → Segurança).

## Risco que continua existindo

Qualquer programa que rode **na mesma conta do Windows** consegue ler a pasta de dados e abrir as chaves da sincronização, que são protegidas pelo próprio Windows (DPAPI) para essa conta. O Nexotiva não tem como impedir isso sem pedir uma senha extra a cada abertura. Por isso as recomendações 1 e 3 acima são importantes: conta individual para cada pessoa e disco criptografado.

Este risco foi avaliado e aceito pelo responsável pelo produto em 12/12/2026 (achado S09 da auditoria de segurança).
