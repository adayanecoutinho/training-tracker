"""Ponto de entrada único: `treino <subcomando>`.

Cada subcomando chama o mesmo código dos scripts antigos (`python sync.py` etc.),
que continuam funcionando como invólucros durante a transição.

Códigos de saída: 0 sucesso, 1 falha, 2 uso inválido; `job` devolve o código
do passo que falhou. Erros saem em stderr só com o tipo e a mensagem, sem
traceback (use --debug para ver o traceback).
"""

import argparse
import importlib
import sys

from . import __version__

# subcomando -> (módulo, ajuda). Os módulos só são importados quando usados.
COMMANDS = {
    "check": ("check", "testa a API do Hevy sem gravar nada"),
    "dump": ("dump", "baixa todo o histórico do Hevy para data/raw/"),
    "import-hevy": ("import_hevy", "importa o backup JSON do Hevy no banco"),
    "sync-hevy": ("sync", "sync incremental do Hevy por eventos"),
    "import-obsidian": ("import_obsidian", "importa os logs do Obsidian (somente leitura)"),
    "sync-strava": ("sync_strava", "sync incremental do cardio do Strava"),
    "init-db": ("init_db", "aplica supabase/migrations/*.sql num Postgres"),
    "verify": ("verify", "confere as visões contra uma recontagem independente"),
    "report": ("report", "relatório semanal descritivo em reports/"),
    "load-steps": ("load_steps", "degraus de carga por exercício em reports/"),
    "painel": ("painel", "painel de evolução: um index.html estático em data/painel/"),
}
ALIASES = {"generate": "generate_aliases", "apply": "apply_aliases"}
SETUP = {"strava": "strava_auth", "mcp-role": "mcp_role", "painel-role": "painel_role",
         "sync-role": "sync_role"}


def _module(name):
    return importlib.import_module(f"{__package__}.{name}")


def build_parser():
    parser = argparse.ArgumentParser(prog="treino", description="training-tracker")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--debug", action="store_true", help="mostra o traceback em caso de erro")
    sub = parser.add_subparsers(dest="command", required=True, metavar="<subcomando>")

    for command, (module, help_text) in COMMANDS.items():
        cmd = sub.add_parser(command, help=help_text)
        cmd.set_defaults(module=module)
        if module in ("report", "load_steps", "painel"):
            cmd.set_defaults(with_args=True)
            # Mesmos argumentos do script antigo, definidos num lugar só.
            _module(module).add_arguments(cmd)

    aliases = sub.add_parser("aliases", help="nomes canônicos de exercício (revisão humana)")
    aliases.add_argument("action", choices=sorted(ALIASES))

    setup = sub.add_parser("setup", help="configuração única de uma fonte")
    setup.add_argument("source", choices=sorted(SETUP))

    mcp = sub.add_parser(
        "mcp",
        help="servidor MCP: stdio só leitura (padrão) ou --http interno, com escritas autorizadas",
        description="Servidor MCP. Por padrão usa stdio: só leitura, para um cliente local, sem porta. "
                    "Com --http, serve o gateway numa porta interna e aceita as escritas autorizadas.")
    mcp.add_argument("--http", action="store_true",
                     help="Streamable HTTP interno, só atrás do gateway, com asserção assinada (ADR 0012); "
                          "cada escrita exige o escopo dela (ADRs 0013 e 0014)")

    from .job import JOBS  # só stdlib; barato de importar

    job = sub.add_parser("job", help="tarefa agendada com aviso ao health check")
    job.add_argument("name", choices=list(JOBS))
    return parser


def dispatch(args):
    if args.command == "aliases":
        return _module(ALIASES[args.action]).main()
    if args.command == "setup":
        return _module(SETUP[args.source]).main()
    if args.command == "job":
        return _module("job").run(args.name)
    if args.command == "mcp":
        if args.http:
            return _module("mcp_server").main(http=True)
        return _module("mcp_server").main()
    module = _module(args.module)
    if getattr(args, "with_args", False):
        return module.run(args)
    return module.main()


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        code = dispatch(args)
    except SystemExit as exit_:
        # Os módulos usam SystemExit("mensagem") para erros de configuração.
        if isinstance(exit_.code, str):
            print(f"erro: {exit_.code}", file=sys.stderr)
            return 1
        return exit_.code or 0
    except KeyboardInterrupt:
        return 130
    except Exception as error:  # noqa: BLE001 - fronteira da CLI
        if args.debug:
            raise
        print(f"erro: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return code or 0


if __name__ == "__main__":
    sys.exit(main())
