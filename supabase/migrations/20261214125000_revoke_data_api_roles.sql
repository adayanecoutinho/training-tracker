-- Nenhum dado de treino pela API de dados do Supabase. No Supabase, os
-- default privileges do schema public dão ALL a anon, authenticated e
-- service_role em toda tabela e visão que o postgres cria, e o PostgREST expõe
-- o schema public. As visões rodam com os direitos do dono, então RLS nas
-- tabelas não as protegeria. Este projeto não usa a API de dados: lê o banco
-- só pelo psycopg, com os papéis treino_mcp e treino_painel. Revoga tudo o que
-- esses três papéis têm hoje no schema public (tabelas, visões, sequências e
-- funções) e tira os default privileges do papel que aplica a migration, para
-- que nenhuma visão nova volte a ficar exposta. Num Postgres sem esses papéis
-- (CI, Docker puro), não faz nada.
DO $$
DECLARE
    api_role text;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM %I', api_role);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public '
                           'REVOKE ALL ON TABLES FROM %I', api_role);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public '
                           'REVOKE ALL ON SEQUENCES FROM %I', api_role);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public '
                           'REVOKE ALL ON FUNCTIONS FROM %I', api_role);
        END IF;
    END LOOP;
END
$$;
