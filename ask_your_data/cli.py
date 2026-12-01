"""Command line: ask-data "What was revenue last month?"  (or no question for a chat)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from .assistant import DataAssistant
from .database import SQLiteDatabase, connect_from_env
from .semantic import SemanticLayer

DEFAULT_SEMANTIC = Path(__file__).resolve().parents[1] / "config" / "semantic_layer.yaml"


def _print_answer(a) -> None:
    print()
    if a.error:
        print(f"Error: {a.error}")
        return
    if a.clarifying_question:
        print(f"Question for you: {a.clarifying_question}")
        return
    print(a.answer)
    print(f"\nSQL ({a.explanation}):\n{a.sql}")
    if a.data is not None and len(a.data):
        with pd.option_context("display.max_columns", 20, "display.width", 140):
            print(f"\n{a.data.head(20).to_string(index=False)}")
        if len(a.data) > 20:
            print(f"... {len(a.data) - 20:,} more rows")
    print(f"\n[{a.sql_attempts} SQL attempt(s), {a.input_tokens:,} input / {a.output_tokens:,} output tokens]")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ask-data", description="Ask questions about your data in plain English.")
    p.add_argument("question", nargs="*", help="your question (leave out for interactive mode)")
    p.add_argument("--db", help="path to a SQLite file (default: sample database, or ASK_DATA_SOURCE settings)")
    p.add_argument("--semantic", default=str(DEFAULT_SEMANTIC), help="business rules YAML file")
    args = p.parse_args(argv)

    if not Path(args.semantic).exists():
        print(f"Warning: business rules file not found ({args.semantic}); answers may ignore your "
              "definitions. Pass --semantic path/to/semantic_layer.yaml", file=sys.stderr)
    db = SQLiteDatabase(args.db) if args.db else connect_from_env()
    assistant = DataAssistant(db, SemanticLayer.load(args.semantic))

    if args.question:
        a = assistant.ask(" ".join(args.question))
        _print_answer(a)
        return 1 if a.error else 0

    print(f"Connected to {db.label}. Ask a question (or 'new' to start over, 'quit' to exit).")
    while True:
        try:
            q = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if q.lower() in ("quit", "exit", "q"):
            return 0
        if q.lower() == "new":
            assistant.reset()
            print("Started a new conversation.")
            continue
        if q:
            _print_answer(assistant.ask(q))


if __name__ == "__main__":
    sys.exit(main())
