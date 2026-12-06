# serverScripts.API: modelo de dados

Postgres 16 (`scripts-db`). Migrações com Alembic, uma por mudança coesa. Extensões: `btree_gist`
(tranca por projeto) e `pgcrypto` (`gen_random_uuid`).

Princípios:
- O banco guarda **estado e metadados**. Arquivos, bibliotecas e logs de preparação ficam no disco
  do projeto.
- **Nenhum nome de arquivo** em tabela. Onde for preciso referenciar um arquivo (auditoria), vai
  `path_hash` (`sha256(slug || '/' || caminho)`) e tamanho.
- Regras críticas são **restrições do banco**, não `if` no código: tranca por projeto, sessão
  ativa única, estados válidos.

---

## 1. Esquema

```sql
-- Pessoas que entram pelo authentik; uid/gid vêm do LDAP (o mesmo do sssd)
CREATE TABLE people (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username      TEXT UNIQUE NOT NULL,          -- preferred_username
    display_name  TEXT,
    email         TEXT,
    uid           INTEGER UNIQUE NOT NULL,
    gid           INTEGER NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at  TIMESTAMPTZ,
    authentik_pk  INTEGER UNIQUE                 -- o usuário no authentik (grupos-espelho)
);

-- Projeto criado na plataforma (decisão de 2026-12-03); o authentik tem só o grupo-espelho
CREATE TABLE projects (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    -- Único entre os não encerrados (índice projects_slug_open): o nome volta depois de encerrar.
    slug            TEXT NOT NULL CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'),
    name            TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('individual', 'team')),
    gid             INTEGER UNIQUE NOT NULL,
    class           TEXT NOT NULL DEFAULT 'normal' CHECK (class IN ('alta', 'normal')),
    class_until     TIMESTAMPTZ,                  -- volta a normal depois disso
    quota_bytes     BIGINT NOT NULL DEFAULT 21474836480,
    -- Internet livre nas sessões (plano, decisão 12.24): só o admin muda, com auditoria.
    internet_access BOOLEAN NOT NULL DEFAULT false,
    used_bytes      BIGINT NOT NULL DEFAULT 0,    -- o XFS conta; worker project_storage
    storage_ready_at TIMESTAMPTZ,                 -- chave e pasta cifrada feitas (7.1)
    last_used_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ NOT NULL,         -- last_used_at + 30 dias (ou estendido)
    retention_warned_at TIMESTAMPTZ,              -- aviso de retenção enviado para esta data (7.3)
    state           TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'closing', 'closed')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at       TIMESTAMPTZ,
    closed_by       UUID REFERENCES people(id),
    close_reason    TEXT CHECK (close_reason IN ('member', 'admin', 'retention')),
    authentik_group TEXT                          -- pk do grupo-espelho exec-proj-<slug>
);

-- Os membros (fonte da verdade); o grupo-espelho no authentik segue esta tabela
CREATE TABLE project_members (
    project_id  UUID REFERENCES projects(id) ON DELETE CASCADE,
    person_id   UUID REFERENCES people(id) ON DELETE CASCADE,
    synced_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, person_id)
);

-- Convites (decisão de 2026-12-03), por e-mail (link: só o sha256 do token; 7 dias) ou por
-- usuário (respondido na plataforma; 2 dias); uso único, revogável
CREATE TABLE project_invitations (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id   UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    email        TEXT CHECK (email = lower(email)),
    username     TEXT,
    token_hash   TEXT UNIQUE,                    -- só nos convites por e-mail
    invited_by   UUID REFERENCES people(id),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ NOT NULL,
    accepted_at  TIMESTAMPTZ,
    accepted_by  UUID REFERENCES people(id),
    revoked_at   TIMESTAMPTZ,
    declined_at  TIMESTAMPTZ,
    CHECK ((email IS NULL) <> (username IS NULL)),
    CHECK ((token_hash IS NULL) = (email IS NULL))
);

-- Listas de pacotes: padrão por runtime (project_id NULL) e ajuste por projeto
CREATE TABLE package_lists (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id  UUID REFERENCES projects(id) ON DELETE CASCADE,
    runtime     TEXT NOT NULL CHECK (runtime IN ('r', 'python', 'node')),
    packages    JSONB NOT NULL,                   -- ["data.table", "fable"]; versão só em python e node
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by  UUID REFERENCES people(id),
    UNIQUE NULLS NOT DISTINCT (project_id, runtime)
);

-- Repositórios Git vinculados (git-gateway)
CREATE TABLE project_repos (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    url         TEXT NOT NULL,
    mode        TEXT NOT NULL CHECK (mode IN ('read', 'read_write')),
    created_by  UUID REFERENCES people(id),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, url)
);

-- Sessões de IDE
CREATE TABLE sessions (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id        UUID NOT NULL REFERENCES projects(id),
    person_id         UUID NOT NULL REFERENCES people(id),
    ide               TEXT NOT NULL CHECK (ide IN ('rstudio', 'jupyter', 'vscode', 'terminal')),
    cpus              SMALLINT NOT NULL CHECK (cpus > 0),
    memory_mb         INTEGER NOT NULL CHECK (memory_mb > 0),  -- cpus × fatia por núcleo no pedido (12.22)
    hours             NUMERIC(4,1) NOT NULL CHECK (hours > 0),
    mode              TEXT NOT NULL CHECK (mode IN ('scheduled', 'asap')),
    internet          BOOLEAN NOT NULL DEFAULT false, -- o que o projeto permitia no pedido (12.24)
    state             TEXT NOT NULL CHECK (state IN ('scheduled', 'preparing', 'queued', 'starting',
                                                     'ready', 'ending', 'ended', 'cancelled')),
    period            TSTZRANGE NOT NULL,         -- reservado (marcado) ou previsto (asap)
    expected_start    TIMESTAMPTZ,                -- asap: start_time do Slurm
    estimate_baseline TIMESTAMPTZ,   -- previsão do último e-mail de adiantamento (4.4)
    end_warned        SMALLINT,      -- último aviso de fim enviado: 30 ou 5 (5.1); estender zera
    started_at        TIMESTAMPTZ,
    ends_at           TIMESTAMPTZ,
    ended_at          TIMESTAMPTZ,
    end_reason        TEXT CHECK (end_reason IN ('time_limit', 'user', 'idle', 'admin', 'failed',
                                                 'project_closed')),
    slurm_job_id      BIGINT,
    slurm_reservation TEXT,                       -- só nas marcadas
    hub_server        TEXT,                       -- nome do servidor no JupyterHub
    packages          JSONB NOT NULL,             -- lista usada nesta sessão
    prep_job_id       BIGINT,
    prep_state        TEXT CHECK (prep_state IN ('pending', 'running', 'done', 'partial', 'failed')),
    prep_failed       JSONB,                      -- nomes de pacotes que falharam
    idle_minutes      SMALLINT NOT NULL DEFAULT 0,
    idle_warned_at    TIMESTAMPTZ,
    cpu_seconds       DOUBLE PRECISION,  -- última amostra de CPU do job (5.2)
    cpu_sampled_at    TIMESTAMPTZ,
    usage_max_mem_mb  INTEGER,                    -- do slurmdbd, no fim
    usage_avg_cpus    NUMERIC(5,2),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (state <> 'ended' OR ended_at IS NOT NULL),
    CHECK (state <> 'ended' OR end_reason IS NOT NULL),
    CHECK (end_reason IS NULL OR state IN ('ending', 'ended')),  -- ending já tem o motivo
    -- Tranca: uma sessão viva por projeto em qualquer instante (decisão 12.12)
    CONSTRAINT sessions_project_lock EXCLUDE USING gist (project_id WITH =, period WITH &&)
        WHERE (state NOT IN ('ended', 'cancelled'))
);
CREATE INDEX sessions_person_active ON sessions (person_id) WHERE state NOT IN ('ended', 'cancelled');
CREATE INDEX sessions_state ON sessions (state);
CREATE UNIQUE INDEX sessions_slurm_job ON sessions (slurm_job_id) WHERE slurm_job_id IS NOT NULL;

-- Serviços externos
CREATE TABLE clients (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    authentik_client_id TEXT UNIQUE NOT NULL,
    authentik_application TEXT,                   -- slug: o iss dos tokens do serviço; sem ele, recusado
    name               TEXT NOT NULL,
    slurm_account      TEXT NOT NULL,
    class              TEXT NOT NULL DEFAULT 'normal' CHECK (class IN ('normal', 'fundo')),
    weekly_hours       NUMERIC(5,1),              -- cota de reservas
    max_reservation_cpus SMALLINT,
    llm_minutes_per_batch SMALLINT,
    callback_url       TEXT,
    callback_secret_ref TEXT,                     -- caminho no OpenBao
    state              TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'suspended'))
);

CREATE TABLE reservations (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id          UUID REFERENCES clients(id),
    kind               TEXT NOT NULL CHECK (kind IN ('client', 'ai_window')),
    period             TSTZRANGE NOT NULL,
    cpus               SMALLINT NOT NULL,
    memory_mb          INTEGER NOT NULL,
    slurm_reservation  TEXT NOT NULL,
    state              TEXT NOT NULL CHECK (state IN ('active', 'cancelled', 'done')),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE llm_batches (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id       UUID NOT NULL REFERENCES clients(id),
    state           TEXT NOT NULL CHECK (state IN ('queued', 'running', 'preempted', 'done',
                                                   'timed_out', 'cancelled', 'failed')),
    items_total     INTEGER NOT NULL,
    items_done      INTEGER NOT NULL DEFAULT 0,
    max_ai_minutes  SMALLINT NOT NULL,
    ai_seconds_used INTEGER NOT NULL DEFAULT 0,
    preemptions     SMALLINT NOT NULL DEFAULT 0,
    slurm_job_id    BIGINT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);
-- Itens e respostas ficam em arquivos do diretório do lote (fora dos projetos)

-- Configuração de produto, editada pelo admin
CREATE TABLE admin_settings (
    key         TEXT PRIMARY KEY,                 -- 'session.max_cpus', 'idle.end_minutes', ...
    value       JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by  UUID REFERENCES people(id)
);

-- Saídas da camada de saída (sem nomes de arquivo)
CREATE TABLE egress_events (
    id          BIGSERIAL PRIMARY KEY,
    at          TIMESTAMPTZ NOT NULL,
    session_id  UUID REFERENCES sessions(id),     -- pelo job_id do registro; nulo nos espelhos
    source      TEXT NOT NULL CHECK (source IN ('pkg', 'git', 'proxy')),
    destination TEXT NOT NULL,                    -- domínio ou repositório
    method      TEXT,
    bytes_out   BIGINT NOT NULL DEFAULT 0,
    bytes_in    BIGINT NOT NULL DEFAULT 0,
    files       INTEGER,                          -- git push: quantidade de arquivos
    commits     INTEGER,                          -- git push: quantidade de commits
    decision    TEXT NOT NULL CHECK (decision IN ('allowed', 'blocked')),
    block_reason TEXT                             -- 'method', 'denied', 'auth'; git: 'not linked', 'read only', 'data file', 'file size', 'push size', 'upstream'
);
CREATE INDEX egress_events_session_day ON egress_events (session_id, at);

-- Auditoria: só inserção (o usuário da aplicação não tem UPDATE nem DELETE)
CREATE TABLE audit_events (
    id          BIGSERIAL PRIMARY KEY,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor_kind  TEXT NOT NULL CHECK (actor_kind IN ('person', 'admin', 'client', 'platform')),
    actor_id    UUID,
    action      TEXT NOT NULL,                    -- 'file.uploaded', 'session.requested', ...
    project_id  UUID,
    target_kind TEXT,                             -- 'file', 'session', 'reservation', ...
    target_ref  TEXT,                             -- path_hash para arquivos; id para o resto
    size_bytes  BIGINT,
    details     JSONB,                            -- sem nomes de arquivo
    ip          INET
);
CREATE INDEX audit_events_project_at ON audit_events (project_id, at DESC);

-- Eventos para SSE com reenvio (Last-Event-ID); limpeza após 5 min
CREATE TABLE events_outbox (
    id          BIGSERIAL PRIMARY KEY,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    audience    JSONB NOT NULL,                   -- {"project": "...", "person": "...", "admin": true}
    type        TEXT NOT NULL,
    payload     JSONB NOT NULL
);
```

---

## 2. Permissões no banco

- A aplicação conecta com o papel `scripts_app`: `SELECT, INSERT, UPDATE, DELETE` em tudo, **exceto**
  `audit_events`, onde só tem `SELECT, INSERT`.
- As migrações rodam com `scripts_owner`, usado só no deploy, pela própria imagem
  (`alembic upgrade head`). O papel `scripts_app` é criado antes pelo bootstrap do banco (serverScripts.INFRA,
  fase 5.1); a migração concede os privilégios quando ele existe, então um banco de desenvolvimento
  sem ele também migra.

## 3. Retenção dos próprios registros

| Tabela | Guarda |
|---|---|
| `events_outbox` | 5 minutos |
| `egress_events` | 1 ano |
| `audit_events` | 5 anos; registros de projeto encerrado continuam, porque só têm hashes e metadados |
| `sessions` encerradas | 1 ano |

## 4. Configuração inicial (seed)

`admin_settings` com os limites da decisão 12.15 do plano, ajustados à VM inicial de 16 vCPUs e
40 GB (decisão 12.20):

| Chave | Valor |
|---|---|
| `session.cpus` | `[1, 8]`, padrão 2 |
| `session.memory_mb_per_cpu` | lido do nó de sessões no Slurm (`NODE_MEMORY_MB / NODE_CPUS`), não guardado aqui (decisão 12.22) |
| `session.hours` | `[1, 12]`, padrão 4 |
| `session.extend_step_hours` | 1 |
| `session.max_concurrent_per_person` | 2 |
| `schedule.weekly_hours_per_person` | 40 |
| `schedule.lead_minutes` | `[30, 20160]` (30 min a 14 dias) |
| `schedule.slot_minutes` | 30 |
| `schedule.asap_slack` | `{ "cpus": 2 }` |
| `schedule.reserve_slack` | `{ "cpus": 4 }`: núcleos que o agendamento sempre deixa livres (ARQUITETURA 8.1) |
| `idle.warn_minutes`, `idle.end_minutes` | 20, 30 |
| `idle.cpu_threshold` | 0.05 |
| `prep.limits` | `{ "cpus": 2, "minutes": 30 }` |
| `estimate.notify_earlier_minutes` | 30 |
| `server.paused` | `false` (6.1: pausa do admin) |
| `llm.window` | ausente: `{ "start": "HH:MM" (UTC), "hours", "cpus" }` reserva os núcleos da IA todo dia; os períodos livres descontam (6.2) |
| `project.default_quota_bytes` | 20 GB |
| `project.max_per_person` | 3 (projetos de que uma pessoa pode ser membro; decisão de 2026-12-03) |
| `retention.days`, `retention.warn_days` | 30, 7 |
| `egress.alert_bytes_per_day` | 50 MB |

E `package_lists` padrão (sem projeto) para `r`, `python` e `node`, a definir com o admin antes
da fase de sessões.
