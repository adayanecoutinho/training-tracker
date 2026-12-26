-- Papel limitado dos syncs e do relatório semanal (ADR 0017). Substitui o papel de
-- administração na DATABASE_URL das tarefas agendadas: lê e grava só as tabelas do
-- sync e lê só as três visões do relatório. O painel continua com treino_painel.
--
-- Diferenças para o treino_painel: sem default_transaction_read_only, porque grava;
-- statement_timeout de 60s; e sem idle_in_transaction_session_timeout, porque sync.py
-- mantém a transação aberta enquanto baixa os eventos do Hevy.
--
-- O que fica de fora de propósito:
--   * canonical_name no UPDATE de exercises: só `treino aliases apply` muda (ADR 0003);
--   * DELETE em tudo que não é sets: o sync remove treino com deleted_at (ADR 0002);
--   * body_metrics: só a importação do backup grava ali, quando ele tem medições. A
--     primeira carga e os imports rodam com o papel de administração.
-- As chaves são uuid ou naturais: nenhuma sequência a conceder.
--
-- A senha é definida fora do repositório por `treino setup sync-role`. Sem senha, o
-- papel não entra.
--
-- Aplicada à mão, com o papel de administração. Antes, confira que treino_sync não
-- existe: a migration não tira atributos nem filiação de um papel antigo.
--
-- Rollback, neste banco e com um superusuário (só CREATEROLE não basta para o DROP
-- OWNED BY), depois de devolver a DATABASE_URL das tarefas ao papel anterior:
--   DROP OWNED BY treino_sync;
--   DROP ROLE treino_sync;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'treino_sync') THEN
        CREATE ROLE treino_sync LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

ALTER ROLE treino_sync SET statement_timeout = '60s';

REVOKE ALL ON SCHEMA public FROM treino_sync;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM treino_sync;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM treino_sync;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM treino_sync;

-- A 20261214130000 já tirou o TEMPORARY de PUBLIC. O REVOKE explícito cobre o caso em
-- que o papel, que é do servidor inteiro, já existia quando ela rodou neste banco: ela
-- devolve TEMP a todo papel que o tinha.
DO $$
BEGIN
    EXECUTE format(
        'REVOKE TEMPORARY ON DATABASE %I FROM treino_sync',
        current_database()
    );
END
$$;

GRANT USAGE ON SCHEMA public TO treino_sync;

GRANT SELECT, INSERT ON public.exercises TO treino_sync;
GRANT UPDATE (name, primary_muscle, secondary_muscles, equipment)
    ON public.exercises TO treino_sync;
GRANT SELECT, INSERT, UPDATE ON public.exercise_hevy_templates TO treino_sync;
GRANT SELECT, INSERT, UPDATE ON public.workouts TO treino_sync;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.sets TO treino_sync;
GRANT SELECT, INSERT, UPDATE ON public.cardio_sessions TO treino_sync;
GRANT SELECT, INSERT, UPDATE ON public.sync_state TO treino_sync;

-- Visões que report.py lê.
GRANT SELECT ON public.v_session_summary TO treino_sync;
GRANT SELECT ON public.v_weekly_cardio TO treino_sync;
GRANT SELECT ON public.v_exercise_progression TO treino_sync;
