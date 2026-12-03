# serverScripts.API

API da plataforma **serverScripts v3**: o serviço `scripts-api`, que concentra as regras de negócio
de **projetos**, **arquivos** e **sessões de IDE** na fila do servidor.

Quem usa a plataforma escreve scripts em R, Python ou JavaScript, mas não opera servidores. Pela
plataforma, a pessoa guarda os arquivos do projeto e pede um computador do servidor com um IDE
aberto sobre eles (RStudio, JupyterLab ou VS Code), pelo tempo e com o tamanho de que precisa. A
API decide quem pode o quê, conversa com o Slurm, o JupyterHub e o `storage-gateway`, e nunca
devolve o conteúdo de um arquivo.

> **Status:** proposta de arquitetura, sem código. O desenvolvimento começa pela fase 0 do
> [roteiro](docs/ROADMAP.md).

## Onde este repositório se encaixa

| Repositório | Papel |
|---|---|
| serverScripts.INFRA | a plataforma: VM, Compose, Slurm, JupyterHub, imagens dos IDEs, `storage-gateway`, camada de saída. O plano geral está em `docs/plano/ARQUITETURA.md` |
| **serverScripts.API** (este) | a `scripts-api`: FastAPI + Postgres, publicada como imagem e subida pelo Compose do serverScripts.INFRA |
| serverScripts.FRONT | o portal, como micro-frontend carregado pelo trem.FRONT |
| trem.AUTH | o authentik: login, MFA, pessoas, grupos dos projetos |

## Documentação

| Documento | Conteúdo |
|---|---|
| [docs/ARQUITETURA.md](docs/ARQUITETURA.md) | camadas, módulos, processos, autenticação, máquina de estados da sessão, algoritmos (períodos livres, inatividade, tranca), configuração, segurança, observabilidade, testes e CI |
| [docs/API.md](docs/API.md) | contrato HTTP: recursos, exemplos de pedido e resposta, erros, eventos ao vivo (SSE), endpoints internos |
| [docs/DADOS.md](docs/DADOS.md) | esquema do Postgres, restrições e índices |
| [docs/INTEGRACOES.md](docs/INTEGRACOES.md) | um cliente por serviço externo: o que chamamos, como autentica, como é testado |
| [docs/ROADMAP.md](docs/ROADMAP.md) | ordem de desenvolvimento, PR por PR, com critérios de aceite e dependências da plataforma |

## Pilha prevista

Python 3.14 · FastAPI · Pydantic 2 · SQLAlchemy 2 (async) + asyncpg · Alembic · PyJWT (tokens do
authentik) · httpx · pytest com Postgres real · ruff · imagem Docker publicada no GHCR.

É a mesma base da trem.API, para quem já mantém uma manter a outra sem reaprender.

## Desenvolvimento

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
docker compose -f compose.dev.yml up -d db          # Postgres local em 127.0.0.1:5433
alembic upgrade head                                  # esquema e limites iniciais (DATABASE_URL)
uvicorn app.main:app --reload --port 8010             # API
ruff check . && ruff format --check .                 # lint
docker compose -f compose.dev.yml exec db createdb -U scripts scripts_test   # uma vez
TEST_DATABASE_URL=postgresql+asyncpg://scripts:dev@localhost:5433/scripts_test pytest   # suíte completa
```

Os testes de migração descem o banco de teste até o zero: `TEST_DATABASE_URL` nunca aponta para o
banco de desenvolvimento.

A imagem de produção também sobe localmente: `docker compose -f compose.dev.yml --profile api up -d --build`
(API em `127.0.0.1:8010`).

Tarefas periódicas: `python -m app.worker` (`reconcile_projects`, armazenamento, retenção, sessões). Chega num próximo PR: `.env.example`.

Em desenvolvimento, Slurm, JupyterHub, `storage-gateway`, OpenBao e authentik são **dublês**
(`tests/fakes/`), ligados por `INTEGRATIONS_MODE=fake`. A integração com os serviços reais é
testada no CI do serverScripts.INFRA, que sobe a plataforma inteira.
