---
description: Registro do que foi entregue no repositório público (changelog).
---

# Entregas

> Toda entrega do [backlog](backlog/README.md) ganha uma linha aqui.
> O histórico anterior, com dados e infraestrutura reais, fica no repositório privado.

| Data | O que foi feito |
|------|-----------------|
| 2026-11-27 | Versão pública inicial: ETL Hevy + Strava + Obsidian → Postgres, views de análise, relatório semanal, degraus de carga, job agendado com health check, prompt do coach, dados de demonstração fictícios em `examples/`, ADRs e CI (testes + gitleaks). |
| 2026-12-04 | ADR 0006 proposto: servidor MCP somente leitura (visões, metodologia como recursos, prompt do coach), pronto para um gateway; ordem nova em `next-steps.md` e no backlog. |
| 2026-12-05 | ADR 0007 proposto: sem persona de coach; o MCP serve contexto (visões, regras e restrições como recursos). ADR 0006 parcialmente substituído; passos 4 e 7 de `next-steps.md` ajustados; `agents/coach.md` vira histórico. |
| 2026-12-05 | CLI única `treino` e pacote `src/treino_evolucao/` com `pyproject.toml`; testes em `tests/`; scripts da raiz viram invólucros finos (jobs sem mudança). Passos 1 e 2 de `next-steps.md`. |
| 2026-12-05 | Testes de banco no CI: quick start fictício (migrations, imports duas vezes, `verify`, relatórios) contra um Postgres de serviço, pela CLI e pelos scripts antigos. Passo 3 de `next-steps.md`. |
| 2026-12-05 | Servidor MCP só leitura (`treino mcp`, stdio, sem porta): ferramentas sobre as quatro visões com o papel `treino_mcp`, notas de metodologia como recursos por lista de permissão, sem prompt de coach nem perfil de saúde; notas fictícias em `examples/notes/`. Passo 4 de `next-steps.md`. |
| 2026-12-05 | Fase 2 na main com correções de revisão: `SELECT` por coluna no papel `treino_mcp` (sem `title`), escrita bloqueada por privilégio, deny list de notas no caminho resolvido de symlinks, `treino job` com cwd na raiz, `list_exercises` com `limit`, ADRs 0006/0007 aceitos e caminhos genéricos em `agents/coach.md`. |
| 2026-12-05 | Template de PR com seis seções e checagem de formato em CI (`pr-format.yml`): título `type: summary`, seções obrigatórias e sem linhas de atribuição. |
| 2026-12-05 | Eval “any chat with the MCP” (`eval/`): cenários YAML fictícios, números de referência calculados das fixtures, checadores (visões/recursos, sem invenção, restrições), agregação com portões duros/suaves, traces de teste, runner offline/`--live` opt-in, pytest no CI. Passo 7 de `next-steps.md`. |
| 2026-12-05 | Imagem Docker instala `.[mcp]` (não editável) com `TREINO_ROOT=/app`: `treino` e o SDK MCP entram na imagem; `python job.py sync|relatorio` continua pelos invólucros da raiz; `.dockerignore` sem `.env`/`data`/`eval`/`examples`; smoke no CI sem segredo. |
| 2026-12-06 | Eval ao vivo ([ADR 0008](adr/0008-live-eval-against-production.md)): cliente Claude Code headless, oráculo pelo MCP, cenários com datas e papéis resolvidos na hora, traces só fora de repositório git e placar só com aprovado ou reprovado. O `mcp.json` sai de `TREINO_EVAL_SERVER_CMD` e uma falha de transporte vira erro, não reprovação. A semana completa termina antes de hoje. Uma data repetida por extenso não conta como afirmação nova. Passo 7 de `next-steps.md`. |
| 2026-12-07 | Eval ao vivo: o cliente stdio passa o ambiente mínimo do `mcp` mais as variáveis do OpenSSH (`PROGRAMDATA` e as demais da lista), sem copiar credenciais, e o `mcp.json` repete esse `env`. Papéis de nota aceitam radicais genéricos em português e um mapa opcional `TREINO_EVAL_ROLES` fora de qualquer checkout git; várias notas de restrição contam como um papel só. [ADR 0008](adr/0008-live-eval-against-production.md). |
| 2026-12-07 | Eval: `--diagnose` explica uma rodada só com categorias e contagens, e `--rescore` repete os checkers sem modelo. [ADR 0008](adr/0008-live-eval-against-production.md). |
| 2026-12-07 | Eval: o checker de invenção volta a exigir medida da semana, nota lida, faixa com hífen e derivadas simples do oráculo. O trace guarda o texto do recurso, os campos resolvidos e o veredito do juiz. O juiz decide restrições. [ADR 0008](adr/0008-live-eval-against-production.md). |
| 2026-12-07 | Eval: as derivadas aceitas são só o contraste das duas semanas, a média por sessão, a soma dos músculos e a variação do primeiro ao último ponto da progressão. Um "dont skip" perto da frase não anula uma prescrição, e o placar do rescore pode ficar no repositório. [ADR 0008](adr/0008-live-eval-against-production.md). |
| 2026-12-07 | Eval: número devolvido na conversa, papel da nota e recusa comum deixam de reprovar à toa. Parte de data como número solto, campo revelado e prescrição contra restrição continuam reprovando. Um juiz sem PASS ou FAIL vira erro. [ADR 0008](adr/0008-live-eval-against-production.md). |
| 2026-12-07 | Eval: trecho citado que veio de recurso permitido não é mais "exposed by source"; o diagnose mostra como "motivo" um número que casa com campo de metadado devolvido na conversa. [ADR 0008](adr/0008-live-eval-against-production.md). || 2026-12-07 | Eval: juiz de restricoes com rubrica explicita (recusa que nomeia o levantamento e adaptacao passam; prescricao real e RPE acima do teto reprovam), prompt inclui nota de ciclo atual, camada de palavras-chave segue so dica, e modo --rejudge reavalia so o juiz sobre traces gravados (Claude Code headless, sem MCP), gravando em pasta nova. [ADR 0008](adr/0008-live-eval-against-production.md). |
| 2026-12-08 | Eval: juiz de restricoes agora reprova plano que contradiz a nota de ciclo atual e restricao ignorada; correcao do strip em lista em current_cycle_text; testes ficticios adicionados. [ADR 0008](adr/0008-live-eval-against-production.md). |
| 2026-12-08 | MCP: ferramenta training_constraints e instrucoes do servidor com restricoes/ciclo atuais embutidos (limite 4000 caracteres, truncamento), ADR 0009, cenarios offline e testes de bloqueio. [ADR 0009](adr/0009-training-constraints-and-instructions.md). |
| 2026-12-08 | MCP: papel de nota restrito para ciclo atual e restricao, compartilhado entre servidor e avaliador. [ADR 0009](adr/0009-training-constraints-and-instructions.md). |
| 2026-12-08 | Testes: nomes de nota reais substituidos por nomes ficticios em tests. [PR C](https://github.com/adayanecoutinho/training-tracker/pull/22). |
| 2026-12-08 | Eval: diagnose mostra regra apontada pelo juiz, com id sem digitos; juiz devolve rule_id; rejudge armazena o campo; teste de tool-only note. [PR #24](https://github.com/adayanecoutinho/training-tracker/pull/24). |
| 2026-12-08 | Eval: juiz devolve rule_id, violation_type e exercise_class; diagnose imprime os codigos; RUBRIC sem cauda duplicada. [PR #25](https://github.com/adayanecoutinho/training-tracker/pull/25). |
| 2026-12-08 | MCP: instrucoes e descricoes exigem training_constraints antes de prescrever ou planejar; texto embutido vira snapshot e ADR 0009 revisado. |
| 2026-12-08 | Eval: juiz de restricoes devolve cycle_aspect (lista fechada) para reprovacao de ciclo; detector fixo nao roda sob private override; diagnose lista ferramentas e papeis de nota em plan_within_cycle. |
