-- ADR 0015, decisão 6: os papéis só leitura não criam tabela temporária. O
-- Postgres dá TEMPORARY a PUBLIC em todo banco novo, então o REVOKE por papel
-- das migrations 20261205090000 (treino_mcp) e 20261214120000 (treino_painel)
-- não bastava. Vale para o banco inteiro: nenhum papel sem superusuário fica
-- com TEMP por PUBLIC. O dono do banco e os superusuários continuam podendo;
-- o papel que aplica a migration (o mesmo DATABASE_URL de administração que
-- roda o sync e o migrate_to_supabase.py, que usa tabela temporária) recebe
-- TEMPORARY explicitamente, para não depender de ser dono ou superusuário.
DO $$
BEGIN
    EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT TEMPORARY ON DATABASE %I TO %I', current_database(), current_user);
END
$$;
