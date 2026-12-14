-- ADR 0015, decisão 6: treino_mcp e treino_painel não criam tabela temporária.
-- O Postgres dá TEMPORARY a PUBLIC em todo banco, então o REVOKE por papel das
-- migrations 20261205090000 e 20261214120000 não bastava. Para tirar o TEMP só
-- desses dois sem mudar mais nada, a migration guarda todo papel não
-- superusuário que tem TEMP agora (por PUBLIC ou direto; os papéis de serviço
-- do Supabase inclusive), tira TEMPORARY de PUBLIC e devolve o privilégio a
-- cada um deles, menos aos dois papéis só leitura. Papéis criados depois não
-- ganham TEMP por PUBLIC. Só migrate_to_supabase.py usa tabela temporária, e
-- ele roda com o papel de administração, que está na lista.
-- Rollback: GRANT TEMPORARY ON DATABASE <banco> TO PUBLIC;
DO $$
DECLARE
    db text := current_database();
    keep text[];
    role_name text;
BEGIN
    SELECT coalesce(array_agg(rolname ORDER BY rolname), '{}') INTO keep
    FROM pg_roles
    WHERE NOT rolsuper
      AND rolname NOT LIKE 'pg\_%'
      AND rolname NOT IN ('treino_mcp', 'treino_painel')
      AND has_database_privilege(oid, db, 'TEMPORARY');

    EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', db);
    EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM treino_mcp, treino_painel', db);
    FOREACH role_name IN ARRAY keep LOOP
        EXECUTE format('GRANT TEMPORARY ON DATABASE %I TO %I', db, role_name);
    END LOOP;
END
$$;
