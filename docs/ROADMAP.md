# serverScripts.API: roteiro de desenvolvimento

Cada item é um PR para `develop`, com testes. A coluna **Depende da plataforma** diz o que precisa
existir no serverScripts.INFRA para testar com o serviço real; até lá, o dublê basta.

As fases da plataforma estão em `serverScripts.INFRA/docs/plano/ARQUITETURA.md`, seção 11. A API é a fase 4
de lá, mas pode começar antes, porque roda com dublês.

---

## Fase 0: esqueleto

| PR | Entrega | Aceite |
|---|---|---|
| 0.1 | estrutura de diretórios, `pyproject`/`requirements`, ruff, `app.main` com `/healthz`, Dockerfile, `compose.dev.yml` com Postgres | `docker build` passa; `/healthz` responde |
| 0.2 | CI: ruff + pytest com Postgres de serviço; build e push no GHCR em `main` | PR de teste verde |
| 0.3 | config (pydantic-settings), logs JSON sem corpo, `request_id`, problem+json | testes de erro e de log sem caminho |
| 0.4 | Alembic + migração inicial (`people`, `projects`, `project_members`, `admin_settings`, `audit_events`, `events_outbox`) e seed de limites | `alembic upgrade head` limpo; papel `scripts_app` sem `UPDATE` em `audit_events` |

## Fase 1: identidade e projetos

| PR | Entrega | Depende da plataforma | Aceite |
|---|---|---|---|
| 1.1 | validação de tokens do authentik (JWKS), `Principal`, `require_member`, `require_admin` com MFA | provedor OIDC no authentik | `/v1/me`; não membro recebe `404` |
| 1.2 | `sync_members` (worker) e `GET /v1/projects/*` | token de API do authentik | membros refletem o grupo |
| 1.3 | auditoria (serviço único, sem nomes de arquivo) | — | testes de `tests/security/` iniciais |

## Fase 2: arquivos

| PR | Entrega | Depende da plataforma | Aceite |
|---|---|---|---|
| 2.1 | cliente do `storage-gateway` + dublê; listar, criar pasta, renomear, mover, apagar | `storage-gateway` (fase 4 da plataforma) | acesso cruzado devolve `404` |
| 2.2 | servidor tus (criar, retomar, enviar parte, desistir), cota, `sha256` | idem | envio de 1 GB com queda no meio retoma |
| 2.3 | regra "durante a sessão de outra pessoa" (`project_in_use`) | — | teste com sessão ativa falsa |

## Fase 3: sessões "assim que possível"

| PR | Entrega | Depende da plataforma | Aceite |
|---|---|---|---|
| 3.1 | `domain/session_state.py` + tabela `sessions` com a *exclusion constraint* | — | pedidos simultâneos no mesmo projeto: só um passa |
| 3.2 | cliente do Slurm (JWT, submit, get, cancel, list) + dublê + teste de contrato | `slurmrestd` (fase 1) | — |
| 3.3 | cliente do JupyterHub + dublê; `POST /v1/sessions` (asap), progresso, encerrar | JupyterHub + batchspawner (fase 2) | sessão vai de `queued` a `ready` no dublê |
| 3.4 | worker: `reconcile_jobs`, rota `/internal/slurm/events` com HMAC | ganchos no `slurm.conf` | estado converge mesmo sem os ganchos |
| 3.5 | preparação de pacotes (`package_lists`, job de `prep`, falha parcial) | partição `prep` + `pkg-proxy` (fase 3) | sessão abre com a lista de falhas |

## Fase 4: horário garantido

| PR | Entrega | Aceite |
|---|---|---|
| 4.1 | `domain/availability.py` (puro) + `GET /v1/sessions/availability` | tabela de casos: reservas, folga, tranca, blocos de 30 min |
| 4.2 | agendar com reserva do Slurm (transação + lock + rollback), cancelar | período tomado entre consulta e confirmação → `409 slot_taken` |
| 4.3 | `start_preparations` 30 min antes; limites semanais e de antecedência | sessão marcada começa no horário com a fila cheia (CI do serverScripts.INFRA) |
| 4.4 | `watch_estimates` + e-mail de previsão adiantada | adiantamento ≥ 30 min gera um e-mail, não vários |

## Fase 5: vida da sessão

| PR | Entrega | Aceite |
|---|---|---|
| 5.1 | estender, redimensionar na fila, avisos de 30 e 5 min | estender colidindo com reserva → `409 cannot_extend` |
| 5.2 | inatividade (`sstat` ou agente, `last_activity`), aviso aos 20, fim aos 30 | script rodando com aba fechada não é encerrado |
| 5.3 | uso real ao fim (`slurmdbd`) e `oversized` no histórico | — |
| 5.4 | SSE: `/v1/events`, `events_outbox`, LISTEN/NOTIFY, heartbeat, reenvio | reconexão com `Last-Event-ID` não perde eventos |
| 5.5 | e-mails (modelos da seção 7 de INTEGRACOES.md) | nenhum e-mail com nome de arquivo |

## Fase 6: admin

| PR | Entrega | Aceite |
|---|---|---|
| 6.1 | servidor, fila completa, pausar/liberar, encerrar e estender qualquer sessão, mudar classe | teste que percorre os esquemas de `/v1/admin/*` e não acha campo de arquivo |
| 6.2 | configurações, classes, janela da IA (reserva recorrente) | — |
| 6.3 | projetos: cota, classe alta com data, estender retenção, encerrar | — |
| 6.4 | listas padrão de pacotes, imagens, internet por projeto (`internet_access`, auditado) | só o admin muda |
| 6.5 | auditoria e saída (`/internal/egress/events`, alerta de volume) | alerta acima de 50 MB/dia |

## Fase 7: ciclo de vida do projeto

| PR | Entrega | Depende da plataforma | Aceite |
|---|---|---|---|
| 7.1 | cliente do OpenBao; chave na criação, entrega ao gateway e ao prólogo | OpenBao | — |
| 7.2 | encerrar projeto (membro e admin), com `destroy` e chave destruída | — | projeto com sessão agendada recusa |
| 7.3 | retenção: aviso de 7 dias e encerramento automático | — | relógio injetado avança 30 dias |
| 7.4 | repositórios vinculados (`git-gateway`) | `git-gateway` (fase 3) | push para repositório não vinculado bloqueado no CI do serverScripts.INFRA |

## Fase 8: serviços externos e IA

| PR | Entrega | Aceite |
|---|---|---|
| 8.1 | `clients`, tokens de *client credentials*, `POST /v1/reservations` com validações | reserva some dos períodos livres |
| 8.2 | `POST /v1/llm/batches`, acompanhamento, preempção e retomada | lote interrompido retoma pelos itens pendentes |
| 8.3 | webhooks assinados | — |

---

## Primeiros passos amanhã

1. Criar o repositório `serverScripts.API` no GitHub (privado) e subir a branch de documentação.
2. Criar `main` e `develop` (ver a mensagem do PR de documentação) e abrir o PR.
3. Começar o PR 0.1.
