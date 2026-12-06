# serverScripts.API: clientes dos serviços externos

O que cada serviço oferece e o que falta está em `serverScripts.INFRA/docs/plano/INTEGRACOES.md`. Aqui está
**como a API implementa cada cliente**.

Padrão para todos:
- um `Protocol` em `app/integrations/<serviço>/port.py` com só as operações que a API usa;
- a implementação real (`client.py`), com `httpx.AsyncClient`, timeouts explícitos e
  nova tentativa só em operações idempotentes;
- o dublê (`tests/fakes/<serviço>.py`), com estado em memória, usado nos testes e em
  `INTEGRATIONS_MODE=fake`;
- nenhum cliente registra corpo de requisição ou resposta em log.

---

## 1. Slurm (`integrations/slurm`)

| Operação do port | Chamada real |
|---|---|
| `submit(job, as_user)` | `POST /slurm/v0.0.45/job/submit`; com GPUs, `tres_per_job: "gres/gpu:<n>"` (o `--gpus`) |
| `get_job(id, as_user)` | `GET /slurm/v0.0.45/job/{id}` |
| `list_jobs(since)` | `GET /slurm/v0.0.45/jobs/?update_time=` (operador) |
| `set_time_limit(id, minutes)` | `POST /slurm/v0.0.45/job/{id}` (operador) com `{"time_limit": …}`: a pessoa só pode baixar o próprio limite; o corpo é plano, como o teste da fila do INFRA envia ao mudar o `comment` do job |
| `set_cpus(id, cpus, memory_mb_per_cpu, as_user)` | `POST /slurm/v0.0.45/job/{id}` com `cpus_per_task`, `minimum_cpus`, `minimum_cpus_per_node` e `memory_per_cpu`, job pendente da pessoa. Só `cpus_per_task` deixava o mínimo por nó e a memória do tamanho submetido: o job nunca cabia (`BadConstraints`, 2026-12-04) |
| `update_job(id, hold)` | `POST /slurm/v0.0.45/job/{id}` |
| `cancel(id, as_user)` | `DELETE /slurm/v0.0.45/job/{id}` |
| `create_reservation(name, user, start, minutes, cpus, partition, account)` | `POST /slurm/v0.0.45/reservation` (operador) com `name`, `users` (sessão) ou `accounts` (serviço externo; não verificado contra o Slurm real), `node_list` (os nós da partição), `core_count`, `start_time`, `duration` em minutos: o corpo do passo 6 do teste da fila do INFRA |
| `delete_reservation(name)` | `DELETE /slurm/v0.0.45/reservation/{name}` (operador); reserva inexistente não é erro |
| `reservations()` | `GET /slurm/v0.0.45/reservations/` (operador): nome, início, fim, `core_count` |
| `partition_size(partition)` | `GET /slurm/v0.0.45/nodes/` (operador): soma dos `cpus` e da `real_memory` dos nós da partição; a memória por núcleo é a divisão das duas, como o `MaxMemPerCPU` das partições. Lido no máximo uma vez por minuto por processo (`services/node.py`) |
| `free_gpus(partition)` | `GET /slurm/v0.0.45/nodes/` (operador): `gres` menos `gres_used` (`gpu[:tipo]:<n>`) dos nós da partição que aceitam job (sem `DOWN`, `DRAIN`, `FAIL`, `FUTURE`, `NOT_RESPONDING`); nó sem GRES conta 0. Sem resposta do Slurm, a sessão de serviço conta 0 e vai para a opção de núcleos |
| `set_nodes_state(partition, DRAIN / RESUME, reason)` | `POST /slurm/v0.0.45/node/{name}` (operador) com `{"state": [...], "reason": ...}`, para cada nó da partição |
| `set_qos(id, qos)` | `POST /slurm/v0.0.45/job/{id}` (operador) com `{"qos": ...}` |
| `job_usage(id)` | `GET /slurmdb/v0.0.45/job/{id}` (operador): `time.total` / `time.elapsed` = núcleos em média; maior `steps[].tres.requested.max` do tipo `mem` (bytes, o `MaxRSS` do `sacct`; `consumed` é a escrita em disco e não traz memória) = pico de memória; sem `elapsed`, sem passos ou com CPU e memória ainda zerados, ainda não contabilizado (a tarefa tenta de novo) |
| `set_comment(id, comment)` | `POST /slurm/v0.0.45/job/{id}` (operador) com `{"comment": …}`: `exec-idle:<epoch>` no aviso de inatividade, `""` quando a contagem zera (o teste da fila do INFRA faz a mesma chamada) |
| `classes()` / `set_class_cpus(name, cpus)` | `GET/POST /slurmdb/v0.0.45/qos/` (operador): prioridade e `limits.max.tres.total` de tipo `cpu` (GrpTRES); `-1` tira o limite |
| `ensure_account(project / client)` | `POST /slurmdb/v0.0.45/accounts/`, `/associations/` |

**Autenticação:** cabeçalhos `X-SLURM-USER-NAME` e `X-SLURM-USER-TOKEN`; o token é um JWT HS256
assinado com a chave de `SLURM_JWT_KEY_FILE`, `sun` = username, `exp` = agora + 60 s. Gerado a cada
chamada em `integrations/slurm/jwt.py`. As chamadas "(operador)" e as reservas usam o usuário
`scripts-api` da fila (AdminLevel=Operator, sem poder submeter jobs; serverScripts.INFRA PR 1.6).

**Atividade dos jobs de sessão** (`integrations/job_activity.py`, para a inatividade): um agente
root no `slurmd` grava a cada 30 s, para cada job de sessão, `ACTIVITY_DIR/<job id>.json` com
`{"cpu_seconds": <usage_usec do cpu.stat do cgroup do job / 1e6>, "at": <epoch>}`, numa pasta
montada só leitura na API (`ACTIVITY_DIR`, padrão `/srv/exec/activity`). Arquivo ausente, pela
metade ou fora desse formato conta como sem amostra. O agente é do serverScripts.INFRA (pendente).

**Lotes de IA** (`integrations/llm_files.py`, roadmap 8.2; plano, seção 5.9): a pasta do lote é
`LLM_DIR/<lote>/` (padrão `/srv/exec/llm`), fora dos projetos. A API grava `items.jsonl` (uma linha
`{"id", "prompt"}` por item) antes de submeter; o job (`/usr/local/libexec/exec/llm-batch.sh`, do
serverScripts.INFRA, com `LLM_BATCH=<lote>` no ambiente, sem rede e sem pasta de projeto) acrescenta
`results.jsonl` (uma linha `{"id", "response"}` por item) e, ao voltar depois de uma preempção, pula
os ids já respondidos. Linha pela metade é ignorada. `submit` como `LLM_SLURM_USER`, partição `llm`,
QoS `fundo`, conta do serviço, `cpus_per_task` = `LLM_CPUS` (a memória do modelo vem com os núcleos),
`time_limit` = `max_ai_minutes`, saída em `<lote>/job.log`.

**Preparação de pacotes** (serverScripts.INFRA PR 3.6, `images/slurm/prep.sh`): `submit` como a
pessoa, com `partition: prep`, `qos: normal`, `account: proj-<slug>`, `cpus_per_task` e
`time_limit` de `prep.limits`, `current_working_directory: /tmp`,
`standard_output: /srv/exec/prep-logs/<slug>/<sessão>.log`, script
`#!/bin/bash\nexec /usr/local/libexec/exec/prep.sh` e no `environment`:

| Variável | Valor |
|---|---|
| `PREP_PROJECT` | slug do projeto |
| `PREP_SESSION` | id da sessão (nome do arquivo de status) |
| `PREP_IDE` | `jupyter`, `rstudio`, `vscode` ou `terminal` |
| `PREP_R`, `PREP_PYTHON`, `PREP_NODE` | a lista de cada runtime, separada por espaço (`six==1.17.0`, `left-pad@1.3.0`; R sem versão) |

O progresso e o resultado ficam em `/srv/exec/prep-logs/<slug>/<sessão>.json`, reescrito a cada
pacote: `{"state": "running" | "done" | "partial" | "failed", "total", "installed", "failed":
[{"runtime", "package", "reason"}]}` (`reason`: `invalid name`, `installer failed`, `timed out`,
`<runtime> is not in this IDE`). A API lê esse arquivo (montagem só leitura de `prep-logs`) a
cada evento do job e na reconciliação; o fim do job vem pelo evento de `EpilogSlurmctld`. Job que
termina sem `.json` com `state` final (tempo esgotado, nó perdido) conta como `failed`. A pasta
`prep-logs/<slug>/` (dono `root`, grupo `exec-proj-<slug>`, `2770`) é criada junto com a pasta do
projeto.

**Sucesso se julga pelo corpo, não pelo status.** Medido no serverScripts.INFRA (PR 1.4): com um
token inválido, `GET /slurm/v0.0.45/ping/` responde **HTTP 200** e o controlador aparece como não
respondendo no corpo. O cliente confere `errors` (e, no ping, `responding`) em toda resposta.

**Reservas guardam núcleos, não memória.** Medido no serverScripts.INFRA (PR 1.6): uma reserva
pedida com `tres: cpu, mem` é criada só com `cpu`. Por isso a memória vem presa aos núcleos (plano,
decisão 12.22): o cliente nunca manda memória ao Slurm nem ao hub, só núcleos.

**Versão da API:** o caminho `v0.0.45` fica numa constante. A cada atualização do Slurm na
plataforma, o `openapi.json` novo vai para `tests/contracts/slurm-openapi.json`, e o teste de
contrato (`tests/unit/test_slurm_contract.py`) confere que cada chamada do cliente existe, que
cada campo enviado está no esquema de entrada com tipo compatível e que cada campo lido está no
de saída. O arquivo sai da imagem do Slurm do serverScripts.INFRA, sem controlador rodando:

```sh
docker run --rm --entrypoint sh <imagem serverscripts-slurm> -c \
  'printf "ClusterName=c\nSlurmctldHost=x\nAuthType=auth/jwt\n" > /tmp/slurm.conf;
   SLURM_CONF=/tmp/slurm.conf slurmrestd --generate-openapi-spec -s slurmctld,slurmdbd -d v0.0.45' \
  > tests/contracts/slurm-openapi.json
```

O documento declara `node_list`, `users` e `accounts` como listas (`hostlist_string`,
`csv_string`), mas o `slurmrestd` aceita também texto separado por vírgula, que é o que o teste de
fila do INFRA manda: o teste de contrato aceita as duas formas.

---

## 2. JupyterHub (`integrations/jupyterhub`)

| Operação | Chamada |
|---|---|
| `start(user, server, options)` | `POST /hub/api/users/{user}/servers/{server}` com `user_options`: `ide`, `cpus`, `hours`, `qos`, `account`, `reservation`, `begin`, `internet` (o projeto é o nome do servidor) |
| `progress(user, server)` | `GET /hub/api/users/{user}/servers/{server}/progress` (stream) |
| `status(user)` | `GET /hub/api/users/{user}`: `ready`, `pending`, `url`, `last_activity` por servidor |
| `stop(user, server)` | `DELETE /hub/api/users/{user}/servers/{server}` |

**Autenticação:** `Authorization: token <JUPYTERHUB_API_TOKEN>`, token de serviço com os escopos
`servers`, `read:users`, `read:servers`, `admin:servers` e `admin:server_state` (o `job_id` do
batchspawner só aparece no estado do servidor). A pessoa é criada no hub no primeiro uso
(`POST /users/{user}`, `409` = já existe).

**Contrato com a plataforma:** o `jupyterhub_config.py` do serverScripts.INFRA precisa ler esses
`user_options` e passá-los ao batchspawner (`#SBATCH --cpus-per-task`, `--time`, `--reservation`,
`--begin`, `--qos`, `--account`; a memória vem dos núcleos). O nome do servidor é o `slug` do
projeto. `internet: true` marca o job para o firewall do nó abrir o `egress-proxy` só para ele
(plano, decisão 12.24); a API só envia `true` para projeto com `internet_access`.

---

## 3. storage-gateway (`integrations/storage_gateway`)

HTTP sobre socket unix (`httpx.AsyncHTTPTransport(uds=...)`, `STORAGE_GATEWAY_SOCKET`), como o
serverScripts.INFRA construiu (PR 4.1): `POST /v1/<op>` com `{"project", "person", ...}` (a pessoa pelo
username; o gateway resolve uid e grupos pelo `sssd` e confere que é membro do grupo do projeto antes
de qualquer coisa), resposta `{"ok": true, ...}` ou `{"ok": false, "error": "<código>"}`. O
`upload_append` leva os bytes no corpo e `project`, `person`, `upload_id`, `offset` na query.

Códigos do gateway e o que a API responde: `not_found` e `not_member` → `404` (o segundo só aparece se
o `sssd` ainda não viu um membro novo do authentik); `exists` → `409 already_exists`;
`invalid_path` → `422 invalid_path`; `forbidden` → `403`; `no_space` → `413 quota_exceeded`; o resto
→ `503 platform_unavailable`.

| Operação | Observação |
|---|---|
| `list(project, path, as_person)` | nome, tipo, tamanho, data, uid de quem alterou |
| `mkdir`, `rename`, `move`, `delete` | como a pessoa |
| `upload_open(project, tmp_id, length)`, `upload_append(tmp_id, offset, bytes)`, `upload_commit(tmp_id, dest, sha256)`, `upload_abort` | arquivo temporário dentro do projeto |
| `usage(project)` | bytes usados |
| `destroy(project)` | apaga tudo, sem listar (encerramento de projeto) |
| `create(project, quota_bytes)` | como root, sem pessoa, com a chave no `X-Project-Key`: pasta cifrada do grupo sob cota XFS (INFRA 4.4). `exists` = já feita |
| `quota(project[, quota_bytes])` | como root: `used` e `limit` como o XFS conta; com `quota_bytes`, troca o limite antes |

**Criação (7.1):** a tarefa `project_storage` do worker (a cada 60 s) pega os projetos ativos sem
`storage_ready_at`, lê a chave no OpenBao ou a cria, chama `create` com a cota do projeto e marca o
projeto. Tudo pode ser repetido: a chave é lida antes de ser criada, e `exists` do gateway quer dizer
que uma rodada anterior fez a pasta com essa mesma chave. A mesma tarefa atualiza `used_bytes` com o
`quota` de cada projeto pronto, e a API mede de novo logo depois de um envio ou de apagar
(`services/usage.py`). É sempre o `quota`, nunca o `usage`: a soma dos arquivos deixa de fora pastas
e metadados e fazia o número pular sozinho. Quando o número muda, sai `project.usage_changed`.

Não há `read`. Abrir e fechar a pasta gocryptfs é feito pelo próprio gateway, só pelo tempo da
operação, com a chave que a API manda no cabeçalho `X-Project-Key` de cada chamada (o gateway não
tem rede; a API busca a chave no OpenBao, decisão de 2026-11-27). Chave errada: `403 bad_key`.

---

## 4. authentik (`integrations/authentik`)

| Operação | Uso |
|---|---|
| validação de tokens | JWKS em cache (`core/auth.py`), sem chamar o authentik a cada requisição |
| `user(username)` | `GET /api/v3/core/users/?username=`: pk, nome e e-mail, para fazer a pessoa em `people` (uid, gid) |
| `create_group` / `delete_group` | `POST /api/v3/core/groups/` e `DELETE /api/v3/core/groups/{pk}/`: o grupo-espelho de um projeto |
| `add_user` / `remove_user` | `POST /api/v3/core/groups/{pk}/add_user/` e `/remove_user/` com `{"pk": <user>}` |
| `group_users` | `GET /api/v3/core/groups/{pk}/`: os pks dos membros, para a reconciliação |

**Quem manda nos projetos é a API** (decisão de 2026-12-03). No authentik ficam só os grupos de
acesso: `serverscripts:user` (`USER_GROUP`, quem usa o Servidor) e `serverscripts:admin`. Projetos,
membros e convites estão no banco (`services/projects.py`). Para o `sssd` do nó, a API mantém um
**grupo-espelho** `exec-proj-<slug>` por projeto, com os membros, que ninguém edita à mão: cria ao
criar o projeto, põe e tira membros ao aceitar convite, sair ou ser removido pelo admin, e apaga ao
encerrar. A mudança chega ao authentik antes do commit: se o authentik recusa, nada muda aqui.

O token de API precisa de: ver usuários; adicionar, alterar e apagar grupos.

**`reconcile_projects`** (`services/members.py`, a cada 5 min no worker): para cada projeto ativo
com grupo-espelho, recoloca no grupo exatamente os membros do banco (pelo `people.authentik_pk`) e
a conta do Slurm com os mesmos membros. Grupo sumido vira erro no log; nada no banco muda.

**Conta do projeto no Slurm:** na criação, no aceite de convite, na saída e na reconciliação, como
operador, a conta `proj-<slug>` (sob `root`,
herdando as classes `alta`, `normal` e `fundo`) e exatamente os membros ativos associados a ela:
`POST /slurmdb/v0.0.45/accounts_association/`, `GET /associations/?account=`, `POST
/users_association/` para quem falta e `DELETE /associations/?account=&user=` para quem saiu. As
sessões e os jobs de preparação usam essa conta; sem ela o Slurm recusa ("Invalid account"). Medido
no slurmrestd 26.05: o que já existe responde 304 sem erro; `users_association` exige o campo
`user` (422 sem ele), e `{}` não mexe na conta padrão da pessoa; uma associação com job rodando
não sai (fica para a próxima rodada). Falha do Slurm não desfaz nada: vira aviso no log e a
reconciliação tenta de novo.

**uid e gid** são calculados como o provedor LDAP do authentik calcula, para baterem com o `sssd`
do nó: atributo `uidNumber` / `gidNumber`, senão `AUTHENTIK_UID_START_NUMBER + pk` da pessoa e
`AUTHENTIK_GID_START_NUMBER + num_pk` do grupo. O gid de uma pessoa é o do grupo pessoal (= uid).
A pessoa é identificada pelo uid: um username renomeado no authentik segue o mesmo registro. A
pessoa entra em `people` na primeira vez que cria um projeto ou aceita um convite.

---

## 5. OpenBao (`integrations/openbao`)

| Operação | Uso |
|---|---|
| `project_key_create(slug)` | na criação do projeto |
| `project_key_get(slug)` | entregue ao gateway e ao prólogo da sessão, nunca registrada |
| `project_key_destroy(slug)` | encerramento de projeto |
| `secret_get(path)` | segredos de callbacks de serviços |

Autenticação por AppRole (`OPENBAO_ROLE_ID` + `OPENBAO_SECRET_ID_FILE`), com política que só
alcança `kv/projects/*` e `kv/clients/*`.

---

## 6. git-gateway (`integrations/git_gateway`)

API própria do serviço do serverScripts.INFRA (PR 3.3), em `GIT_GATEWAY_URL`
(`http://git-gateway:8083`, `control_net`), com `Authorization: Bearer <GIT_GATEWAY_TOKEN_FILE>`:

| Operação | Chamada |
|---|---|
| `link(project, url, mode)` | `PUT /v1/links/<slug>/<dono>/<repo>` com `{"mode": "read" \| "read_write"}`. `200`; `422 unreachable` se a credencial da plataforma (GitHub App) não alcança o repositório: a API devolve isso ao membro como "instale o app da plataforma nesse repositório" |
| `unlink(project, url)` | `DELETE /v1/links/<slug>/<dono>/<repo>`: `204`, `404` se não havia; o espelho do projeto é apagado |
| `links(project)` | `GET /v1/links/<slug>`: `{"<dono>/<repo>": "<mode>"}` (reconciliação com `project_repos`) |
| `limits()` / `set_limits(...)` | `GET` / `PUT /v1/limits`: `{"max_file_bytes", "max_push_bytes", "blocked_extensions": [".csv", ...]}`; padrão 2 MB, 10 MB e as extensões de dados mais comuns |

Só repositórios do GitHub (`url` = `https://github.com/<dono>/<repo>`). O gateway guarda os vínculos
dele; `project_repos` continua sendo a fonte, e a API reaplica o que faltar.

Os registros de `fetch` e `push` chegam por `POST /internal/egress/events` (`source: "git"`,
`destination: "github.com/<dono>/<repo>"`, com `files` e `commits` do push; motivos `not linked`,
`read only`, `data file`, `file size`, `push size`, `upstream`).

---

## 7. SMTP (`integrations/mail`)

`smtplib` com STARTTLS numa thread (`SmtpMailer`); sem `SMTP_HOST`, só registra o assunto no log
(`LogMailer`). Modelos em `app/templates/email/`, em português: `<modelo>.txt` (assunto, linha em
branco, texto) e `<modelo>.html`, montados por `services/emails.py`. Cada modelo aceita só os
valores que nomeia (`project`, `time`, `date_time`, `minutes`, `reason`, `packages`, `days`, `by`),
todos obrigatórios; valor com cara de caminho (barra entre letras ou contrabarra) é recusado, e no
HTML todo valor é escapado.

| Modelo | Quando |
|---|---|
| `session_ready` | sessão pronta |
| `estimate_earlier` | previsão adiantou ≥ 30 min |
| `session_ending` | 30 min para o fim |
| `idle_warning` | 20 min ociosa |
| `session_ended` | terminou, com o motivo |
| `prep_failed` | pacotes que falharam |
| `retention_warning` | 7 dias para o encerramento do projeto |
| `project_closed` | projeto encerrado e por quem |

Nenhum e-mail traz nome de arquivo.

---

## 8. Ganchos e registros que chegam à API

| Origem | Rota | Assinatura |
|---|---|---|
| `PrologSlurmctld` / `EpilogSlurmctld` | `POST /internal/slurm/events` | HMAC com `INTERNAL_HMAC_KEY_FILE` |
| `egress-log` (por `pkg-proxy` e `egress-proxy`), `git-gateway` | `POST /internal/egress/events` | idem |

Os scripts dos ganchos ficam no serverScripts.INFRA (`deploy/config/slurm/`) e fazem uma única chamada
`curl` com tempo limite de 2 s, para não atrasar o agendador se a API estiver fora.

## 9. Sessões de serviço (`integrations/service_relay`)

HTTP até o nó (`SERVICE_NODE_HOST`), na porta que a API reservou para a sessão (`21000-21999`). O
host vem da configuração e a porta do banco: nada da requisição do serviço escolhe o destino, e o
firewall do nó só deixa a `scripts-api` entrar nessa faixa (INFRA, ARQUITETURA 3.1).

- `healthy(port, route)`: `GET` na rota de saúde da imagem, 5 s; `200` é pronto.
- `send(...)`: repassa método, caminho, query e corpo, sem cabeçalhos de salto, `Authorization`,
  cookies e `X-Forwarded-*` nos dois sentidos, e devolve a resposta em *streaming* (sem buffer).
  Leitura até 300 s entre dois pedaços: um modelo pode pensar por minutos.
- Dublê: `tests/fakes/service_relay.py`.
