# Bilhetador — bilhetagem de impressão

Sistema próprio de contabilização de impressões (print accounting) para os servidores de impressão
Windows Server 2016, com cerca de 1.100 usuários. Ele reproduz as funcionalidades principais de
soluções comerciais como o PaperCut (coleta por servidor, custo por página, cotas, integração com o
AD e relatórios), mas foi escrito do zero, sem código nem marca de terceiros.

| Parte | Tecnologia | Onde roda |
|---|---|---|
| Agente coletor | PowerShell 5.1 + tarefa agendada (SYSTEM) | Cada servidor de impressão |
| API + painel | Python 3.13, FastAPI, SQLAlchemy | Servidor central (Docker) |
| Banco | PostgreSQL 16 | Servidor central (Docker) |
| Proxy TLS | nginx | Servidor central (Docker) |

Detalhes de arquitetura, modelo de dados e decisões em [docs/ARQUITETURA.md](docs/ARQUITETURA.md).

## Funcionalidades

- **Inventário** das impressoras a cada hora: driver, IP/porta, compartilhamento, local, cor, duplex padrão e status (toner, papel, offline).
- **Coleta** dos eventos 307 e 805 do log `PrintService/Operational`: usuário, estação, impressora,
  documento, páginas, cópias e cor. Fila local quando a API está fora e envio idempotente.
- **Custo por página** PB e cor, por impressora (com tarifa padrão). O custo é gravado no momento da
  impressão, então mudar a tarifa não altera o histórico.
- **Cotas mensais** em páginas por usuário e por setor, com situação Dentro, Atenção (80%) e Excedida.
- **Active Directory**: login pelo AD com perfis por grupo (Administrador ou Consulta), sincronização
  de usuários, setores (`department`) e centro de custo (atributo configurável).
- **Painel** com KPIs, comparação com o período anterior, páginas por dia (PB e cor), composição,
  ranking de usuários, setores e impressoras, e saúde dos agentes.
- **Relatórios** por setor, usuário, impressora e servidor, e **extrato** filtrável, todos com
  exportação CSV pronta para Excel pt-BR.
- **Gráficos comparativos** nos relatórios: período atual contra o anterior (indicadores e tendência
  diária), tendência de 12 meses PB e cor, mapa de calor por dia da semana e hora, uso por hora e por
  dia, tamanho dos trabalhos, composição (cor, frente e verso, servidores), setores, impressoras e
  usuários contra o período anterior, e custo por centro de custo. Cada gráfico tem a tabela dos dados.
- **Auditoria** de logins e alterações administrativas.
- **Cópias das impressões** com rodízio (padrão 30 dias, configurável em Segurança > Cópias das impressões):
  o agente envia o arquivo de spool de cada trabalho, o servidor guarda comprimido e criptografado e
  uma rotina diária apaga as cópias mais antigas que o prazo. O extrato e os relatórios mantêm todo o
  histórico. Desligado por padrão; ver e baixar exige permissão própria e cada download vai para a auditoria.

## Implantação

### 1. Servidor central (Linux com Docker)

```bash
cd bilhetador
cp .env.example .env               # preencha senhas, AD e tarifas
openssl rand -hex 32               # cole em BILHETADOR_SECRET_KEY
mkdir certs                        # bilhetador.crt / bilhetador.key da CA interna
docker compose build
docker compose run --rm app python -m app.cli hash-password   # cole em BILHETADOR_ADMIN_PASSWORD_HASH
docker compose up -d
```

Acesse `https://<servidor>/`. A sincronização com o AD pode ser feita pelo botão em **Usuários** e
agendada diariamente:

```bash
# crontab do host
0 6 * * * cd /opt/bilhetador && docker compose exec -T app python -m app.cli ad-sync
```

Pré-requisitos do AD: uma conta de serviço só leitura (`BILHETADOR_LDAP_BIND_DN`) e dois grupos,
um para administradores e outro para consulta. Use `ldaps://`.

### 2. Agente em cada servidor de impressão (Windows Server 2016)

1. No painel, em **Servidores**, cadastre `PRINTSRV01` (por exemplo) e copie a chave exibida.
2. No servidor de impressão, no PowerShell como Administrador, baixe os scripts direto do Bilhetador e instale:

```powershell
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
New-Item -ItemType Directory C:\Temp\bilhetador -Force | Out-Null; cd C:\Temp\bilhetador
foreach ($f in 'Install-Agent.ps1','Bilhetador-Agent.ps1') {
  Invoke-WebRequest "https://bilhetador.empresa.local/agent/$f" -OutFile $f -UseBasicParsing }
Set-ExecutionPolicy -Scope Process Bypass -Force
.\Install-Agent.ps1 -ApiUrl https://bilhetador.empresa.local -ApiKey blt_...
# -ImportHistory envia também o que já existe no log
```

O instalador habilita o log `PrintService/Operational` (256 MB), grava a chave cifrada com DPAPI da
máquina em `C:\ProgramData\Bilhetador` (acesso só para SYSTEM e Administradores) e cria a tarefa
**Bilhetador Agent**, que roda a cada minuto. O certificado do servidor central precisa ser
confiável no Windows (CA interna distribuída por GPO).

Repita para os três servidores. Cada servidor tem a sua chave, que pode ser rotacionada pelo painel.

### Homologação com dados fictícios

```bash
docker compose run --rm app python -m app.cli seed-demo   # 3 servidores, 1.100 usuários, ~30 mil trabalhos
```

## Desenvolvimento

```bash
cd server
pip install -r requirements-dev.txt
python -m pytest -q
BILHETADOR_DATABASE_URL=sqlite:///dev.db BILHETADOR_SECRET_KEY=dev BILHETADOR_COOKIE_SECURE=false \
  uvicorn app.main:app --reload
```

A documentação interativa da API fica em `/api/docs`.

## Limitações conhecidas (fase 1)

- **Duplex** não aparece nos eventos do Windows, então o campo fica vazio. A fase 2 prevê um serviço
  nativo que lê o DEVMODE do trabalho no spooler.
- **Bloqueio por cota em tempo real** (pausar ou cancelar o trabalho antes de imprimir) também exige o
  serviço nativo. Hoje as cotas são monitoradas, não bloqueadas.
- Alguns drivers já informam no evento 307 o total de páginas multiplicado pelas cópias. Nesse caso,
  ajuste `BILHETADOR_PAGES_INCLUDE_COPIES=true`.
- Se os nomes de documentos vierem genéricos, habilite a GPO *Permitir nome do trabalho nos logs de
  eventos* (Impressoras). Para LGPD, `BILHETADOR_STORE_DOCUMENT_NAMES=false` deixa de gravar os nomes.
- Identidade visual: as cores seguem a paleta institucional Unimed. O arquivo
  `server/app/static/logo.svg` é um ícone provisório. Substitua pelo logotipo oficial fornecido pelo
  Marketing, e a fonte *Unimed Sans* é usada automaticamente se estiver instalada nas estações.

## Usuários, insumos e alertas

- **Usuários**: criação e edição manual, importação CSV, ações em massa (cota, setor, crédito, ativar/desativar, restrição), saldo com lançamentos e histórico por usuário.
- **Insumos**: níveis de toner/cilindro/fusor por impressora (lidos por SNMP pelo agente 1.2, **recurso experimental, ainda não validado em campo**) e estoque do almoxarifado com entradas, saídas e mínimo.
- **Alertas**: painel colorido (crítico em vermelho, atenção em laranja) e e-mail HTML com as mesmas cores. O servidor de e-mail é configurado em *Alertas > Configurar SMTP* (permissão *Gerir acessos*), com modelos para Gmail, Microsoft 365 e relay interno, botão *Testar conexão* com mensagem de erro explicada e senha guardada criptografada (chave derivada da `BILHETADOR_SECRET_KEY`; se ela mudar, informe a senha de novo). A configuração do painel tem prioridade sobre `BILHETADOR_SMTP_*` do `.env`, que continua valendo como alternativa. Cadastre destinatários em *Alertas > Novo destinatário* (um ou vários e-mails de uma vez). Cada destinatário tem assuntos, gravidade mínima (atenção e críticos, ou só críticos), dias da semana e faixa de horário (pode virar a noite, ex.: 19h às 7h), com a opção de receber críticos a qualquer hora. Fora do horário o aviso espera o próximo horário daquele destinatário. Em *Regras de envio* ficam o intervalo de verificação, a repetição dos avisos (padrão 24 h, suspensa ao reconhecer) e os limites de toner; valem na hora, sem reiniciar.
- No agente: `Install-Agent.ps1 -SnmpCommunity <comunidade>` ou `-NoSnmp`. Reinstale o agente nos servidores para ativar a leitura de toner.

## Filtros

Todas as telas têm barra de filtros (no celular ela abre pelo botão **Filtros**; **Limpar filtros** zera tudo).
Painel, Extrato e Relatórios compartilham os mesmos filtros: setor, servidor, impressora, cor, frente e verso, faixa de páginas, nome do documento e estação. O Extrato ainda busca por usuário/impressora/documento e ordena por data, páginas ou custo; a exportação CSV respeita os filtros ativos.
Usuários filtram também por restrição, origem, cota (inclui "perto da cota") e páginas no mês. Cotas, Impressoras, Setores, Servidores, Insumos e Alertas filtram por texto e situação; Auditoria por detalhe, autor, ação e datas.

## Acessos, permissões e relatórios

- **Administrar usuários** (menu Segurança, permissão *Gerir acessos*): cadastre quem entra no painel, com login do AD ou senha do painel, perfil e escopo de setores.
  - **Contas:** dados, cargo, observações, prazo de validade, permissões, senha (com gerador e troca obrigatória no próximo login), desbloqueio, linha do tempo e ações em lote.
  - **Perfis:** os prontos (Administrador, Gestor de setor, Operador de impressão, Consulta) e os criados por você, com tabela comparativa. Editar um perfil muda na hora todas as contas que o usam.
  - **Sessões:** quem está conectado, de qual aparelho e IP, com opção de encerrar.
  - **Política de segurança:** duas etapas (opcional, para administradores ou para todos), regras de senha, bloqueio por tentativas, duração e inatividade da sessão. O bloqueio vem ligado: 8 erros, 15 minutos. Senha errada do AD não conta, porque o domínio já tem o bloqueio dele.
  - Ninguém concede permissão ou setor que não tem, nem altera uma conta com mais poder que a própria.
- **Minha conta** (clique no avatar): troca da própria senha, duas etapas com aplicativo autenticador (Microsoft, Google etc.) e códigos de recuperação, e sessões abertas. A chave das duas etapas é criptografada com a `BILHETADOR_SECRET_KEY`: se ela mudar, use *Redefinir duas etapas* em cada conta. O administrador do `.env` não usa duas etapas; deixe-o só para contingência.
- **Busca rápida:** `Ctrl+K` abre telas, ações, usuários e impressoras. **Aparência** (ícone de paleta): estilo Futurista ou Clássico, modo claro ou escuro e cor de destaque.
- **Escopo:** Um gestor com escopo só vê usuários, impressões e cotas dos setores dele. Permissões valem na hora: desativar a conta encerra a sessão.
- Sem conta cadastrada, quem está nos grupos do AD configurados continua entrando (Administrador ou Consulta). O administrador local do `.env` sempre tem acesso total.
- **Detalhe da impressão**: clique em qualquer linha do extrato (ou do histórico do usuário) para ver todos os dados do trabalho e filtrar por usuário, impressora ou estação.
- **Adicionar**: impressoras/copiadoras sem agente (*Impressoras > Nova impressora*) e impressões manuais (*Extrato > Lançar impressão*), ambas auditadas.
- **Exportação em PDF, Excel (.xlsx) e CSV** em extrato, relatórios (setor, usuário, impressora, servidor, estação, dia e mês), cotas, usuários, impressoras, setores, servidores, insumos, auditoria e acessos. Os arquivos levam os filtros aplicados, quem gerou e quando; o PDF traz o hash SHA-256 do conteúdo no rodapé. Exportar auditoria ou acessos também fica registrado na auditoria.

## Autoatendimento, reembolsos, grupos e relatórios agendados

- **Meu consumo (portal do colaborador):** qualquer pessoa da rede entra com o login do Windows e vê só as próprias impressões, cota, saldo e gráfico dos últimos 30 dias. Não enxerga nada da gestão (as demais rotas respondem 403). Desligue com `BILHETADOR_PORTAL_ENABLED=false`.
- **Reembolsos:** o colaborador pede reembolso de uma impressão com problema em até 30 dias. Quem tem a permissão *Gerir reembolsos* aprova (o valor volta como crédito no saldo) ou recusa, com comentário. O gestor também pode reembolsar direto pelo detalhe da impressão. Tudo vai para a auditoria.
- **Grupos de usuários:** juntam pessoas de setores diferentes (plantonistas, residentes, diretoria) com cota própria. Aparecem como filtro no extrato, relatórios, painel e usuários, no relatório "Por grupo" e em Cotas. Membros podem ser adicionados por login ou em lote na tela de Usuários.
- **Relatórios agendados:** qualquer relatório (consumo por setor, usuário, impressora, grupo..., extrato, cotas e auditoria) em PDF ou Excel, diário, semanal ou mensal, enviado por e-mail a partir das 7h depois que o período fecha. Usa o mesmo SMTP dos alertas e respeita o escopo de setores de quem criou. "Baixar prévia" gera o arquivo sem enviar.

## Controle de impressão (regras, cotas e liberação)

Tudo vem **desligado**. O controle é ligado fila por fila em *Controle de impressão* (permissão *Criar regras de impressão*).

| Modo da fila | O que acontece |
|---|---|
| Desligado | Nada muda: só bilhetagem, como antes. |
| Só monitorar | O agente informa cada trabalho e o painel mostra o que **aconteceria** (bloquear, reter). Nada é pausado. |
| Aplicar regras | O trabalho é pausado ao chegar, o servidor avalia as regras e ele é liberado ou excluído em 1 a 2 segundos. |
| Reter até liberar | Todo trabalho fica retido até o próprio usuário clicar em "Imprimir agora" no portal (ou um operador liberar). Não liberados são descartados após 8 h (`BILHETADOR_CONTROL_HOLD_HOURS`). |

**Regras**: avaliadas por prioridade; a primeira que casar decide. Podem valer para todos, um setor, um grupo, uma impressora ou um usuário, e combinar condição (sempre, cota do mês estourada, saldo insuficiente, usuário restrito) com cor, número mínimo de páginas, nome do documento e horário. Ação: bloquear, reter até liberar ou permitir (exceção).

**Falha aberta**: se o servidor central ficar mais de 120 s sem responder (`BILHETADOR_CONTROL_FAIL_OPEN_SECONDS`), o agente libera o que pausou. O hospital nunca fica sem imprimir por causa do Bilhetador.

### Roteiro de teste numa fila só

1. No servidor de impressão, reinstale o agente com o controle (mesma chave, ou gere uma nova):
   `.\Install-Agent.ps1 -ApiUrl https://bilhetador.empresa.local -ApiKey blt_xxx -EnableControl`
2. Na fila escolhida: Propriedades > Avançado > marque *Iniciar a impressão após o spool da última página*.
3. No painel, coloque só essa fila em **Só monitorar**, crie uma regra (ex.: bloquear colorido acima de 10 páginas) e imprima alguns testes. Confira em *Trabalhos nas filas controladas* se a simulação está certa.
4. Passe a fila para **Aplicar regras** e repita: o trabalho bloqueado some da fila; o permitido imprime.
5. Teste **Reter até liberar**: imprima, abra o portal (mesmo login do Windows), clique em *Imprimir agora*.
6. Teste a falha aberta: pare o container `app` por 3 minutos com um trabalho pausado; ele deve sair sozinho.
7. Logs no servidor Windows: `C:\ProgramData\Bilhetador\logs\control.log`.

Limitações: o Windows não informa a cor de cada trabalho na fila, então a regra de cor usa a configuração padrão da fila; o número de cópias é lido depois, na bilhetagem. Para desligar tudo de uma vez, volte as filas para *Desligado* (o agente para de agir em até 1 minuto).

## Identidade dos relatórios

Todos os PDFs e planilhas (relatórios, extrato, cotas, auditoria, acessos e os enviados por e-mail) saem com o cabeçalho institucional: logo, **Unimed São Carlos**, **TI - Infraestrutura, Redes e Operações**, data e autor da emissão, e no rodapé a classificação do documento, o hash de integridade e a paginação. O PDF termina com campos de assinatura (responsável e conferência).

Para ajustar: *Segurança > Identidade dos relatórios* (permissão *Gerir acessos*). O logo é enviado ali mesmo (PNG ou JPEG até 1 MB, regravado e reduzido para 600 px) e fica guardado no banco, sem arquivo no servidor.

## Alertas, falhas e insumos em detalhe

- **Tela de Alertas**: indicadores (críticos, atenção, reconhecidos, resolvidos em 7 dias) e cada alerta mostra assunto, há quanto tempo está ativo, quem reconheceu e **O que fazer**. Clique para abrir o detalhe: orientação, quando começou, quantos e-mails saíram, e atalhos para a impressora, o item de estoque ou o servidor.
- **Reconhecer**: quem tem *Gerir alertas* marca "estou tratando" com comentário (ex.: número do chamado). Alerta reconhecido para de repetir o e-mail a cada 24 h; se agravar (atenção para crítico), o reconhecimento cai e o aviso volta. Fica na auditoria.
- **Histórico de ocorrências**: cada alerta vira uma ocorrência com abertura, encerramento, duração e quem tratou, com filtros e exportação em PDF/Excel/CSV (inclui tempo médio até resolver).
- **Ficha da impressora** (clique no card em *Insumos* ou na linha em *Impressoras*): níveis com gráfico de tendência, consumo por dia e **previsão de quando cada insumo acaba**, falhas em aberto, histórico de ocorrências, uso em 30 dias, estoque compatível e trocas registradas.
- **Ficha do item de estoque** (clique na linha): saldo, cobertura em dias, sugestão de compra, valor em estoque, entradas e saídas por mês e impressoras que mais consumiram.
- A previsão usa as leituras SNMP desde a última troca (guardadas por 400 dias). Precisa de alguns dias de leitura para ficar confiável.

## Chamados e pedidos de insumo ao fornecedor

Menu *Chamados*. Cadastre o fornecedor do contrato (ex.: Futura Digital) com o **e-mail de abertura de chamados**, cópias, portal, nº do contrato e SLA em horas. Na ficha de cada impressora, use *Editar fornecedor, série e patrimônio*.

- **Abrir chamado / Solicitar insumo**: pela ficha da impressora, pelo detalhe de um alerta (já vem preenchido com o problema, o insumo e a orientação) ou em *Chamados > Novo chamado*.
- Cada chamado recebe um protocolo interno (`CH-2026-00001`) e vai por e-mail ao fornecedor no padrão Unimed, com série, patrimônio, local, IP, níveis de insumo lidos por SNMP e contato no local. Sem e-mail do fornecedor ou sem SMTP, o chamado fica registrado só no Bilhetador e pode ser enviado depois.
- Acompanhamento: situação (aberto, enviado, em atendimento, resolvido, cancelado), protocolo do fornecedor, comentários e linha do tempo. Indicadores de chamados em aberto, urgentes, SLA estourado e tempo médio até resolver; exportação em PDF, Excel e CSV.
- Permissão *Abrir chamados e pedidos de insumo* (incluída no perfil Operador). O Bilhetador não acessa o portal do fornecedor: o botão *Portal do fornecedor* só abre o site.

### Integração com o portal da Futura Digital

Em **Chamados › Portal da Futura**, cadastre o login de cada sede (o CNPJ da sede e a senha do site
futuradigitalsc.com.br). A senha fica criptografada no banco com chave derivada da `BILHETADOR_SECRET_KEY`
e nunca volta para a tela. O Bilhetador então, com a sessão de cada sede:

- **Equipamentos:** importa a lista "Meus Equipamentos" e liga cada um à impressora pelo nº de série
  (ou manualmente, na lista de equipamentos da sede).
- **Toner:** o pedido de insumo de uma impressora ligada sai direto pelo portal, com o contador atual
  que o portal exige. Sem contador, ou se o portal recusar, o pedido segue por e-mail.
- **Manutenção:** o chamado de manutenção abre a OS no portal (formulário "Nova Ordem de Serviço") com assunto,
  descrição, código do painel, contador e o protocolo interno. O nº da OS volta para o chamado. Exige o
  "e-mail do solicitante" no login da sede; sem ele, ou se o portal recusar, segue por e-mail.
- **Patrimônio:** é lido do portal e preenchido na impressora quando ainda não está cadastrado.
- **Leitura:** envia a leitura mensal dos contadores (referência do mês atual).
- **Ordens de serviço:** lê "Minhas Ordens de Serviço" a cada `BILHETADOR_PORTAL_SYNC_MINUTES` (padrão 30;
  0 = só manual). Um chamado cujo protocolo do fornecedor é o nº da OS passa para "Em atendimento" e
  "Resolvido" sozinho, conforme a OS anda no portal.

A integração usa as mesmas páginas e os mesmos handlers que o navegador usa. Se a Futura mudar o site, a
sincronização mostra "Falha" no painel e os pedidos voltam a sair por e-mail, sem perder nada.


## Cópias das impressões (rodízio de 30 dias)

1. Atualize o servidor central (`git pull`, `docker compose build`, `docker compose up -d`). O volume
   `archive` guarda os arquivos em `/data/archive`. Na instalação Windows sem Docker, acrescente ao `.env`
   `BILHETADOR_ARCHIVE_DIR=C:\Bilhetador\data\archive` e reinicie a tarefa.
2. Em cada servidor de impressão, reinstale o agente com `-EnableArchive` (mesmos parâmetros de antes).
3. No painel, em **Segurança > Cópias das impressões**, marque "Guardar cópias", confirme o aviso aos
   colaboradores (LGPD) e ajuste o prazo (padrão 30 dias), o tamanho máximo por arquivo e o espaço livre mínimo.

O agente liga "Manter documentos impressos" nas filas, envia cada cópia e remove o trabalho guardado da
fila. Se o servidor central ficar fora, os trabalhos guardados há mais de 24 h são removidos para não encher
o disco do servidor de impressão.

**Visualizar antes de baixar:** o servidor converte cada cópia em PCL, PostScript ou XPS para PDF em segundo
plano (Ghostscript, GhostPCL e GhostXPS, compilados na imagem Docker a partir do código oficial da Artifex).
O PDF também fica criptografado e entra no mesmo rodízio. Na tela, **Visualizar** abre o PDF dentro do painel,
e cada abertura vai para a auditoria, assim como cada download (PDF ou original). Filas que enviam EMF
("Habilitar recursos avançados de impressão" ligado na fila do Windows) não têm visualização, só o original.

**Etiquetas (ZPL e EPL):** impressoras térmicas, como Zebra, Argox e Elgin, recebem comandos da linguagem
da etiqueta, e não uma página comum. O próprio app desenha esses comandos (textos, caixas, gráficos `^GF`/`GW`,
código de barras e QR Code) e gera o PDF, sem programa nem serviço externo. Fontes da impressora são trocadas
por uma de tamanho equivalente (DejaVu Sans, instalada na imagem), então a letra pode diferir um pouco da
impressa. DataMatrix, PDF417 e outros tipos menos comuns aparecem como uma caixa com o conteúdo.
Cópias de etiqueta gravadas antes desta versão como "Outro (RAW)" são reprocessadas sozinhas.
O primeiro `docker compose build` depois desta versão compila os conversores e demora mais (de 5 a 15 min);
os seguintes usam o cache. Evite `--no-cache`, que recompila tudo. As cópias são criptografadas com chave derivada da `BILHETADOR_SECRET_KEY`: trocar a chave
torna as cópias existentes ilegíveis.

Estimativa de espaço: com 5 a 20 mil trabalhos por dia, conte de 5 a 50 GB por dia antes da compressão,
conforme o driver. Acompanhe o indicador "Média por dia" e a previsão para o prazo na própria tela.
