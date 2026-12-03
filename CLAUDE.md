# serverScripts.API

FastAPI + Postgres. É a `scripts-api` da plataforma serverScripts v3 (o plano geral mora no
repositório serverScripts.INFRA, em `docs/plano/`). Aqui ficam projetos, arquivos, sessões de IDE, horários,
tranca, inatividade, prioridades, reservas, lotes de IA e auditoria.

Regras gerais (autonomia, commits, testes, comentários) vivem em `~/.claude/`. Aqui só o que é
regra **deste** repositório.

## Regras que não se negociam

- **Nenhuma rota devolve conteúdo de arquivo.** O `storage-gateway` nem tem essa operação; a API
  também não cria atalho. Pré-visualização e download não existem por decisão do produto.
- **Rotas de admin só devolvem metadados.** Nada de nome de arquivo, caminho ou conteúdo nos
  esquemas de `/v1/admin/*`. Há teste que falha se um campo assim aparecer.
- **Auditoria e logs não guardam nomes de arquivo.** Caminhos viram `sha256` do caminho
  (`path_hash`) mais tamanho. Nomes de arquivo podem ser sigilosos.
- **Projetos não têm dono.** Todo membro tem o mesmo poder; ser membro é estar em
  `project_members`, nunca um grupo do token. O authentik tem só o grupo de acesso
  (`serverscripts:user`) e os grupos-espelho `exec-proj-<slug>`, que só a API escreve. Só o admin
  encerra a sessão de outra pessoa.
- **Uma sessão por projeto.** A garantia é a *exclusion constraint* do banco, não um `if` no
  código.
- **Toda chamada ao Slurm é feita como a pessoa da requisição** (JWT do Slurm gerado por chamada).
  O token de operador só em rotas de admin e nos processos de fundo.

## Arquitetura

Camadas como na trem.API: `api` (rotas, esquemas de entrada e saída) → `services` (regras) →
`repositories` (banco) e `integrations` (clientes dos serviços externos), ligados por `Depends`.
Rota não fala com banco nem com cliente externo direto. Detalhes em `docs/ARQUITETURA.md`.

## Testes

`pytest` com Postgres real (`TEST_DATABASE_URL`). Integrações externas usam os dublês de
`tests/fakes/`; nenhum teste chama serviço real. Teste que pula por falta de
`TEST_DATABASE_URL` não conta como verde.
