# Arquitetura do Bilhetador

## Visão geral

```
 PRINTSRV01 ─┐  Agente PowerShell (tarefa SYSTEM, 1/min)
 PRINTSRV02 ─┼─ lê PrintService/Operational (307 + 805) ──HTTPS + X-Agent-Key──┐
 PRINTSRV03 ─┘  fila local em C:\ProgramData\Bilhetador\queue                  │
                                                                                ▼
                         nginx (TLS) ──► FastAPI (API + painel estático) ──► PostgreSQL
                                                │
                                                └── LDAPS ──► Active Directory
                                                    (login por grupo + sincronização)
```

## Por que coletar pelos eventos do Windows

| Opção | Prós | Contras |
|---|---|---|
| **Eventos 307/805** (escolhida, fase 1) | Nativo, sem driver ou DLL no spooler, sem risco para a impressão, auditável | Sem duplex; sem bloqueio em tempo real |
| WMI `Win32_PrintJob` | Dados enquanto o trabalho está na fila | Polling perde trabalhos rápidos |
| Serviço nativo com `FindFirstPrinterChangeNotification` + DEVMODE (fase 2) | Cor e duplex confiáveis, permite pausar/cancelar por cota | Exige serviço .NET/C++ e testes de homologação no spooler |

O evento **307** traz `JobId`, documento, usuário, estação, impressora, porta, bytes e páginas. O
**805** (renderização) vem antes do 307 e traz cópias e `Color` do DEVMODE (1 = PB, 2 = cor). O
agente relê uma janela de 2.000 registros anteriores ao último processado para correlacionar os dois
eventos mesmo quando a execução é cortada entre eles.

## Garantias de integridade

- **Idempotência**: chave única `(servidor, RecordId do 307)`. A fila local e os reenvios nunca
  duplicam trabalhos.
- **Histórico imutável**: custo e setor são gravados no trabalho no momento da impressão.
- **Ponto de controle atômico** (`state.json` gravado via arquivo temporário + rename) e mutex global
  impedindo execuções simultâneas do agente.

## Segurança

- Agente autenticado por chave por servidor (`blt_...`, 256 bits), armazenada no banco como SHA-256
  e no servidor Windows cifrada com DPAPI (escopo da máquina) e ACL restrita.
- Painel: login pelo AD (bind LDAPS com o usuário), autorização por grupo, sessão JWT em cookie
  `HttpOnly`, `Secure`, `SameSite=Strict`, limite de tentativas de login e admin local de
  contingência com hash scrypt.
- Cabeçalhos: CSP sem `unsafe-inline`, `frame-ancestors 'none'`, `nosniff`, `no-referrer`, HSTS no
  nginx. O front-end não usa `innerHTML` com dados (nomes de documentos são controlados pelo usuário).
- CSV com neutralização de fórmulas (CSV injection).
- Auditoria de logins, falhas de login e alterações de tarifa, cota e servidores.
- Contêiner da aplicação roda como usuário sem privilégios.

## Modelo de dados

| Tabela | Conteúdo |
|---|---|
| `print_servers` | Servidores com agente, hash da chave, versão, último contato |
| `printers` | Impressoras descobertas automaticamente, colorida, tarifas PB/cor |
| `departments` | Setores do AD, centro de custo, cota mensal |
| `users` | `sAMAccountName`, nome, e-mail, setor, centro de custo, cota mensal |
| `print_jobs` | Um registro por trabalho: páginas, cópias, total, cor, custo, data (UTC) |
| `audit_log` | Trilha de auditoria |
| `archive_settings` | Cópias das impressões: ligado, prazo em dias (padrão 30), limites e última limpeza |
| `archived_copies` | Uma cópia por trabalho: caminho aleatório, formato, tamanhos e SHA-256 (o arquivo fica no disco, criptografado) |

O rodízio apaga apenas `archived_copies` e os arquivos. `print_jobs` nunca é apagado, porque cotas,
cobrança e os relatórios de 12 meses dependem desse histórico.

Índices em `printed_at` e em `(usuário|impressora|setor, printed_at)`. Para 1.100 usuários o volume
estimado é de 5 a 20 mil trabalhos por dia, confortável para PostgreSQL sem particionamento. As
datas ficam em UTC e são agrupadas por dia em `America/Sao_Paulo`.

## Roadmap

1. **Fase 1 (este PR)**: coleta, custos, cotas monitoradas, AD, painel e relatórios.
2. **Fase 2**: serviço Windows nativo (C#) com notificações do spooler para cor/duplex via DEVMODE e
   bloqueio por cota (pausar, consultar a API, liberar ou cancelar), com notificação ao usuário.
3. **Fase 3**: migrações com Alembic, relatórios agendados por e-mail aos gestores de setor,
   retenção configurável de dados (LGPD) e liberação segura de impressão (*follow-me*).
