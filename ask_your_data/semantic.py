"""Turn the database schema + business rules into text the AI can read."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .database import Table


@dataclass
class SemanticLayer:
    business_context: str = ""
    tables: dict[str, dict] = field(default_factory=dict)
    definitions: list[str] = field(default_factory=list)
    example_questions: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path | None) -> "SemanticLayer":
        if not path or not Path(path).exists():
            return cls()
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls(
            business_context=(raw.get("business_context") or "").strip(),
            tables=raw.get("tables") or {},
            definitions=list(raw.get("definitions") or []),
            example_questions=list(raw.get("example_questions") or []),
        )

    def table_names(self) -> list[str]:
        return list(self.tables)

    def _table_info(self, name: str) -> dict:
        if name in self.tables:
            return self.tables[name] or {}
        short = name.split(".")[-1]  # "dbo.fact_sales" -> "fact_sales"
        return self.tables.get(short) or {}


def schema_text(tables: list[Table], semantic: SemanticLayer) -> str:
    """A compact, readable description of every table the assistant may use."""
    lines: list[str] = []
    for t in tables:
        info = semantic._table_info(t.name)
        header = f"TABLE {t.name}"
        if t.row_count is not None:
            header += f"  ({t.row_count:,} rows)"
        lines.append(header)
        if info.get("description"):
            lines.append(f"  -- {info['description']}")
        col_docs = info.get("columns") or {}
        for c in t.columns:
            line = f"  {c.name} {c.type}"
            if col_docs.get(c.name):
                line += f"  -- {col_docs[c.name]}"
            if c.sample_values:
                shown = ", ".join(repr(v) for v in c.sample_values)
                line += f"  [values: {shown}]"
            lines.append(line)
        lines.append("")
    return "\n".join(lines).rstrip()
