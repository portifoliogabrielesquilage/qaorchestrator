"""Ponto de entrada do CLI/TUI: `python -m app.cli`."""

import argparse
import asyncio
import json
import os
import sys

from app.cli.client import QAClient, QAClientError
from app.cli.tui import QAOrchestratorApp


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qa-orchestrator",
        description="CLI com TUI (Textual) para o QA Agent Ecosystem.",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("QA_API_URL", "http://127.0.0.1:8000"),
        help="URL base da API (padrão: QA_API_URL ou http://127.0.0.1:8000).",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("APPROVAL_TOKEN", ""),
        help="Token de aprovação X-Approval-Token (padrão: env APPROVAL_TOKEN).",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("tui", help="Abre a interface TUI interativa (padrão).")
    sub.add_parser("status", help="Exibe o status da API e do provedor de LLM.")
    sub.add_parser("jobs", help="Lista os jobs assíncronos.")
    sub.add_parser("runs", help="Lista as sessões de QA.")
    return parser


async def _run_subcommand(client: QAClient, command: str) -> int:
    try:
        if command == "status":
            data = await client.health()
        elif command == "jobs":
            data = await client.list_jobs()
        elif command == "runs":
            data = await client.list_runs()
        else:
            return 1
    except QAClientError as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    client = QAClient(base_url=args.base_url, approval_token=args.token)
    if args.command in {"status", "jobs", "runs"}:
        return asyncio.run(_run_subcommand(client, args.command))
    QAOrchestratorApp(client).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
