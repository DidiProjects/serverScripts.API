# serverScripts.API: arquitetura

Proposta de arquitetura da `scripts-api`. O **porquê** de cada decisão de produto está no plano da
plataforma (`serverScripts.INFRA/docs/plano/ARQUITETURA.md`, decisões 12.1 a 12.18); aqui está **como** a
API realiza essas decisões.

---

## 1. Responsabilidades

A `scripts-api` é a única porta do portal e dos serviços externos para dentro da zona sigilosa.

| Faz | Não faz |
|---|---|
| decide quem pode o quê em cada projeto | gerir pessoas e grupos (é do authentik) |
| lista, recebe e organiza arquivos pelo `storage-gateway` | ler o conteúdo de qualquer arquivo |
| calcula períodos livres, agenda, enfileira, abre, estende e encerra sessões | executar código (é das sessões, no Slurm) |
| prepara pacotes antes da sessão (submete o job de preparação) | instalar pacotes por conta própria |
| aplica a tranca, a inatividade, a retenção e os limites | definir as classes no Slurm à mão (usa a API do Slurm) |
| reservas de serviços externos e lotes de IA | rodar o modelo de IA |
| auditoria, notificações e eventos ao vivo | guardar nomes de arquivo em log ou auditoria |

---

## 2. Processos

A mesma imagem roda em dois papéis, escolhidos pelo comando do container:

| Processo | Comando | Papel |
|---|---|---|
| `scripts-api` | `uvicorn app.main:app` | HTTP: portal, serviços externos, endpoints internos (ganchos do Slurm, registros da camada de saída) |
| `scripts-worker` | `python -m app.worker` | tarefas periódicas e de longa duração (seção 6) |

Mais de uma réplica da API é possível. O `scripts-worker` roda uma única instância ativa: cada
tarefa pega um *advisory lock* do Postgres antes de agir, então uma réplica extra fica ociosa em
vez de duplicar trabalho.

**Comunicação entre os dois:** pelo Postgres. O worker grava o estado e publica
`NOTIFY scripts_events, '<json>'`; cada réplica da API escuta (`LISTEN`) e entrega aos streams SSE
abertos (seção 7). Sem Redis nem fila externa.

Uma exceção grava o evento no próprio banco: `admin.queue_changed`, que mantém as telas do admin
ao vivo, sai de *triggers* em `sessions`, `service_sessions`, `reservations` e `llm_batches`
(migração 0022). Essas linhas mudam em muitos lugares (rotas e rodadas do worker), e um ponto
esquecido deixaria uma tela parada até o F5; o trigger grava em `events_outbox` e chama
`pg_notify` como o `Notifier`, na mesma transação.

---

## 3. Camadas e diretórios

Mesmo padrão da trem.API: cada camada só conhece a de baixo, e as dependências chegam por
`Depends`.

```
app/
├── main.py                      # cria o FastAPI, middlewares, routers, ciclo de vida
├── worker.py                    # laço das tarefas periódicas (seção 6)
├── api/
│   ├── v1/
│   │   ├── routers/
│   │   │   ├── me.py            # /v1/me
│   │   │   ├── projects.py      # /v1/projects
│   │   │   ├── files.py         # /v1/projects/{p}/files e o servidor tus
│   │   │   ├── packages.py      # /v1/projects/{p}/packages, /v1/package-defaults
│   │   │   ├── repos.py         # /v1/projects/{p}/repos
│   │   │   ├── sessions.py      # /v1/sessions, /v1/sessions/availability
│   │   │   ├── events.py        # /v1/events (SSE)
│   │   │   ├── reservations.py  # /v1/reservations (serviços e admin)
│   │   │   ├── llm.py           # /v1/llm/batches (serviços)
│   │   │   ├── services.py      # /v1/services: sessões de serviço e o repasse (serviços)
│   │   │   └── admin/           # /v1/admin/*: só metadados
│   │   │       ├── server.py    # ocupação, saúde, drenar
│   │   │       ├── queue.py     # fila completa, classe, +tempo, encerrar
│   │   │       ├── limits.py    # classes, limites, janela da IA
│   │   │       ├── projects.py  # cotas, retenção, classe alta, encerrar
│   │   │       ├── software.py  # listas padrão, imagens, repositórios
│   │   │       ├── clients.py   # serviços externos
│   │   │       └── audit.py     # auditoria e saída
│   │   ├── internal/
│   │   │   ├── slurm_hooks.py   # POST /internal/slurm/events (Prolog/Epilog)
│   │   │   └── egress.py        # POST /internal/egress/events (camada de saída)
│   │   └── dependencies.py      # principal, permissões, sessão do banco
│   └── middleware/
│       ├── request_id.py
│       ├── access_log.py        # sem corpo e sem caminhos de arquivo
│       └── body_limit.py
├── core/
│   ├── config.py                # Settings (pydantic-settings)
│   ├── auth.py                  # validação dos tokens do authentik (JWKS)
│   ├── principal.py             # Person | ServiceClient | Internal
│   ├── errors.py                # exceções de domínio → problem+json
│   └── clock.py                 # relógio injetável (testes de tempo)
├── domain/
│   ├── entities/                # dataclasses puras: Project, Session, Reservation...
│   ├── session_state.py         # máquina de estados (seção 5)
│   ├── availability.py          # cálculo de períodos livres (seção 8.1), puro
│   ├── sizing.py                # limites e validação de pedido, puro
│   └── schemas/                 # Pydantic de entrada e saída
├── services/
│   ├── projects.py
│   ├── files.py
│   ├── uploads.py               # protocolo tus
│   ├── packages.py
│   ├── sessions.py              # pedir, agendar, estender, encerrar
│   ├── locks.py                 # tranca do projeto
│   ├── idle.py                  # inatividade
│   ├── estimates.py             # previsão e aviso de adiantamento
│   ├── retention.py
│   ├── reservations.py
│   ├── llm_batches.py
│   ├── audit.py
│   ├── notifications.py         # e-mail + eventos
│   └── admin/                   # serviços de admin, que nunca tocam arquivos
├── repositories/                # SQLAlchemy async, um por agregado
├── integrations/                # clientes dos serviços externos (docs/INTEGRACOES.md)
│   ├── slurm/                   # slurmrestd + geração do JWT + sstat
│   ├── jupyterhub/
│   ├── storage_gateway/
│   ├── authentik/
│   ├── openbao/
│   ├── git_gateway/
│   ├── egress/
│   └── smtp/
└── infrastructure/
    ├── database/                # engine, sessão, modelos ORM
    └── events/                  # LISTEN/NOTIFY
alembic/
tests/
├── fakes/                       # dublês de cada integração
├── unit/                        # domínio puro
├── api/                         # rotas com banco real e dublês
└── security/                    # acesso cruzado, admin sem conteúdo, logs sem nomes
```

**Regras de dependência**
- `domain/` não importa nada de fora dele (nem FastAPI, nem SQLAlchemy).
- `services/` recebe repositórios e clientes por interface (`Protocol`), nunca instancia.
- `integrations/` expõe um `Protocol` por serviço e duas implementações: a real e o dublê.
  `INTEGRATIONS_MODE=fake` troca todas de uma vez.
- `services/admin/` não recebe o cliente do `storage-gateway`: a separação "admin não vê
  arquivos" é estrutural, não uma checagem.

---

## 4. Identidade e autorização

### 4.1 Quem chama

| Chamador | Credencial | Como a API reconhece |
|---|---|---|
| Pessoa (portal) | token de acesso do authentik, `Authorization: Bearer`: o mesmo do trem.FRONT (provider `trem`), um login e um token para a trem.API e esta API | JWKS do provider `trem` (`AUTHENTIK_ISSUER`), `aud` = `SCRIPTS_AUDIENCE` (`trem` em produção); cada API decide pelos grupos do token |
| Admin | o mesmo token, com o grupo `serverscripts:admin` e `amr` contendo `mfa` | idem |
| Serviço externo | token de *client credentials* do authentik, da aplicação própria do serviço | o `azp` acha o cliente cadastrado (sem ele, `401` sem buscar chave); o `iss` tem de ser exatamente a aplicação cadastrada para ele (`authentik_application`, sob o mesmo `/application/o/` do `AUTHENTIK_ISSUER`), assinado pelo JWKS dela, e `aud` = `azp`, como o authentik emite |
| Ganchos do Slurm, camada de saída | `X-Internal-Signature` (HMAC-SHA256 do corpo com segredo próprio) | rotas `/internal/*`, só na rede interna |

Tudo vira um `Principal` (`Person`, `ServiceClient` ou `Internal`), e as rotas pedem o que
precisam com `Depends(require_member(project))`, `Depends(require_admin)` ou
`Depends(require_service("reservations"))`.

### 4.2 Pessoas e projetos

- A conta é achada pelo `preferred_username`; uid e gid vêm do LDAP (o mesmo que o `sssd` usa) e
  ficam em `people` (docs/DADOS.md).
- **Usar o Servidor** = estar no grupo `serverscripts:user` (ou ser admin); sem ele, toda rota de
  pessoa responde 403.
- **Membro de um projeto** = estar em `project_members` (decisão de 2026-12-03). A cada requisição,
  os projetos da pessoa são lidos do banco, então entrar ou sair vale na hora, sem novo login. Os
  grupos `exec-proj-<slug>` no authentik são só espelho para o `sssd` do nó
  (docs/INTEGRACOES.md, seção 4).
- Quem tem acesso cria projetos, até `project.max_per_person`, e chama outras pessoas por convite,
  de uso único e revogável:
  - por e-mail: token aleatório de 256 bits, guardado só como sha256, válido por 7 dias, aceito só
    pela conta com o e-mail convidado. O link vai no e-mail e aparece uma vez para quem convidou; o
    token vai no corpo das requisições (`POST /v1/invitations/*`), nunca na URL de uma chamada à API;
  - por usuário (alguém pode não ter e-mail): sem link; válido por 2 dias, aparece na caixa de
    convites da pessoa (`GET /v1/invitations`), que aceita ou recusa.
- Todos os membros têm o mesmo poder (decisão 12.14): convidar, revogar, encerrar, sair. O último
  membro não sai: encerra. Ninguém sai, nem é removido, com sessão sua aberta, na fila ou marcada
  no projeto.

### 4.3 Admin

Usuário comum com gerência sobre sessões e projetos (decisão 12.18). Na prática:
- não está nos grupos dos projetos, então não abre sessão nem usa `/v1/projects/{p}/files` em
  projetos alheios;
- as rotas `/v1/admin/*` têm esquemas de saída sem nenhum campo de arquivo;
- encerrar projeto e sessão de outra pessoa passam por `services/admin/`, que não tem acesso ao
  `storage-gateway` (encerrar projeto pede ao gateway uma operação de **apagar tudo**, sem listar).

### 4.4 Slurm

Para cada chamada ao `slurmrestd`, a API gera um JWT do Slurm (HS256 com a chave do
`slurmctld`, `sun` = username, validade de 60 s). Tarefas do worker e rotas de admin usam o
usuário de serviço `scripts-operator`, operador no Slurm.

---

## 5. Sessão: máquina de estados

```
            pedir (marcado)                         pedir (assim que possível)
                 │                                             │
                 ▼                                             ▼
            scheduled ──(30 min antes)──► preparing ◄──────────┘
                 │                            │
                 │                            ├──(falha em pacote: segue com aviso)
                 │                            ▼
                 │                         queued ──(Slurm aloca)──► starting ──(hub pronto)──► ready
                 │                            │                          │                       │
                 └──────────── cancelar ──────┴──────── cancelar ────────┘                       │
                                              ▼                                                  ▼
                                          cancelled                     ending ◄── fim do tempo, encerrar, inatividade, admin
                                                                           │
                                                                           ▼
                                                                         ended (motivo)
```

| Estado | Significa | Sai por |
|---|---|---|
| `scheduled` | horário marcado com reserva do Slurm criada | chegar 30 min antes do início, cancelar |
| `preparing` | job de preparação de pacotes rodando | preparação termina (com ou sem falhas) |
| `queued` | sessão submetida, esperando recursos (ou o horário da reserva) | Slurm aloca, cancelar; job pendente por um motivo que nunca passa (`BadConstraints`, `PartitionConfig`, `PartitionNodeLimit`, `PartitionTimeLimit`, `InvalidQOS`) termina como `failed`, com aviso e auditoria `session.never_starts` |
| `starting` | job rodando, IDE subindo | JupyterHub informa `ready`, falha |
| `ready` | IDE disponível | fim do tempo, encerrar, inatividade, admin |
| `ending` | encerramento pedido, esperando o job sair | job some do Slurm |
| `ended` | terminou; `end_reason` ∈ `time_limit`, `user`, `idle`, `admin`, `failed`, `project_closed` | — |
| `cancelled` | desistiu antes de começar | — |

Transições só em `domain/session_state.py` (função pura `next_state(state, event)`); serviços e
worker chamam essa função e persistem o resultado. Toda transição gera auditoria e evento SSE.

**De onde vêm os eventos:** ganchos `PrologSlurmctld`/`EpilogSlurmctld` (imediato), reconciliação
do worker com `GET /slurm/v0.0.45/jobs/?update_time=` (a cada 10 s) e o progresso do JupyterHub. O
ganchos aceleram; a reconciliação garante.

---

## 6. Tarefas do worker

| Tarefa | Frequência | O que faz |
|---|---|---|
| `reconcile_jobs` | 10 s | compara jobs do Slurm com `sessions`, `prep_jobs` e `llm_batches`; aplica transições perdidas |
| `start_preparations` | 1 min | sessões `scheduled` que começam em ≤ 30 min: submete a preparação |
| `watch_estimates` | (no `reconcile_jobs`, 10 s) | atualiza `expected_start` das sessões `queued` e publica `session.estimate_changed`; adiantou ≥ `estimate.notify_earlier_minutes` desde o último e-mail (`estimate_baseline`) → e-mail |
| `idle_check` | 1 min | inatividade: sem navegador (`last_activity` do hub) **e** CPU parada (seção 8.3); aviso aos 20 min, encerra aos 30 |
| `end_warnings` | 1 min | avisos de 30 e 5 min antes do fim, um de cada (`end_warned`): evento `session.ending` para a dona; aos 30, também e-mail. No IDE, o próprio job avisa |
| `close_projects` | 1 min | termina encerramentos de projeto que ficaram em `closing` (chave, depois arquivos) |
| `sync_repos` | 5 min | reaplica no `git-gateway` os vínculos de `project_repos` que ele não tem (ou tem em outro modo) |
| `follow_batches` | 30 s | lotes de IA pelo job: `running`, `preempted` (job voltou para a fila), tempo de IA somado entre execuções (passou de `max_ai_minutes`: cancela, `timed_out`), fim (`done` com todas as respostas) |
| `follow_services` | 15 s | sessões de serviço pelo job: a previsão de início do Slurm enquanto espera na fila, `starting` quando roda, `running` quando a rota de saúde da imagem responde (sem resposta em 30 min: cancela, `failed`), `idle` sem chamada repassada pelos `idle_minutes` da imagem (cancela), fim do período (`period`); cada mudança vira o webhook `service.state_changed` |
| `webhooks` | 30 s | `reservation.started` das reservas que começaram e entrega dos webhooks pendentes, assinados, com espera crescente |
| `reconcile_projects` | 5 min | recoloca o grupo-espelho `exec-proj-<slug>` no authentik e a conta `proj-<slug>` no Slurm com exatamente os membros do banco |
| `ingest_egress` | contínuo | consome os registros da camada de saída; alerta de volume (seção 9) |
| `retention` | 1 h | aviso `retention.warn_days` antes de `expires_at`, um por data (`retention_warned_at`); na data, encerra como um membro faria (chave, depois arquivos), com motivo `retention`, salvo se houver sessão aberta, na fila ou agendada. Uma sessão que começa ou termina empurra `expires_at` para `agora + retention.days` e limpa o aviso |
| `usage_report` | 1 min | uso real das sessões encerradas (`slurmdbd`: tempo de CPU / tempo decorrido, pico de memória dos passos) gravado em `sessions` para o "pediu 16 GB, usou 2"; tenta por 24 h, até a contabilidade ter o job |
| `class_expiry` | 1 h | projetos `alta` com data vencida voltam a `normal` |

Cada tarefa é idempotente: rodar duas vezes seguidas dá o mesmo resultado.

---

## 7. Eventos ao vivo (SSE)

- `GET /v1/events` abre um stream por pessoa (`text/event-stream`), com `id` incremental e
  reenvio a partir do `Last-Event-ID` dos últimos 5 minutos (tabela `events_outbox`).
- O front usa `fetch` com `Authorization` (não `EventSource`), para o token não ir na URL.
- Cada evento é filtrado pela permissão de quem ouve: um membro só recebe eventos dos seus
  projetos; o admin recebe eventos de metadados de todos.
- Heartbeat a cada 25 s (comentário `:`), para o Pangolin e o Caddy não fecharem a conexão.

Lista de eventos e formato: docs/API.md, seção 6.

---

## 8. Algoritmos

### 8.1 Períodos livres

Entrada: projeto, núcleos, duração, janela de busca (até 14 dias). A memória não entra na conta:
ela vem com os núcleos (decisão 12.22). Saída: lista de inícios
possíveis, em blocos de 30 min.

1. A linha do tempo da janela é dividida em blocos de 30 min.
2. Para cada bloco, a capacidade disponível para agendamento é:
   `capacidade do nó − reservas existentes (serviços, outras sessões marcadas, janela da IA,
   llm.window, contada todo dia porque o Slurm só lista a próxima ocorrência) − folga sempre livre (4 CPUs, 16 GB)`.
3. Um início é possível se **todos** os blocos da duração têm núcleos suficientes **e** o
   projeto não está trancado em nenhum deles.
4. O resultado é agrupado em faixas para o front ("hoje das 14h às 18h, amanhã a partir das 8h").

A função é pura (`domain/availability.py`) e recebe o retrato do Slurm e do banco já carregado,
o que permite testar com tabelas de casos.

**Na confirmação:** dentro de uma transação, com `pg_advisory_xact_lock` global de agendamento:
recalcula o período pedido, insere a sessão (a *exclusion constraint* barra tranca violada), cria a
reserva no Slurm (`POST /slurm/v0.0.45/reservation`, `users=<pessoa>`, recursos e janela) e faz
commit. Se o Slurm recusar, a transação é desfeita e a resposta é `409 slot_taken`.

### 8.2 "Assim que possível"

1. Valida limites e a tranca (a sessão ocupa o intervalo `[agora, agora + duração]` provisório).
2. Submete a preparação; ao terminar, cria o servidor no JupyterHub, que submete o job.
3. `expected_start` = `start_time` do job pendente; o intervalo da tranca é atualizado para
   `[expected_start, expected_start + duração]` a cada mudança.

### 8.3 Inatividade

Uma sessão `ready` está **ociosa** num minuto quando:
- `last_activity` do JupyterHub tem mais de 1 min (nenhum navegador ativo), **e**
- o uso de CPU do job no último minuto está abaixo de 5% de um núcleo. A amostra vem do agente de
  atividade no `slurmd` (root, a cada 30 s grava o tempo de CPU do cgroup de cada job em
  `ACTIVITY_DIR/<job>.json`, montado só leitura na API; INTEGRACOES.md, seção 1). Não `sstat`:
  exigiria um cliente Slurm da versão do cluster na imagem da API e o `slurmd` aceitando o JWT, e
  a sessão não escreve nesse diretório, então ninguém finge atividade.

Sem duas amostras (agente parado ou atrasado) o minuto é desconhecido e a contagem fica como está:
falta de amostra nunca encerra uma sessão.

Minutos ociosos seguidos ≥ 20: aviso (e-mail + evento + aviso no IDE). ≥ 30: encerra com
`end_reason = idle`. Qualquer minuto não ocioso zera a contagem. Os limiares vêm de
`admin_settings`.

O aviso no IDE (decisão 12.23 do plano) passa pelo job: com o JWT do operador, a API grava no
comentário do job `exec-idle:<epoch do encerramento>` (`POST /slurm/v0.0.45/job/{id}` com
`{"comment": ...}`) e o apaga (`""`) quando a contagem zera. O job da sessão lê o comentário e
mostra o aviso no IDE. Os avisos de 30 e 5 minutos antes do fim não precisam da API dentro do
IDE: o job lê o próprio fim no Slurm (a tarefa `end_warnings` cuida só do e-mail e do evento).

### 8.4 Tranca

Garantida pelo banco (docs/DADOS.md): `EXCLUDE USING gist (project_id WITH =, period WITH &&)` nas
sessões ativas. A API só traduz a violação em `409 project_locked` com quem está usando e até
quando.

Durante uma sessão de outra pessoa, os demais membros podem **enviar** arquivos, mas renomear,
mover e apagar devolvem `409 project_in_use` (decisão 12.17).

---

## 9. Segurança

- **Conteúdo de arquivo:** não existe rota nem método de serviço que o leia.
- **Nomes de arquivo:** não vão para logs nem para auditoria. O middleware de log registra método,
  rota com parâmetros substituídos (`/v1/projects/{p}/files/{path}`), status e duração. Auditoria
  guarda `path_hash = sha256(slug + caminho)` e tamanho. Tudo passa por `services/audit.py`, que recusa
  (com erro, nunca em silêncio) detalhe com chave de nome ou caminho, valor que pareça caminho ou nome
  de arquivo, valor aninhado ou longo, e arquivo referido por outra coisa que não o hash.
- **Admin só com metadados:** `tests/security/test_admin_schemas.py` percorre o OpenAPI e falha se
  alguma resposta de `/v1/admin/*` tiver campo de caminho, arquivo ou conteúdo, inclusive as rotas
  que ainda vão existir.
- **Admin sem conteúdo:** testes em `tests/security/` percorrem todos os esquemas de
  `/v1/admin/*` e falham se encontrarem campos como `name`, `path`, `filename` ligados a arquivos.
- **Acesso cruzado:** testes tentam cada rota de projeto como não membro e esperam `404` (não
  `403`, para não confirmar que o projeto existe).
- **Uploads:** limite por cota do projeto antes de aceitar; nomes validados (sem `..`, sem
  caracteres de controle, até 255 bytes por segmento).
- **Segredos:** só por variável de ambiente ou *Docker secret*; nenhum em imagem ou repositório.
- **Alerta de saída:** soma dos bytes enviados por sessão por dia (fora o Git) acima de
  `EGRESS_ALERT_BYTES` gera alerta ao admin, sem bloquear.
- **Rotas internas:** HMAC obrigatório e aceitas só de IPs da rede interna do Compose.
- **Rate limit:** por pessoa e por serviço, mais restrito em `POST /v1/sessions` e uploads.

---

## 10. Erros

Formato `application/problem+json` (RFC 9457), com `code` estável para o front traduzir:

```json
{
  "type": "https://scripts/errors/project_locked",
  "title": "Projeto em uso",
  "status": 409,
  "code": "project_locked",
  "detail": "Outra pessoa está com uma sessão neste projeto.",
  "locked_by": "Bruno",
  "until": "2026-11-25T16:00:00-03:00"
}
```

Lista de códigos em docs/API.md, seção 7.

---

## 11. Configuração

| Variável | Exemplo | Uso |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://scripts:…@scripts-db/scripts` | banco |
| `AUTHENTIK_ISSUER` | `https://auth.didilv93.com/application/o/serverscripts/` | tokens das pessoas |
| `SCRIPTS_AUDIENCE` | `serverscripts` | `aud` esperado; `trem` em produção (um token para as duas APIs, decisão de 2026-11-30; trocar por um provider próprio é só configuração) |
| `AUTHENTIK_API_URL`, `AUTHENTIK_API_TOKEN_FILE` | | grupos dos projetos (só leitura) |
| `ADMIN_GROUP` | `serverscripts:admin` | quem é admin |
| `AUTHENTIK_UID_START_NUMBER`, `AUTHENTIK_GID_START_NUMBER` | `10000`, `20000` | iguais ao *uidStartNumber* e *gidStartNumber* do provedor LDAP do authentik |
| `SLURMRESTD_URL` | `http://slurmrestd:6820` | Slurm |
| `SLURM_JWT_KEY_FILE` | `/run/secrets/jwt_key` | assinar o JWT do Slurm |
| `SLURM_OPERATOR_USER` | `scripts-api` | tarefas e admin |
| `JUPYTERHUB_API_URL`, `JUPYTERHUB_API_TOKEN_FILE` | `http://jupyterhub:8081/hub/api` | sessões |
| `JUPYTERHUB_PUBLIC_URL` | `https://exec.didilv93.com:8443/` | link "Voltar ao IDE" |
| `PREP_LOGS_DIR` | `/srv/exec/prep-logs` | status e log das preparações (montado só leitura) |
| `STORAGE_GATEWAY_SOCKET` | `/run/storage-gateway/gw.sock` | arquivos |
| `OPENBAO_ADDR`, `OPENBAO_ROLE_ID`, `OPENBAO_SECRET_ID_FILE` | | chaves dos projetos |
| `GIT_GATEWAY_URL`, `GIT_GATEWAY_TOKEN_FILE` | `http://git-gateway:8083` | repositórios vinculados |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD_FILE`, `MAIL_FROM` | | e-mail |
| `INTERNAL_HMAC_KEY_FILE` | | ganchos do Slurm e camada de saída |
| `CORS_ORIGINS` | `https://web.didilv93.com` | origem do shell (trem.FRONT) |
| `EGRESS_ALERT_BYTES` | `52428800` | alerta de saída (50 MB) |
| `SERVICE_SLURM_USER`, `SERVICE_NODE_HOST` | `scripts-svc`, `exec-node` | sessões de serviço: usuário dos jobs e nó do repasse |
| `INTEGRATIONS_MODE` | `real` ou `fake` | dublês em desenvolvimento |
| `LOG_LEVEL` | `INFO` | |

Segredos chegam só como caminho (`*_FILE`, *Docker secrets*), lidos no uso; nunca o valor no
ambiente (`app/core/config.py`).

Limites de produto (tamanhos, inatividade, antecedência, cotas) não são variáveis: ficam em
`admin_settings` no banco e são editados pela tela de admin.

---

## 12. Observabilidade

- Logs JSON em stdout, com `request_id`, `principal` (username ou client), rota, status e duração.
  Sem corpo, sem query string e sem caminhos: a rota é o modelo (`/v1/projects/{slug}/files/{path:path}`),
  nunca o caminho pedido (`app/api/middleware/access_log.py`). Erro inesperado registra só o tipo da
  exceção, nunca o texto.
- `X-Request-ID`: o do cliente, se for um token simples (8 a 64 de `[A-Za-z0-9._-]`), senão um novo;
  volta na resposta, em toda linha de log e em todo corpo de erro.
- `GET /healthz` (processo vivo) e `GET /readyz` (banco, `slurmrestd`, JupyterHub e gateway
  respondendo).
- Métricas Prometheus opcionais em `/metrics` (rede interna): sessões por estado, tempo na fila,
  falhas de preparação, duração das tarefas do worker.

---

## 13. Testes e CI

- **Unitários (`tests/unit`)**: máquina de estados, períodos livres, limites, inatividade, com
  relógio injetado.
- **API (`tests/api`)**: rotas com Postgres real e dublês das integrações. Cobrem os fluxos
  completos: pedir, preparar, enfileirar, abrir, estender, encerrar, inatividade, tranca, retenção.
- **Segurança (`tests/security`)**: acesso cruzado, admin sem campos de arquivo, logs sem nomes,
  HMAC das rotas internas.
- **Contrato**: o dublê do Slurm é validado contra o `openapi.json` do `slurmrestd` guardado em
  `tests/contracts/`, atualizado quando o Slurm da plataforma muda de versão.
- **CI (GitHub Actions)**: em todo PR para `develop` e `main`: `ruff check`, `ruff format --check`,
  `pytest` com serviço Postgres e `TEST_DATABASE_URL`. Em `main`: build da imagem, tag pelo SHA e
  `latest`, push para `ghcr.io/didiprojects/serverscripts.api` e varredura Trivy.
- **Deploy:** este repositório não faz deploy. O Compose do serverScripts.INFRA fixa a tag da imagem no
  `.env` e o deploy da plataforma puxa.
- **Integração real:** o CI do serverScripts.INFRA sobe a plataforma completa com esta imagem e roda os
  testes de ponta a ponta (acesso cruzado, saída, agendamento, inatividade).
