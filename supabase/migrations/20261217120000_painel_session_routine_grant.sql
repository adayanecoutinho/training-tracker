-- Painel de evolução, emenda 2 do ADR 0015: a manchete conta as semanas do ciclo
-- atual com as fichas de semana_conta_com (A + B), pela mesma conta do estado do
-- ciclo do MCP (ADR 0010). O painel lê v_session_routine com as mesmas quatro
-- colunas do treino_mcp; o routine_id é cruzado com o bloco da nota do ciclo e só
-- a letra da ficha vai para a página. Sem workout_id.
--
-- Aplicada à mão, com o papel de administração, depois do merge.
-- Rollback:
--   REVOKE SELECT (date, seq, source, routine_id) ON public.v_session_routine FROM treino_painel;
GRANT SELECT (date, seq, source, routine_id) ON public.v_session_routine TO treino_painel;
