-- Templates do Hevy já usados no histórico, por nome canônico (ADR 0014, decisão I).
-- A ferramenta hevy_find_exercise_templates procura aqui primeiro, e só depois no
-- catálogo do Hevy, para não trocar a variante de um exercício que a dona já faz
-- (barra por halter, por exemplo). Segue o padrão do papel treino_mcp: uma visão com
-- os privilégios do dono e SELECT só nas duas colunas; o papel continua sem acesso a
-- tabelas. As duas fontes do mapa: a tabela de templates reunidos sob um exercício
-- canônico e o template original de cada exercício.
CREATE VIEW public.v_exercise_hevy_template AS
SELECT e.canonical_name, t.template_id
FROM public.exercise_hevy_templates t
JOIN public.exercises e ON e.id = t.exercise_id
UNION
SELECT e.canonical_name, e.hevy_template_id AS template_id
FROM public.exercises e
WHERE e.hevy_template_id IS NOT NULL;

GRANT SELECT (canonical_name, template_id) ON public.v_exercise_hevy_template TO treino_mcp;
