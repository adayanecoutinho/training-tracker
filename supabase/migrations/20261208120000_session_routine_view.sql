-- Visão do estado do ciclo calculado (ADR 0010): um treino por linha, com a
-- data local de São Paulo, a ordem do treino no dia e o id opaco da rotina do
-- Hevy. Sem título, descrição ou horário. O servidor MCP cruza o routine_id
-- com o mapa da nota do ciclo e devolve só a letra da ficha; o id não sai.
CREATE VIEW public.v_session_routine AS
SELECT
    w.id AS workout_id,
    (w.start_time AT TIME ZONE 'America/Sao_Paulo')::date AS date,
    row_number() OVER (
        PARTITION BY (w.start_time AT TIME ZONE 'America/Sao_Paulo')::date
        ORDER BY w.start_time, w.id
    ) AS seq,
    w.source,
    w.routine_id
FROM public.workouts w
WHERE w.deleted_at IS NULL;

-- Só as colunas que mcp_data.cycle_sessions seleciona e ordena (sem workout_id).
GRANT SELECT (date, seq, source, routine_id) ON public.v_session_routine TO treino_mcp;
