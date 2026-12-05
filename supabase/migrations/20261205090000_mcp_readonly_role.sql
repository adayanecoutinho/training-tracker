-- Papel só leitura do servidor MCP (ADR 0006): SELECT só nas colunas que as
-- ferramentas usam, nunca em texto livre (título de treino etc.). As visões
-- rodam com os privilégios do dono, então o papel não precisa (e não tem)
-- acesso às tabelas. Sem CREATE/TEMP/EXECUTE além do estritamente necessário:
-- mesmo com default_transaction_read_only desligado, INSERT/UPDATE/DELETE/
-- CREATE falham com InsufficientPrivilege. A senha não fica aqui:
-- `treino setup mcp-role` define a senha a partir de TREINO_MCP_PASSWORD,
-- fora do repositório. Sem senha, o papel não entra.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'treino_mcp') THEN
        CREATE ROLE treino_mcp LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

ALTER ROLE treino_mcp SET default_transaction_read_only = on;
ALTER ROLE treino_mcp SET statement_timeout = '10s';

REVOKE ALL ON SCHEMA public FROM treino_mcp;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM treino_mcp;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM treino_mcp;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM treino_mcp;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM treino_mcp;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM treino_mcp;

DO $$
BEGIN
    EXECUTE format(
        'REVOKE TEMPORARY ON DATABASE %I FROM treino_mcp',
        current_database()
    );
END
$$;

GRANT USAGE ON SCHEMA public TO treino_mcp;

-- Só as colunas que mcp_data.py seleciona (sem title, workout_id, etc.).
GRANT SELECT (date, source, duration_minutes, effective_sets, tonnage_kg, avg_rpe)
    ON public.v_session_summary TO treino_mcp;
GRANT SELECT (week_start, iso_week, muscle, effective_sets)
    ON public.v_weekly_volume_by_muscle TO treino_mcp;
GRANT SELECT (date, canonical_name, best_weight_kg, best_reps, best_e1rm,
              max_weight_kg, reps_at_max_weight)
    ON public.v_exercise_progression TO treino_mcp;
GRANT SELECT (week_start, sessions, sessions_20min, minutes, km)
    ON public.v_weekly_cardio TO treino_mcp;
