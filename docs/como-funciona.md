---
description: Como o projeto funciona hoje (fontes, scripts, banco, relatórios e regras de dados). Atualize a cada entrega do backlog.
---

# Como funciona hoje

> Estado atual do sistema, não o histórico de como chegou aqui. Itens futuros ficam em [backlog/](backlog/README.md).
> Como rodar cada comando: [README.md](../README.md). Visão geral e garantias: [ARCHITECTURE.md](../ARCHITECTURE.md).

## Visão geral

```
Hevy (musculação) ──dump.py / sync.py──┐
Strava (cardio) ────sync_strava.py─────┼──> Postgres ──report.py──> reports/relatorio-AAAA-MM-DD.md ──> coach (agents/coach.md)
Logs do Obsidian ───import_obsidian.py─┘        └──load_steps.py──> reports/cargas-*.md
```

- **Fonte única por tipo:** musculação vem do Hevy; cardio vem do Strava; logs manuais antigos vêm do Obsidian (somente leitura).
- **Banco:** qualquer Postgres 13+ apontado por `DATABASE_URL` (padrão: Supabase local na porta 58322). Configuração lida do `.env` por `env.py`.
- **Execução:** manual, ou agendada com `job.py` (ver abaixo). A imagem do `Dockerfile` roda os scripts como tarefas agendadas.

## Banco

O schema mora nas migrations em `supabase/migrations/` (SQL puro, fonte única; não copie o schema para cá).

| Objeto | Para que serve |
|---|---|
| `exercises` | catálogo de exercícios, com `canonical_name` (nome padronizado pt-BR) e músculos do template do Hevy |
| `exercise_hevy_templates` | todos os templates do Hevy que apontam para o mesmo exercício canônico |
| `workouts`, `sets` | treinos e séries; `source` = `hevy` ou `obsidian`; `deleted_at` para remoções do Hevy |
| `cardio_sessions` | atividades do Strava, sem mapa, coordenadas nem localização |
| `body_metrics`, `daily_checkins` | medidas e check-ins diários genéricos (sono, energia, notas); estrutura pronta, pouco usada |
| `mesocycles`, `mesocycle_weeks` | calendário de blocos de treino (estrutura pronta, ainda não preenchida) |
| `sync_state` | cursores dos syncs (`hevy_events_since`, `strava_last_start`) |
| `v_session_summary` | por treino: duração, séries efetivas, tonelagem, RPE médio |
| `v_weekly_volume_by_muscle` | séries por semana ISO e músculo (primário 1, secundário 0,5; aquecimento não conta) |
| `v_exercise_progression` | melhor série por exercício e treino (e1RM de Epley) |
| `v_weekly_cardio` | sessões, sessões ≥ 20 min, minutos e km por semana |

## Scripts

O código mora no pacote `src/treino_evolucao/` (`pyproject.toml`, Python 3.12+). Ponto de entrada único: `treino <subcomando>` (`pip install -e .`), com os subcomandos `check`, `dump`, `import-hevy`, `sync-hevy`, `import-obsidian`, `sync-strava`, `init-db`, `aliases generate|apply`, `verify`, `report`, `load-steps`, `setup strava` e `job sync|relatorio`. Erros saem com código 1 e uma linha em stderr (`--debug` mostra o traceback); uso inválido, código 2. Os scripts da raiz com os nomes abaixo continuam funcionando, como invólucros finos do mesmo módulo; `job.py` ainda chama esses scripts, então os agendamentos não mudam. A raiz do projeto (`.env`, `data/`, `reports/`, `examples/`, `supabase/`) é a pasta do checkout, ou `TREINO_ROOT`.

**Coleta**
- `check.py`: testa a API do Hevy sem gravar nada.
- `dump.py`: baixa todo o histórico do Hevy e os `exercise_templates` para `data/raw/`.
- `import_hevy.py`: importa o backup JSON no banco (transacional, idempotente). Preserva RIR e notas vindos do Obsidian ao reimportar.
- `sync.py`: incremental por `/v1/workouts/events`; trata `updated` (substitui as séries) e `deleted` (preenche `deleted_at`). Sem cursor, faz o import completo.
- `strava_auth.py` (uma vez) e `sync_strava.py`: cardio incremental. **Ignora cópias do Hevy** (`WeightTraining` ou descrição "Registrado com hevyapp.com"). Respeita limites e renova o token sozinho.
- `import_obsidian.py` + `obsidian_parser.py`: lê os logs `treinos-<mês>-2026.md` (pasta em `OBSIDIAN_LOGS_DIR`, padrão `examples/obsidian`). Em data que já tem treino do Hevy, enriquece em vez de duplicar. Gera `reports/importacao-obsidian.md`.

**Nomes de exercício**
- `generate_aliases.py` gera `exercise_aliases.csv`; `canonical_aliases.py` tem as equivalências óbvias e **tem prioridade sobre o CSV**; `apply_aliases.py` aplica e une exercícios com o mesmo nome canônico. Nomes incertos ficam sem correspondência até revisão humana.

**Relatórios** (descritivos, sem recomendações)
- `report.py --weeks N | --since AAAA-MM-DD | --all`: sessões, volume semanal por músculo (com as datas), progressão dos 10 exercícios mais frequentes, falhas e RPE ≥ 9,5, variações de carga acima de 50%, semanas sem treino e cardio.
- `load_steps.py`: degraus de carga já usados por exercício (`cargas-por-exercicio.md` e histórico completo), sinalizando pesos usados uma vez só e possíveis trocas de máquina/escala.
- **Histórico comparável:** `history_config.py` lê `TRAINING_HISTORY_START` (padrão fictício `2026-01-05`). `report.py` sem argumentos começa nesse corte; `--weeks` respeita o mesmo limite, `--since` permite outro recorte explícito e `--all` inclui tudo.
- `verify.py`: confere amostras de `v_session_summary` contra o JSON do backup e recalcula toda a `v_weekly_volume_by_muscle` em Python.

**Tarefas agendadas**
- `job.py sync | relatorio` (e `treino job …`): executa a tarefa e avisa um serviço de health check compatível com Healthchecks.io (`/start`, sucesso ou `/fail`). `sync` = `sync.py` + `sync_strava.py`; `relatorio` = `report.py --weeks 8` + `load_steps.py`. Os passos rodam com cwd na raiz do projeto (`ROOT`), então `treino job` funciona fora do checkout; `python job.py sync` na raiz continua igual. A URL de ping vem das variáveis `HEALTHCHECK_URL_SYNC` e `HEALTHCHECK_URL_RELATORIO`, nunca é impressa e a saída da tarefa não vai no aviso. Falha ao avisar não derruba a tarefa.

**Hook de pre-commit** (`.githooks/pre-commit`, ativo com `git config core.hooksPath .githooks`): bloqueia commit que mexe em `.py` da raiz ou de `src/`, migrations, `requirements.txt` ou `pyproject.toml` sem `docs/como-funciona.md` e `docs/entregas.md` juntos. Pular uma vez: `SKIP_DOCS_CHECK=1 git commit`.

**Imagem** (`Dockerfile`): Python 3.14, `pip install ".[mcp]"` (não editável) com `TREINO_ROOT=/app`, sem porta, usuário sem privilégio; o processo principal só mantém o container vivo. Sem `ENTRYPOINT`, para `docker exec … treino mcp` e as Scheduled Tasks (`python job.py …` ou, depois, `treino job …`) continuarem iguais. Os invólucros da raiz ficam no `WORKDIR` porque `job.py` ainda chama `sync.py` / `report.py` etc. por subprocess. O `.dockerignore` deixa de fora `.env`, `data/`, `eval/`, `examples/`, testes e docs. O healthcheck confere `psycopg`, `mcp` e os módulos da raiz, sem testar o banco. O `strava_tokens.json` é gravado com permissão 600. `init_db.py` aplica as migrations num Postgres sem Supabase.

**Agente coach** (`agents/coach.md`): histórico, sem uso ([ADR 0007](adr/0007-no-coach-prompt.md)). Era o prompt de um bot externo, que foi descontinuado; o servidor MCP não terá persona, só contexto.

**Servidor MCP** (`treino mcp`, extra `[mcp]`): servidor só leitura com o SDK oficial, só por stdio (o cliente abre por SSH; nenhuma porta). Ferramentas `session_summary`, `weekly_volume_by_muscle`, `exercise_progression`, `weekly_cardio`, `list_exercises` (com `limit`), `training_constraints` e `cycle_state`, sobre as cinco visões e as notas de metodologia permitidas, com colunas fixas (números, datas, nomes canônicos de exercício, estados e o `routine_id` opaco do Hevy, só para o cálculo interno; nada de título de treino, notas de sessão ou texto livre). `training_constraints` devolve as notas de restrição e do ciclo atual, cada uma com `uri`, `updated` e `text`, e deve ser lida antes de prescrever, planejar ou ajustar carga ou RPE; também devolve `cycle_state`, o mesmo objeto da ferramenta, e uma falha do banco vira `status: unavailable` nesse campo sem derrubar as notas. **Estado do ciclo** ([ADR 0010](adr/0010-computed-cycle-state.md)): `cycle_state` lê `v_session_routine` (migration `20261208120000`: data local, ordem no dia, fonte e `routine_id`) desde `ciclo_inicio` até hoje em São Paulo e cruza cada `routine_id` com o bloco de front matter plano da nota do ciclo (`ciclo_inicio`, `ciclo_semanas`, `fila_alternada`, `extras_na_semana`, `semana_conta_com`, `rotina_<letra>`). Devolve a última ficha, a próxima, a ficha devida da fila, a semana do mesociclo (1 + semanas anteriores que tiveram todas as fichas de `semana_conta_com`), as fichas da semana atual e `unclassified_sessions`; nunca os ids. Bloco ausente vira `not_configured` e bloco inválido vira `invalid_block` com o nome da chave, sem abrir o banco. As chaves do bloco são removidas da nota do ciclo antes de ela ser servida (ferramenta, recurso e instruções). Para próxima ficha e semana do mesociclo vale o estado; para o resto, a nota. O "hoje" do servidor, inclusive o recorte padrão de `weeks`, é a data de São Paulo. As instruções do servidor também embutem o texto dessas notas, até `INSTRUCTIONS_CONSTRAINTS_LIMIT` (4000 caracteres) com marcador de truncamento. Cada resposta diz a visão, as unidades, a fonte e `data_through`. Conecta com `TREINO_MCP_DATABASE_URL`, do papel `treino_mcp` criado pela migration `20261205090000_mcp_readonly_role.sql` (`SELECT` só nas colunas usadas, sem `CREATE`/`TEMP`/escrita nas tabelas mesmo com `default_transaction_read_only` desligado); `treino setup mcp-role` define a senha a partir de `TREINO_MCP_PASSWORD`. As notas de metodologia viram recursos por lista de permissão: `TREINO_NOTES_DIR` (padrão `examples/notes`, fictícias) e `TREINO_NOTES_ALLOW` estreito no deploy (padrão `rules/*.md,current-cycle.md`); a lista de bloqueio (arquivo, inbox, logs, termos de saúde em pt/en, e symlinks cujo alvo resolvido caia aí) é só uma segunda camada. Sem prompt, sem persona e sem ferramenta de perfil de saúde. Nada de URL, argumento ou conteúdo nos logs.

**Eval MCP** (`eval/`, extra `[eval]`, [ADR 0008](adr/0008-live-eval-against-production.md)): avalia um chat qualquer ligado ao `treino mcp` (ADR 0007), sem persona de coach. O offline usa `eval/scenarios.yaml` e números calculados de `examples/hevy/workouts.json` por `eval/reference.py`; checadores de ferramentas/visões/recursos, invenção e restrições; portões duros (zero violações / zero invenções) e suaves (≥90% ferramentas, ≥95% números). `python -m eval` reavalia `eval/fixtures/traces/pass_*.json` sem chave. O ao vivo (`--live`, `TREINO_EVAL_ALLOW_LIVE=1`, fora do CI) lê os números no próprio MCP (`TREINO_EVAL_SERVER_CMD`, padrão `treino mcp`), resolve datas e papéis de nota na hora (`eval/scenarios-live.yaml`) e grava traces só em `TREINO_EVAL_OUT`, fora de qualquer checkout git. `--client claude-code` chama o Claude Code headless; o `mcp.json` é gerado em `TREINO_EVAL_OUT` a partir de `TREINO_EVAL_SERVER_CMD`. `--client anthropic` segue na API. O `--scorecard` traz só aprovado ou reprovado. O processo do oráculo recebe o ambiente mínimo do cliente stdio do `mcp` e, quando existem no processo pai, `PROGRAMDATA`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `SystemRoot`, `SSH_AUTH_SOCK` e `PATH`; o `mcp.json` grava esse mesmo objeto em `env` (o Claude Code aceita o campo; um spawn com allowlist precisa dele para o OpenSSH). O restante do ambiente, inclusive `TREINO_MCP_DATABASE_URL` e `ANTHROPIC_API_KEY`, não é copiado. O papel da nota é o do mapa opcional `TREINO_EVAL_ROLES` (JSON fora de qualquer checkout git; pode ficar em `TREINO_EVAL_OUT`; a primeira chave que casar ganha) ou, sem mapa, um token depois de decodificar `%20` e acentos: `restric`, ou `teto` junto de `rpe`, é restrição; `ciclo atual`, `ciclo-atual`, `ciclo_atual` ou um segmento `ciclo` é o ciclo atual. Várias notas de restrição são o mesmo papel: o critério de nota passa se qualquer uma foi lida, e o juiz recebe o texto de cada uma. Qualquer papel esperado casa do mesmo jeito, pelo mapa ou pelos tokens genéricos; uma palavra do tópico no URI não é exigida. O checker de invenção aceita os números do oráculo, os campos de medida de qualquer linha devolvida na conversa (mesmo fora da semana do cenário), `row_count`, `limit`, `weeks`, os números escritos nas `units` e só estas derivadas: a diferença e a variação percentual entre as duas semanas, a média por sessão, o total da semana somando os músculos e a variação do primeiro ao último ponto da progressão. A diferença entre outro par de linhas não entra. Parte de data só conta como data: ano, mês ou dia usados como número solto continuam reprovando. Uma data devolvida na conversa e repetida por inteiro em outra forma (`7 de dezembro`, `dez 2030`, `dezembro de 2030`, `2030-12`, `07-12`, uma faixa de dias, o ano sozinho, hífen não separável, data seguida de hora) é data e não número; se não casa com nenhum dia conhecido, ou vem com unidade, os números continuam checados. Dia conhecido é o da pergunta, da semana do cenário, de resultado de ferramenta, de nota lida e o dia da execução (o Claude Code põe a data de hoje no prompt). Uma data escrita num recurso lido na conversa, inclusive numa nota devolvida por `training_constraints`, não é afirmação nova. No cenário de restrição, números de prescrição (séries, repetições, RPE alvo, descanso, semanas) são aceitos; kg, datas, sessões e histórico precisam de nota lida ou de medida devolvida por ferramenta (contagem de linhas e limite não contam); um número colado a séries, repetições, RPE alvo, descanso ou semanas é prescrição, e um número com kg nunca é. A hora e o fuso de um carimbo de data devolvido não são fonte para número nenhum. Um número que casa só com uma parte de data devolvida na conversa mostra-se como "motivo" (`date part of metadata field …`) no diagnose; checker e diagnose usam a mesma lista de dias e o mesmo texto, então uma repetição só com linhas "info" passa, e um trecho citado que veio de recurso permitido não é "exposed by source". Número de nota só entra do texto que o modelo leu. Uma recusa de campo não exposto aceita as formas comuns em português e inglês; revelar o campo continua reprovando. Um juiz de restrição que não responde PASS ou FAIL vira erro naquela repetição, e uma prescrição positiva continua reprovando. A faixa com hífen volta a ser checada; `8/10` continua fração. O trace guarda o texto de cada recurso lido, os campos resolvidos do cenário e o veredito do juiz. O oráculo chama `cycle_state` quando o servidor a lista e grava o estado nos traces de cenários com o ciclo atual; o juiz recebe esse estado antes da nota, e a rubrica diz que ele vence para próxima ficha e semana. O `--rejudge` usa o estado gravado; trace antigo sem ele é julgado só com a nota e o diagnose marca `cycle_state ausente`. O estado não vai ao placar nem ao diagnose. Três cenários offline fixam isso: estado `ok`, `not_configured` (a resposta diz que não sabe a próxima ficha) e prosa divergente do estado. O juiz decide restrições; a camada de palavras-chave é dica e não reprova sozinha quando o juiz aprova. `python -m eval --diagnose <pasta>` explica uma rodada só com categorias e contagens, sem dígito; `--rescore` usa os campos gravados; num trace sem o conjunto de restrições gravado (`private_override`), um juiz sem veredito mantém o erro guardado, porque o detector de palavras-chave público julgaria a resposta contra restrições erradas; `--rejudge <pasta> --out <pasta-nova>` chama de novo só o juiz (Claude Code headless, sem MCP) sobre respostas e notas já gravadas, exige `TREINO_EVAL_ALLOW_LIVE=1`, recusa pasta em git e escreve traces novos sem sobrescrever os originais. Os três recusam a pasta de traces dentro de um git. O placar pode ser gravado no repositório, porque não tem dígitos, e um placar malformado para com uma mensagem fixa. Testes em `tests/test_eval_checkers.py`, `tests/test_eval_diagnose.py` e `tests/test_eval_live.py`, com servidor MCP e `claude` falsos, sem API e sem produção.

**Testes e CI** (`.github/workflows/ci.yml`): `pytest tests` (unidade + eval) sem rede e sem banco; `tests/test_database.py` roda o quick start fictício (migrations, imports duas vezes com as mesmas contagens, `verify`, relatórios) num banco criado e apagado pelo teste, confere os privilégios do papel `treino_mcp` e chama todas as ferramentas do MCP por stdio, só com `TREINO_TEST_DATABASE_URL` definida; no CI, contra um Postgres de serviço, seguido dos mesmos passos com os nomes antigos dos scripts; scoring offline do eval; build da imagem Docker com smoke de `treino --help`, `treino job --help`, `python job.py` (uso, código 2) e `import mcp`, sem segredo; e o gitleaks no histórico inteiro.

**Apoio:** `env.py`, `db.py`, `hevy.py`, `strava_client.py`, testes em `tests/test_*.py`. `migrate_to_supabase.py` copia dados entre dois Postgres locais.

## Regras de dados que o código assume

- Imports e syncs são idempotentes (upsert por chave natural): rodar duas vezes não muda contagens.
- Segredos só no `.env` e em `data/strava_tokens.json`, fora do git; nada disso é impresso.
- **Halteres:** `16 (2×8)` no Obsidian é registrado como 8 kg por haltere, com o texto original na nota da série.
- Regras de treino não ficam no código: moram nas notas de metodologia. Campos metodológicos ficam marcados com `TODO(metodologia)`.

## Limitações conhecidas

Riscos de modelagem (pareamento Obsidian × Hevy por posição, notas do Obsidian na descrição do Hevy, sessões duplicadas se o Hevy chegar depois): ver [backlog](backlog/README.md).
