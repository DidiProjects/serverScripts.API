# serverScripts.API: contrato HTTP

Proposta do contrato entre a `scripts-api`, o portal (serverScripts.FRONT) e os serviços externos.
Na implementação, o OpenAPI gerado pelo FastAPI (`/v1/openapi.json`) passa a ser a fonte da
verdade, e este documento descreve as regras que o OpenAPI não mostra.

Convenções:
- Prefixo `/v1`. Datas em ISO 8601 com fuso. Tamanhos em bytes; memória em MB.
- Autenticação: `Authorization: Bearer <token do authentik>` (pessoas e serviços).
- Listas paginadas: `?cursor=&limit=` (padrão 50, máximo 200); resposta
  `{ "items": [...], "next_cursor": "..." | null }`.
- Projeto inexistente **ou** de que a pessoa não é membro: `404` (não confirmar existência).
- Erros em `application/problem+json`, com `code` estável (seção 7).

---

## 1. Pessoa

### `GET /v1/me`

```json
{
  "username": "marina",
  "display_name": "Marina",
  "is_admin": false,
  "projects": [
    { "slug": "painel-vendas", "name": "Painel de vendas regional", "kind": "team", "members": 4 }
  ],
  "limits": {
    "cpus": [1, 8], "cpus_default": 2, "memory_mb_per_cpu": 2457, "hours": [1, 12],
    "duration": ["PT1H", "PT12H"], "duration_default": "PT4H",
    "concurrent_sessions": 2, "weekly_scheduled_hours": 40, "booked_this_week_hours": 6
  },
  "fair_share": { "level": "below_average" }
}
```

`projects` são os projetos ativos de que a pessoa é membro, lidos do banco (não do token).
`limits.projects` é o máximo de projetos por pessoa (`project.max_per_person`). Em `limits`,
`booked_this_week_hours` e `fair_share` entram com as sessões (fase 3); até lá não vêm.

### `GET /v1/ides`

Os IDEs que uma sessão abre, na ordem do portal: `[{ "id": "jupyter", "name": "JupyterLab",
"available": true }, …, { "id": "terminal", "name": "Terminal", "available": true }]`. `available`
é o que o hub sabe iniciar hoje. O Terminal (`ide: "terminal"`) é uma sessão só com a linha de
comando (INFRA `images/ide-terminal`).

---

## 2. Projetos e arquivos

### `GET /v1/projects/{slug}`

Só membros (`404` para os outros). `lock` é a sessão que segura o projeto agora (aberta, na fila,
preparando ou marcada para este momento), com quem (`username` e o nome em `by`), o estado e até
quando; `null` sem nenhuma.

```json
{
  "slug": "painel-vendas",
  "name": "Painel de vendas regional",
  "kind": "team",
  "members": [{ "username": "bruno", "display_name": "Bruno" }],
  "disk": { "used": 1932735283, "quota": 21474836480 },
  "last_used_at": "2026-11-24T10:12:00-03:00",
  "expires_at": "2026-12-24T10:12:00-03:00",
  "class": "normal",
  "lock": { "session_id": "…", "username": "bruno", "by": "Bruno", "state": "ready", "until": "2026-11-24T16:00:00-03:00" }
}
```

### `DELETE /v1/projects/{slug}`

Encerra o projeto (qualquer membro). Corpo obrigatório `{ "confirm": "<slug>" }` (outro valor:
`422`). Recusa com `409 project_in_use` se houver sessão aberta, na fila ou agendada. Destrói a
chave no OpenBao e depois os arquivos (sem a chave, o que sobrar já é ilegível). `202` com
`{ "slug", "state" }`: `closed` quando tudo terminou, `closing` quando um passo falhou e a tarefa
`close_projects` do worker termina depois. Depois dos arquivos, apaga o grupo-espelho no
authentik e revoga os convites pendentes. No fim, evento `project.closed` e e-mail
`project_closed` para os membros. Um projeto em `closing` some das rotas de membro; o nome fica
livre para um projeto novo quando chega a `closed`.

### `POST /v1/projects`

`{ "name": "Painel de vendas" }` (2 a 80 caracteres). Quem tem acesso ao Servidor cria; vira o
primeiro membro. O identificador sai do nome (`painel-de-vendas`, ou `-2`, `-3`... se estiver em
uso). Cria o grupo-espelho no authentik antes de gravar; recusa do authentik: `503`, nada fica.
`422 project_limit` (com `limit`) quando a pessoa já está em `project.max_per_person` projetos.
`201` com `{ "slug", "name" }`. Chave e pasta cifrada vêm pela tarefa `project_storage`.

### `GET`, `POST /v1/projects/{slug}/invitations` e `DELETE .../{id}`

Qualquer membro. `POST { "email" }` ou `POST { "username" }` (um dos dois). Por e-mail: `201` com
`{ id, email, username: null, invited_by, created_at, expires_at, link }`, e o mesmo link vai por
e-mail (`project_invite`); vale 7 dias; o link só aparece nessa resposta (o banco guarda o sha256
do token). Por usuário (alguém pode não ter e-mail): sem link nem e-mail, `link: null`; vale 2
dias; a pessoa recebe o evento `invitation.received` e responde na plataforma (`GET
/v1/invitations`). Usuário sem conta ativa no authentik: `422` com `fields.username: unknown`. Recusa (`422`): e-mail inválido, pessoa já membro, convite pendente
para o mesmo e-mail, 20 pendentes no projeto, 20 convites da pessoa em 24 h; `fields.email` diz
qual (`invalid`, `member`, `pending`, `too_many`, `daily_limit`), em `fields.email` ou
`fields.username`. `GET` lista os
pendentes (sem link); `DELETE` revoga (`204`).

### `GET /v1/invitations`, `POST /v1/invitations/{id}/accept` e `.../decline`

A caixa de convites da pessoa: os abertos para o username dela ou para o e-mail dela, de projetos
ativos, com `{ id, project, invited_by, expires_at }`. Vencido, aceito, recusado ou revogado some.
`accept` põe a pessoa no projeto como o link faria e devolve `{ "slug", "name" }`; `decline`
responde `204`. Convite de outra pessoa: `404 invitation_invalid`, como um que não existe.

### `POST /v1/invitations/preview` e `POST /v1/invitations/accept`

`{ "token" }` no corpo (no caminho ou na query, iria para os logs de acesso). Só a conta cujo
e-mail é o convidado usa o convite (`403 invitation_other_email` para outra). Usado, revogado, vencido (7 dias) ou de
projeto encerrado: `404 invitation_invalid`. `preview` devolve `{ project, invited_by, members,
expires_at }`; `accept` põe a pessoa no projeto e no grupo-espelho (`422 project_limit` se ela já
estiver no máximo) e devolve `{ "slug", "name" }`.

### `POST /v1/projects/{slug}/leave`

`204`. O último membro não sai (`422`: encerra o projeto); quem tem sessão aberta, na fila ou
marcada no projeto também não (`409 project_in_use`).

### `GET /v1/projects/{slug}/files?path=dados`

```json
{
  "path": "dados",
  "items": [
    { "name": "vendas_2025.csv", "type": "file", "size": 432013312, "modified_at": "…", "modified_by": "marina" },
    { "name": "brutos", "type": "dir", "modified_at": "…", "modified_by": "marina" }
  ]
}
```

Não há rota que devolva o conteúdo de um arquivo.

### Operações de arquivo

| Método e rota | Corpo | Observações |
|---|---|---|
| `POST /v1/projects/{slug}/files/folders` | `{ "path": "dados/brutos" }` | cria pasta |
| `POST /v1/projects/{slug}/files/rename` | `{ "path": "dados/a.csv", "new_name": "b.csv" }` | `409 project_in_use` se outra pessoa estiver em sessão |
| `POST /v1/projects/{slug}/files/move` | `{ "paths": ["dados/a.csv"], "to": "dados/brutos" }` | idem |
| `POST /v1/projects/{slug}/files/delete` | `{ "paths": ["dados/a.csv"] }` | idem; pastas apagam o conteúdo |

### Envio (tus 1.0)

| Rota | Uso |
|---|---|
| `OPTIONS /v1/projects/{slug}/uploads` | capacidades (`creation`, `termination`, `checksum`) |
| `POST /v1/projects/{slug}/uploads` | cria o envio. `Upload-Length` e `Upload-Metadata: path <base64>`. Cota checada aqui (`413 quota_exceeded`) |
| `HEAD /v1/projects/{slug}/uploads/{id}` | quanto já chegou (retomada) |
| `PATCH /v1/projects/{slug}/uploads/{id}` | envia uma parte (`Upload-Offset`, até 16 MB por parte) |
| `DELETE /v1/projects/{slug}/uploads/{id}` | desiste |

O destino (`path`) vai ao `storage-gateway`, que o guarda junto do envio dentro do projeto: o banco
da API só tem quem, onde, o tamanho e o hash do caminho. A cota conta também os envios em andamento.
Só quem começou o envio o continua (`404` para os outros). Parte fora do offset: `409 offset_mismatch`;
destino ocupado: `409 already_exists` já na criação. Extensões: `creation`, `termination`.

As partes são gravadas pelo `storage-gateway` como o uid da pessoa, num arquivo temporário dentro
do projeto, e movidas ao destino no fim, depois de conferir o `sha256`. Evento `upload.completed`.

---

## 3. Pacotes e repositórios

| Rota | Uso |
|---|---|
| `GET /v1/package-defaults` | lista padrão de cada IDE (definida pelo admin) |
| `GET /v1/projects/{slug}/packages` | lista do projeto por runtime (`r`, `python`, `node`), ou o padrão se não houver |
| `PUT /v1/projects/{slug}/packages/{runtime}` | substitui a lista do projeto (`{ "packages": ["data.table", "fable"] }`; versão fixa só em `python` (`six==1.17.0`) e `node` (`left-pad@1.3.0`)) |
| `GET /v1/projects/{slug}/repos` | repositórios vinculados: `id`, `url`, `mode`, quem vinculou, quando |
| `POST /v1/projects/{slug}/repos` | vincula (`{ "url": "https://github.com/org/repo", "mode": "read" \| "read_write" }`, qualquer membro, só GitHub); o `git-gateway` confere o acesso antes de gravar: `422 repo_unreachable` quando o app da plataforma não alcança o repositório, `409 already_exists` se já vinculado |
| `DELETE /v1/projects/{slug}/repos/{id}` | desvincula (o `git-gateway` apaga o espelho); `204` |

---

## 4. Sessões

**Durações e horários.** A duração vai em ISO 8601 (`duration`: `PT30M`, `PT3H30M`), em passos de
15 minutos; `hours` (número) ainda é aceito por uma versão, nunca junto com `duration`
(`422 invalid_request`). Horários vão em RFC 3339 **com fuso** (`2026-11-25T08:00:00-03:00`); sem
fuso, `422 invalid_request`. As respostas trazem `duration` e `hours` e horários em UTC.

### `GET /v1/sessions/availability`

`?project=painel-vendas&cpus=4&duration=PT4H&from=2026-11-25&days=7`

```json
{
  "asap": { "expected_start": "2026-11-24T14:00:00-03:00", "reason": "reservation" },
  "windows": [
    { "start": "2026-11-24T14:00:00-03:00", "end": "2026-11-24T20:00:00-03:00" },
    { "start": "2026-11-25T08:00:00-03:00", "end": "2026-11-25T23:30:00-03:00" }
  ],
  "slot_minutes": 30
}
```

`windows` traz as faixas em que **um início** é possível (a sessão inteira cabe a partir dele):
inícios de `start` até `end` exclusivo, de `slot_minutes` em `slot_minutes`; nunca antes da
antecedência mínima nem depois da máxima (`schedule.lead_minutes`). Conta reservas do Slurm (outras
sessões marcadas, serviços, a janela da IA), jobs em execução até o fim deles, a folga sempre livre
(`schedule.reserve_slack`) e a tranca do projeto.
`asap` é a previsão para "assim que possível": agora, se os núcleos estão livres pela duração inteira
deixando `schedule.asap_slack`; senão o primeiro bloco em que estão. `reason`: `free`, `reservation`,
`busy` (jobs em execução) ou `locked` (outra sessão do projeto); `expected_start: null` quando não
cabe na janela consultada. Limites: `session.cpus`, `session.hours`, `days` de 1 a 14
(`422 limit_exceeded`); Slurm fora: `503 platform_unavailable`.

### `POST /v1/sessions`

```json
{
  "project": "painel-vendas",
  "ide": "rstudio",
  "cpus": 4,
  "duration": "PT3H30M",
  "mode": "scheduled",
  "start": "2026-11-25T08:00:00-03:00",
  "packages": { "r": ["data.table", "fable", "ggplot2"] },
  "internet": false
}
```

- `internet`: opcional, `false` por padrão. O admin decide se o projeto **pode** ter internet
  (`internet_access`, que o projeto mostra aos membros como `internet`); a pessoa decide, sessão a
  sessão, se esta terá. Pedir internet num projeto sem a liberação: `422 internet_not_allowed`.

- `gpus`: opcional, `0` por padrão. Por enquanto as sessões de pessoas não recebem GPU (só as de
  serviço): qualquer valor acima de `0` é `422 limit_exceeded` com `gpus: [0, 0]`.

- Não há campo de memória: cada núcleo traz `limits.memory_mb_per_cpu` (plano, decisão 12.22), e a
  resposta mostra o total em `memory_mb`. Esse valor e o teto de núcleos vêm do nó de sessões no
  Slurm (`NODE_MEMORY_MB / NODE_CPUS`): `limits.cpus` nunca passa dos núcleos do nó, e um pedido
  acima deles é `422 limit_exceeded` com a faixa real. Com a fila sem responder,
  `limits.memory_mb_per_cpu` vem `null`.
- `mode`: `scheduled` (exige `start`, garantido) ou `asap`. Com `scheduled`, `start` tem fuso, cai num
  bloco de `schedule.slot_minutes` e respeita `schedule.lead_minutes` (senão `422 invalid_request`).
  Sob o lock global de agendamento, a API confere o período de novo, grava a sessão (`scheduled`) e
  reserva os núcleos no Slurm só para a pessoa; período tomado ou Slurm recusando: `409 slot_taken`,
  sem nada gravado; outra sessão do projeto no período: `409 project_locked`. `POST
  /v1/sessions/{id}/end` numa sessão marcada cancela: apaga a reserva primeiro (`503` se o Slurm
  não responde, e a sessão continua marcada).
  Horas marcadas por pessoa na semana (segunda a domingo, UTC) além de
  `schedule.weekly_hours_per_person`: `422 weekly_hours_exceeded` com `limit` e `booked`. Trinta minutos
  antes do início, a tarefa `start_scheduled` do worker submete a preparação (se há pacotes) ou já o
  job do IDE, com `reservation` nos `user_options` do hub: o job espera a reserva na fila e começa na hora.
- `packages`: opcional, por runtime; o que não vier usa a lista do projeto (ou a padrão). Com algum pacote,
  a sessão começa em `preparing`: o job de preparação roda antes, e o IDE só sobe depois dele. Falha em
  pacote não impede a sessão: ela segue com `preparation.failed` (`[{runtime, package, reason}]`).
  Nomes inválidos (ou que um instalador leria como opção) respondem `422` com `packages`.
- Não há campo de internet: vem do projeto (`internet_access`, só o admin muda; plano, decisão
  12.24). A resposta mostra `internet`, e o portal avisa antes de abrir uma sessão com internet.
  Pacotes funcionam sempre, pelos espelhos internos.
- Por enquanto só `asap` (`scheduled` responde `422 invalid_request` até a fase 4). Ler uma sessão
  (`GET /v1/sessions/{id}`) a atualiza pelo hub e pelo Slurm até o worker reconciliar em segundo
  plano (3.4). `503 platform_unavailable` se o hub não aceitar; a sessão termina como `failed` e a
  tranca fica livre.
- `201` com a sessão. Erros: `409 slot_taken`, `409 project_locked`, `422 internet_not_allowed`, `422 limit_exceeded`,
  `422 weekly_hours_exceeded`, `422 too_many_sessions`.

### Sessão (resposta)

```json
{
  "id": "4b0c…",
  "project": { "slug": "painel-vendas", "name": "Painel de vendas regional" },
  "owner": "marina",
  "ide": "rstudio",
  "cpus": 4, "memory_mb": 9828, "hours": 3.5, "duration": "PT3H30M",
  "internet": false,
  "mode": "asap",
  "state": "queued",
  "queue": { "position": 2, "expected_start": "…", "reason": "resources" },
  "preparation": { "state": "done", "installed": 23, "failed": [] },
  "starts_at": null,
  "ends_at": null,
  "ended_at": null,
  "open_url": null,
  "idle": null
}
```

`ends_at` é quando a sessão deve terminar; `ended_at`, quando terminou de fato (antes do fim, por
inatividade, por quem pediu), para o histórico mostrar o tempo realmente usado.

Com `state = ready`: `open_url` (link do JupyterHub para "Voltar ao IDE"), `ends_at` e
`idle: { "minutes": 12, "warn_at": 20, "end_at": 30 }` quando houver contagem.

### Demais rotas

| Rota | Uso |
|---|---|
| `GET /v1/sessions?state=active` | minhas sessões (ativas, na fila, agendadas) |
| `GET /v1/sessions?state=past` | o histórico dos meus projetos; `project`, `from` e `to` (RFC 3339 com fuso, pela criação da sessão) filtram |
| `GET /v1/sessions?state=past` | histórico, com `usage: { "max_memory_mb": 2150, "avg_cpus": 1.6 }` (do `slurmdbd`, minutos depois do fim) e `oversized: true` quando pediu mais de 1 núcleo e usou menos de um quarto tanto dos núcleos (média) quanto da memória (pico) |
| `GET /v1/sessions/{id}` | detalhe |
| `GET /v1/sessions/{id}/progress` | SSE do progresso de subida (repasse do JupyterHub) |
| `POST /v1/sessions/{id}/extend` | `{ "hours": 1 }`, em passos de `session.extend_step_hours`, só com a sessão aberta (`starting`, `ready`). `409 cannot_extend` com `reason`: `taken` (outra sessão do projeto ou reserva precisa do tempo ou dos núcleos), `not_open`, `scheduled` (sessão marcada termina no horário marcado). `422 limit_exceeded` acima de `session.hours.max` no total |
| `POST /v1/sessions/{id}/end` | encerra a própria sessão (`403` se for de outra pessoa) |
| `POST /v1/sessions/{id}/cancel` | desiste de uma sessão agendada ou na fila |
| `POST /v1/sessions/{id}/resize` | `{ "cpus": 2 }`, só em `preparing` ou `queued`: troca o número de núcleos (ex.: "pedir 2 núcleos para começar antes"); o job continua no seu lugar da fila e a memória acompanha |
| `GET /v1/sessions/{id}/preparation-log` | log da preparação de pacotes (só nomes de pacotes e mensagens do instalador, sem dados) |

---

## 5. Serviços externos

| Rota | Uso |
|---|---|
| `GET /v1/reservations` | reservas ativas do próprio serviço (token de *client credentials* da aplicação cadastrada para ele, senão `401`; suspenso, `403`) |
| `POST /v1/reservations` | `{ "start", "end", "cpus" }` (a memória vem com os núcleos), início e fim em blocos de 30 min com a antecedência de `schedule.lead_minutes`, até 24 h. Valida núcleos (`max_reservation_cpus` do serviço, senão o máximo de sessão: `422 limit_exceeded`), horas da semana (`weekly_hours`: `422 quota_exceeded`) e núcleos livres com a folga de agendamento, contra reservas, jobs e a janela da IA (`409 reservation_conflict`). Reserva no Slurm para a conta do serviço (`accounts`), sob a mesma trava do agendamento; some dos períodos livres de todos |
| `DELETE /v1/reservations/{id}` | cancela (apaga a reserva no Slurm); `204` |
| `POST /v1/llm/batches` | `{ "items": [{ "id": "…", "prompt": "…" }], "max_ai_minutes": 30, "callback_url": "…" }`: até 5000 itens com ids únicos; `max_ai_minutes` até o `llm_minutes_per_batch` do serviço (padrão 60: `422 limit_exceeded`). Vira um job na partição `llm`, classe `fundo`, na conta do serviço, como o usuário de IA da plataforma (`LLM_SLURM_USER`); `201` com o lote em `queued` |
| `GET /v1/llm/batches/{id}` | `state` (`queued`, `running`, `preempted`, `done`, `timed_out`, `cancelled`, `failed`), `items_done`, `ai_seconds_used` (somado entre as execuções), `preemptions`; só o próprio serviço (outro: `404`) |
| `GET /v1/llm/batches/{id}/results` | `{ "items": [{ "id", "response" }] }`, as respostas que já existem (mesmo com o lote rodando) |
| `POST /v1/services` | sessão de serviço (plano do INFRA, 5.10): `{ "service": "trem-ia", "minutes": 60 }`. O serviço tem as opções que o admin cadastrou (sem nenhuma: `404`); vale a primeira, na ordem que o admin definiu, cujas GPUs estão livres agora (as do Slurm menos as das sessões de serviço ainda na fila). Uma opção sem GPU sempre serve e espera na fila pelos núcleos; só opções com GPU e nenhuma livre: `503 platform_unavailable`. Minutos até o `max_minutes` da opção (`422 limit_exceeded`). Vira um job na partição `svc`, classe `normal`, na conta do serviço, como `SERVICE_SLURM_USER`, com os núcleos e GPUs da opção e os minutos como limite; `201` em `queued` |
| `GET /v1/services/{id}` | `state` (`queued`, `starting`: o job roda e o serviço ainda não responde, `running`, `ended`), `end_reason` (`client`, `idle`, `period`, `failed`, `admin`); a opção escolhida (`service`, `digest`, `models`, `gpus`, `cpus`); em `queued`, `expected_start`, a previsão do Slurm para os recursos (num dia cheio, pode ser horas depois; `null` enquanto ele não estima). Só o próprio serviço (outro: `404`). A porta no nó não aparece |
| `DELETE /v1/services/{id}` | encerra: cancela o job e devolve os núcleos; `204` |
| `GET`, `POST`, `PUT`, `PATCH`, `DELETE /v1/services/{id}/http/{caminho}` | repassa ao serviço, com a query e o corpo (até 16 MB, senão `422`), sem `Authorization`, cookies nem `X-Forwarded-*`; a resposta volta em *streaming* (SSE inclusive). Só em `running` (`409 service_not_ready`); serviço sem resposta: `502 service_unreachable`. Cada chamada conta como atividade: sem chamadas pelos `idle_minutes` da imagem, a sessão é encerrada (`idle`) |

Webhooks opcionais para serviços: `batch.finished` (para o `callback_url` do lote, ou o do serviço),
`reservation.started` e `service.state_changed` (`{ "service_id", "state", "reason", "at" }`, a cada
mudança de estado de uma sessão de serviço), para o do serviço, só `https`. Corpo `{ "id", "event", "at", "data" }`,
cabeçalhos `X-Event` e `X-Signature: sha256=<HMAC-SHA256 do corpo cru>` com o segredo do serviço,
que o admin recebe uma vez ao cadastrá-lo (`callback_secret`) e o OpenBao guarda
(`kv/clients/<id>`). Sem resposta 2xx, nova tentativa em 1, 2, 4… min (até 1 h), no máximo 8;
sem seguir redirecionamento.

---

## 6. Eventos ao vivo (SSE)

`GET /v1/events` (pessoas e admin). Formato:

```
id: 18342
event: session.queued
data: {"session_id":"4b0c…","project":"painel-vendas","position":2,"expected_start":"…"}
```

Uma conexão nova começa do evento mais recente (não recebe o passado). Ao reconectar com o cabeçalho
`Last-Event-ID`, recebe o que perdeu nos últimos 5 minutos, em ordem. A cada 25 s sem evento chega
um comentário `: heartbeat`, para o Pangolin e o Caddy não fecharem a conexão. Cada evento tem um
público (`{"project": slug}`, `{"person": username}` ou `{"admin": true}`) e só chega a quem
pertence a ele.

| Evento | Quem recebe | Dados |
|---|---|---|
| `session.preparing` | membros do projeto | `installed`, `total` |
| `session.queued` | membros do projeto | `position`, `expected_start`, `reason` |
| `session.estimate_changed` | membros do projeto | `expected_start`, `previous`, `earlier: bool` |
| `session.starting`, `session.ready` | membros do projeto | `open_url` (só para a dona) |
| `session.ending` | dona | `minutes_left` (30 ou 5) |
| `session.idle_warning` | dona | `end_at` |
| `session.ended` | membros do projeto | `reason` |
| `project.locked`, `project.unlocked` | membros do projeto | `by`, `until` |
| `upload.completed` | membros do projeto | `path`, `size` |
| `project.closed` | membros do projeto | — |
| `project.usage_changed` | membros do projeto e admin | `used`, `quota` (bytes, como o XFS conta) |
| `reservation.started`, `reservation.ended` | todos | `cpus`, `until` (sem dizer de quem) |
| `admin.queue_changed` | admin | `what`: a tabela que mudou (`sessions`, `service_sessions`, `reservations`, `llm_batches`). Sai a cada sessão, sessão de serviço, reserva ou lote criado, e a cada mudança de estado, período, previsão, fim ou núcleos; o portal relê servidor, fila e histórico |
| `admin.egress_alert` | admin | metadados |

---

## 7. Códigos de erro

| `code` | Status | Quando |
|---|---|---|
| `not_found` | 404 | recurso inexistente ou projeto de que a pessoa não é membro |
| `forbidden` | 403 | ação sobre sessão de outra pessoa; rota de admin sem papel ou sem MFA |
| `project_locked` | 409 | já há sessão no projeto no período pedido |
| `project_in_use` | 409 | renomear, mover, apagar ou encerrar projeto durante sessão de outra pessoa |
| `project_preparing` | 409 | arquivos de projeto cuja pasta o worker ainda não criou, ou de membro que o `sssd` da VM ainda não vê (até ~1 min) |
| `slot_taken` | 409 | o período deixou de estar livre entre a consulta e a confirmação |
| `cannot_extend` | 409 | mais tempo colide com reserva ou agendamento |
| `reservation_conflict` | 409 | reserva de serviço colide |
| `repo_unreachable` | 422 | o app da plataforma no GitHub não alcança o repositório |
| `limit_exceeded` | 422 | núcleos ou duração fora dos limites |
| `service_not_ready` | 409 | sessão de serviço ainda não responde ou já terminou (`state`) |
| `service_unreachable` | 502 | o serviço da sessão não respondeu ao repasse |
| `weekly_hours_exceeded` | 422 | passaria das horas agendadas na semana |
| `too_many_sessions` | 422 | passaria do limite de sessões simultâneas |
| `quota_exceeded` | 413 / 422 | cota de disco do projeto ou cota do serviço |
| `invalid_path` | 422 | nome ou caminho inválido |
| `server_paused` | 503 | admin pausou novas sessões; a sessão fica na fila |
| `already_exists` | 409 | já há arquivo ou pasta com esse nome no destino |
| `unauthorized` | 401 | sem token ou token inválido |
| `invalid_request` | 422 | corpo ou parâmetro fora do esquema; `fields` diz onde e o tipo do erro, nunca o valor enviado |
| `method_not_allowed`, `payload_too_large` | 405, 413 | |
| `internal_error` | 500 | falha inesperada: só o `request_id`, para cruzar com o log |

Todo corpo de erro traz `request_id`.

---

## 8. Admin (`/v1/admin`, só metadados)

Exige o grupo de admin **e** MFA no token. Nenhuma resposta traz nome, caminho ou conteúdo de
arquivo.

| Rota | Uso |
|---|---|
| `GET /admin/server` | `paused`, núcleos do nó e em uso, uso por classe (`by_class`: núcleos e jobs), reservas de hoje, sessões por estado (`sessions_by_state`) e sessões de serviço abertas por estado (`services_by_state`) |
| `POST /admin/server/pause`, `/resume` | pausar ou liberar: pausado, os nós de `ide` e `ide-net` ficam em `DRAIN` (sessões abertas seguem, nada novo começa) e `POST /v1/sessions` responde `503 server_paused`; `admin_settings.server.paused`; auditado |
| `GET /admin/queue` | fila completa: sessões vivas (pessoa, projeto, classe do job, IDE, recursos, estado, previsão, fim, job) sessões de serviço abertas (`services`: cliente, serviço, estado, GPUs, núcleos, minutos, previsão, início, fim, job) e reservas futuras |
| `POST /admin/service-sessions/{id}/end` | encerra uma sessão de serviço: cancela o job, o serviço recebe `service.state_changed` com `reason: admin`; auditado; `204` |
| `POST /admin/sessions/{id}/end` | encerra qualquer sessão |
| `POST /admin/sessions/{id}/extend` | `{ "hours": n }`: mais tempo, sem o teto de horas da pessoa; colisão com reserva ou com outra sessão do projeto continua `409 cannot_extend` |
| `POST /admin/jobs/{id}/class` | `{ "job_class": "alta" \| "normal" \| "fundo" }`: QoS do job no Slurm (operador); auditado |
| `GET/PUT /admin/settings` | as chaves editáveis de `admin_settings` (limites, inatividade, antecedência, folga, retenção, alerta de saída, `llm.window`); `PUT` parcial, conferido inteiro (mínimo ≤ padrão ≤ máximo, aviso antes do fim, antecedência ≥ um bloco); erro em `fields` por chave, sem ecoar o valor; auditado. `server.paused` e memória por núcleo não se editam aqui. A resposta traz `node` (`cpus`, `memory_mb`, `memory_mb_per_cpu` do nó de sessões no Slurm; `null` com a fila sem responder), e `session.cpus.max` acima de `node.cpus` é recusado |
| `GET/PUT /admin/classes` | `alta`, `normal`, `fundo`: prioridade e `max_cpus` (GrpTRES de CPU da QoS no Slurm; `null` = sem limite). `PUT { "limits": { "fundo": 4 } }`; auditado |
| `GET /admin/projects` | projetos ativos: nome, tipo, membros (contagem e `people`: username e nome), espaço usado, cota, classe e data de volta, internet, último uso, expiração, armazenamento pronto |
| `PUT /admin/projects/{slug}` | parcial: `quota_bytes` (vai primeiro ao `storage-gateway`; recusada lá, nada muda: `503`), `project_class` `alta` com `class_until` futuro (ou `normal`, que limpa a data), `expires_at` futuro (estender retenção), `internet_access` (plano, decisão 12.24; vale na próxima sessão); auditado |
| `DELETE /admin/projects/{slug}` | `{ "confirm": "<slug>" }`: encerra o projeto como em `DELETE /v1/projects/{slug}`, com motivo `admin` |
| `DELETE /admin/projects/{slug}/members/{username}` | tira a pessoa do projeto e do grupo-espelho; `422` se for o último membro (encerre o projeto), `409 project_in_use` se ela tiver sessão no projeto; auditado |
| `PUT /admin/package-defaults/{runtime}` | `{ "packages": [...] }`: a lista padrão (`r`, `python`, `node`) de todo projeto sem lista própria; nomes validados como nas listas do projeto; auditada pela contagem (nomes como `data.table` parecem arquivo para a auditoria). A leitura é `GET /v1/package-defaults` |
| `GET /admin/images` | as imagens dos IDEs que a plataforma roda (`IDE_IMAGES`, definido pelo Compose do INFRA com as mesmas tags) |
| `GET /admin/clients`, `POST /admin/clients`, `PUT /admin/clients/{id}` | serviços externos: cadastro (`authentik_client_id`, `authentik_application` (slug da aplicação no authentik, o emissor dos tokens do serviço), nome, `slurm_account`), classe (`normal`, `fundo`), `weekly_hours`, `max_reservation_cpus`, `state` (`active`, `suspended`); auditado |
| `GET`, `POST /admin/clients/{id}/service-images`, `PATCH`, `DELETE /admin/service-images/{id}`, `PUT /admin/clients/{id}/services/{nome}/order` | opções de um serviço que o cliente abre como sessão de serviço: `name` (o serviço), `image_ref` (`ghcr.io/didiprojects/<nome>@sha256:<digest>`, só por digest), `model` (um arquivo em `/srv/exec/models`, montado em `/models/<nome>` e dito à imagem como `MODEL_FILE`; opcional), `health_route`, `gpus` (0–8), `cpus`, `max_minutes`, `idle_minutes`. A lista traz só as ativas, por serviço e na ordem em que são tentadas (`preference`: 1 é a primeira). Cadastrar põe a opção no fim; `PUT .../order` com `{ "ids": [...] }` (todas as ativas do serviço, cada uma uma vez; senão `422`) define a ordem. `PATCH` muda os campos enviados (`model: null` tira o modelo); sessões abertas seguem com o que tinham. Apagar aposenta: some da lista, não abre mais, as sessões abertas seguem. Tudo auditado. O `.sif` sai do `infra/service-image.sh` na VM |
| `GET /admin/history` | o que pessoas e serviços rodaram, mais recente primeiro (até 200): sessões encerradas (`what: session`, com IDE e projeto), sessões de serviço encerradas (`service_session`, com `service`, GPUs e motivo do fim), lotes de IA (`llm_batch`, com itens) e reservas de serviços (`reservation`); cada linha com `at`, `kind` (`person`, `service`), `who`, núcleos, memória, `duration` (ISO 8601) e estado. `kind`, `from` e `to` filtram |
| `GET /admin/llm/batches` | lotes de IA, mais recentes primeiro: serviço, estado, itens, tempo de IA, interrupções (nunca itens nem respostas) |
| `POST /admin/llm/batches/{id}/cancel` | cancela o job e encerra o lote como `cancelled`, com as respostas que já tem; auditado |
| `GET /admin/audit` | auditoria, mais recente primeiro (`action`, `project`, `before` = id para paginar, `limit` ≤ 500); alvos de arquivo como hash e tamanho |
| `GET /admin/egress/events` | saídas e bloqueios, mais recente primeiro (`session_id`, `decision`, `before`, `limit`): sessão, projeto, pessoa, origem, destino, método, bytes, `changes` (arquivos de um push, contagem), commits, motivo do bloqueio. Acima de `egress.alert_bytes_per_day` enviados por uma sessão num dia (UTC), um alerta só: evento `admin.egress_alert` e auditoria `egress.alert` |

---

## 9. Rotas internas

Assinatura errada ou ausente: `401`, antes de ler o corpo. `/internal/slurm/events` responde `202`
`{"known": true | false}`: o evento só adianta; a sessão é atualizada pelo hub e pelo Slurm, e a
reconciliação do worker (a cada 10 s) chega ao mesmo estado sem ele.

Só na rede interna do Compose, com `X-Internal-Signature: sha256=<hex>` (HMAC-SHA256 do corpo
cru, chave `internal_hmac.key` em hexadecimal).

| Rota | Quem chama | Corpo |
|---|---|---|
| `POST /internal/slurm/events` | `PrologSlurmctld` / `EpilogSlurmctld` | `{ "job_id", "event": "start" \| "end", "state", "exit_code" }`. No `start`, `state` = `"RUNNING"` e `exit_code` = `null`; no `end`, `state` = `null` (o Slurm não dá o estado final ao `EpilogSlurmctld`: vem da reconciliação) e `exit_code` = `"<saída>:<sinal>"` |
| `POST /internal/projects/{slug}/key` | prólogo do nó (`project-key.py`) | `{ "job_id" }` → `{ "key" }`, só para um job vivo (sessão ou preparação) daquele projeto; se a API ainda não sabe o job da sessão, confere no hub. Senão `404`. Cada entrega fica na auditoria (`project.key_released`), sem a chave |
| `POST /internal/egress/events` | `egress-log` (registros do `pkg-proxy` e do `egress-proxy`), `git-gateway` | `{ "events": [ { "at", "job_id", "source": "pkg" \| "proxy" \| "git", "destination", "method", "bytes_out", "bytes_in", "decision": "allowed" \| "blocked", "block_reason" } ] }`, até 500 por lote. `at` em ISO 8601 (UTC); `destination` é domínio ou origem pública, nunca caminho; `job_id` é o job do Slurm da sessão (a API acha a sessão por `slurm_job_id`) ou `null` quando a origem não distingue sessões (espelhos) ou a credencial foi recusada; `block_reason`: `method` (tentativa de publicar), `denied`, `auth` (token recusado). O `git-gateway` manda também `files` e `commits` do push. Um lote sem resposta 2xx volta inteiro na rodada seguinte, então a API grava o lote todo ou nada e só responde 2xx depois de gravar |
