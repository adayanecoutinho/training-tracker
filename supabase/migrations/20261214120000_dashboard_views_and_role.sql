-- Painel de evolução (ADR 0015): visões diárias, a semanal redefinida como soma
-- da diária, equipamento por nome canônico, frescor do sync do Hevy, o papel
-- treino_painel e os novos GRANTs ao treino_mcp. Nenhuma visão expõe título,
-- descrição, notas ou nome de atividade.

-- Regra de peso num lugar só: séries efetivas por dia local (São Paulo) e
-- músculo. Principal vale 1, cada secundário distinto do principal vale 0,5;
-- aquecimentos e treinos removidos ficam de fora.
CREATE VIEW public.v_daily_volume_by_muscle AS
WITH effective_sets AS (
    SELECT
        (w.start_time AT TIME ZONE 'America/Sao_Paulo')::date AS date,
        e.primary_muscle,
        e.secondary_muscles
    FROM public.sets s
    JOIN public.workouts w ON w.id = s.workout_id
    JOIN public.exercises e ON e.id = s.exercise_id
    WHERE w.deleted_at IS NULL AND s.set_type <> 'warmup'
), weighted_muscles AS (
    SELECT date, primary_muscle AS muscle, 1.0::numeric AS contribution
    FROM effective_sets
    WHERE primary_muscle IS NOT NULL AND primary_muscle <> ''
    UNION ALL
    SELECT es.date, secondary.muscle, 0.5::numeric AS contribution
    FROM effective_sets es
    CROSS JOIN LATERAL (
        SELECT DISTINCT muscle
        FROM unnest(es.secondary_muscles) AS m(muscle)
        WHERE muscle <> '' AND muscle IS DISTINCT FROM es.primary_muscle
    ) secondary
)
SELECT date, muscle, SUM(contribution) AS effective_sets
FROM weighted_muscles
GROUP BY date, muscle;

-- Mesmas colunas, tipos e ordem de antes: CREATE OR REPLACE mantém os GRANTs
-- do treino_mcp. A semana ISO começa na segunda; o cast para timestamp evita
-- depender do TimeZone da sessão.
CREATE OR REPLACE VIEW public.v_weekly_volume_by_muscle AS
SELECT
    week_start,
    to_char(week_start, 'IYYY-IW') AS iso_week,
    muscle,
    SUM(effective_sets) AS effective_sets
FROM (
    SELECT date_trunc('week', date::timestamp)::date AS week_start, muscle, effective_sets
    FROM public.v_daily_volume_by_muscle
) daily
GROUP BY week_start, muscle;

-- Uma linha por dia local e nome canônico. Séries e tonelagem sem
-- aquecimento; `sessions` conta treinos distintos no dia (dois treinos no
-- mesmo dia contam 2). Linhas de `exercises` sob o mesmo nome canônico podem
-- ter músculos principais diferentes: fica o menor em ordem alfabética.
CREATE VIEW public.v_daily_exercise_volume AS
SELECT
    (w.start_time AT TIME ZONE 'America/Sao_Paulo')::date AS date,
    e.canonical_name,
    min(NULLIF(e.primary_muscle, '')) AS primary_muscle,
    count(*) AS effective_sets,
    COALESCE(SUM(s.weight_kg * s.reps), 0) AS effective_tonnage_kg,
    count(DISTINCT w.id) AS sessions
FROM public.sets s
JOIN public.workouts w ON w.id = s.workout_id
JOIN public.exercises e ON e.id = s.exercise_id
WHERE w.deleted_at IS NULL AND s.set_type <> 'warmup'
GROUP BY 1, 2;

-- Cardio por dia local e esporte. Sem nome da atividade e sem frequência cardíaca.
CREATE VIEW public.v_daily_cardio_by_sport AS
SELECT
    local_date AS date,
    sport_type,
    count(*) AS sessions,
    COALESCE(SUM(moving_time_s), 0) / 60.0 AS moving_minutes,
    COALESCE(SUM(distance_m), 0) / 1000.0 AS km
FROM public.cardio_sessions
GROUP BY 1, 2;

-- Equipamento do Hevy por nome canônico (ADR 0015, decisão 8). Um nome que
-- reúne mais de um template perdeu o equipamento dos templates unidos
-- (apply_aliases apaga as linhas duplicadas), então ganha também uma linha com
-- equipamento NULL e cai fora da lista de permissão.
CREATE VIEW public.v_canonical_equipment AS
SELECT DISTINCT canonical_name, NULLIF(equipment, '') AS equipment
FROM public.exercises
UNION
SELECT e.canonical_name, NULL
FROM public.exercises e
JOIN public.exercise_hevy_templates t ON t.exercise_id = e.id
GROUP BY e.canonical_name
HAVING count(DISTINCT t.template_id) > 1;

-- Frescor: o cursor que sync.py grava a cada rodada bem-sucedida do Hevy.
CREATE VIEW public.v_hevy_sync_freshness AS
SELECT (SELECT value::timestamptz FROM public.sync_state
        WHERE key = 'hevy_events_since') AS last_hevy_sync;

-- Papel do painel, no molde do treino_mcp: sem tabela, sem CREATE, TEMP ou
-- EXECUTE, e SELECT por coluna só nas visões que a página lê. A senha é
-- definida fora do repositório por `treino setup painel-role`.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'treino_painel') THEN
        CREATE ROLE treino_painel LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

ALTER ROLE treino_painel SET default_transaction_read_only = on;
ALTER ROLE treino_painel SET statement_timeout = '10s';

REVOKE ALL ON SCHEMA public FROM treino_painel;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM treino_painel;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM treino_painel;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM treino_painel;
-- Como o TEMP, o Postgres dá EXECUTE a PUBLIC em toda função nova. Nenhuma
-- migration cria função em public hoje; uma que criar precisa revogar o EXECUTE
-- de PUBLIC nela para manter a promessa "sem EXECUTE" da decisão 6.

DO $$
BEGIN
    EXECUTE format(
        'REVOKE TEMPORARY ON DATABASE %I FROM treino_painel',
        current_database()
    );
END
$$;

GRANT USAGE ON SCHEMA public TO treino_painel;

-- Só as colunas que painel.py e volume.py leem (SELECT, WHERE, GROUP BY e max).
GRANT SELECT (date, canonical_name, effective_sets, effective_tonnage_kg, sessions)
    ON public.v_daily_exercise_volume TO treino_painel;
GRANT SELECT (date, muscle, effective_sets)
    ON public.v_daily_volume_by_muscle TO treino_painel;
GRANT SELECT (week_start, muscle, effective_sets)
    ON public.v_weekly_volume_by_muscle TO treino_painel;
GRANT SELECT (date, canonical_name, best_e1rm, max_weight_kg)
    ON public.v_exercise_progression TO treino_painel;
GRANT SELECT (canonical_name, equipment)
    ON public.v_canonical_equipment TO treino_painel;
GRANT SELECT (date, sport_type, sessions, moving_minutes, km)
    ON public.v_daily_cardio_by_sport TO treino_painel;
GRANT SELECT (last_hevy_sync)
    ON public.v_hevy_sync_freshness TO treino_painel;

-- A ferramenta period_totals do MCP lê as mesmas colunas das visões diárias.
GRANT SELECT (date, canonical_name, effective_sets, effective_tonnage_kg, sessions)
    ON public.v_daily_exercise_volume TO treino_mcp;
GRANT SELECT (date, muscle, effective_sets)
    ON public.v_daily_volume_by_muscle TO treino_mcp;
GRANT SELECT (date, sport_type, sessions, moving_minutes, km)
    ON public.v_daily_cardio_by_sport TO treino_mcp;
