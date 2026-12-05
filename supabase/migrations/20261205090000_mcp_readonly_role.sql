-- Papel só leitura do servidor MCP (ADR 0006): SELECT nas quatro visões e nada mais.
-- As visões rodam com os privilégios do dono, então o papel não precisa (e não tem)
-- acesso às tabelas. A senha não fica aqui: `treino setup mcp-role` define a senha
-- a partir de TREINO_MCP_PASSWORD, fora do repositório. Sem senha, o papel não entra.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'treino_mcp') THEN
        CREATE ROLE treino_mcp LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

ALTER ROLE treino_mcp SET default_transaction_read_only = on;
ALTER ROLE treino_mcp SET statement_timeout = '10s';

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM treino_mcp;
GRANT USAGE ON SCHEMA public TO treino_mcp;
GRANT SELECT ON public.v_session_summary, public.v_weekly_volume_by_muscle,
    public.v_exercise_progression, public.v_weekly_cardio TO treino_mcp;
