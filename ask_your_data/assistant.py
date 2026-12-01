"""The question -> SQL -> answer workflow.

How one question is answered:

  1. WRITE SQL   Claude gets the schema, the business rules and the question,
                 and returns JSON: {can_answer, sql, explanation, clarifying_question}.
  2. RUN SQL     We check the SQL is read-only and run it.
                 If the database returns an error, Claude gets the error and
                 tries again (up to MAX_SQL_ATTEMPTS times in total).
  3. ANSWER      Claude gets the question + the result rows and returns JSON:
                 {answer, chart}. The answer is plain English for the user.

Our code controls every step, so the cost per question is predictable:
two API calls, plus one per retry.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date

import anthropic
import pandas as pd

from .database import QueryError
from .safety import UnsafeSQLError
from .semantic import SemanticLayer, schema_text

MODEL = "claude-opus-5-5"
# If Claude's safety filter declines a request, the API retries it on a
# recommended fallback model instead of failing.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_SQL_ATTEMPTS = 3
ROWS_SENT_TO_MODEL = 60  # how many result rows Claude sees when writing the answer
HISTORY_TURNS = 4  # earlier questions remembered for follow-ups

SQL_SCHEMA = {
    "type": "object",
    "properties": {
        "can_answer": {"type": "boolean"},
        "sql": {"type": "string"},
        "explanation": {"type": "string"},
        "clarifying_question": {"type": "string"},
    },
    "required": ["can_answer", "sql", "explanation", "clarifying_question"],
    "additionalProperties": False,
}

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "chart": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["none", "bar", "line"]},
                "x": {"type": "string"},
                "y": {"type": "string"},
            },
            "required": ["type", "x", "y"],
            "additionalProperties": False,
        },
    },
    "required": ["answer", "chart"],
    "additionalProperties": False,
}

SQL_INSTRUCTIONS = """You are a careful data analyst. You turn business questions into ONE read-only SQL query.

Rules:
- Write a single SELECT (or WITH ... SELECT) query in the {dialect} dialect. Never change data.
- Use only the tables and columns listed below. Never invent a column.
- Follow the business definitions exactly (for example, which statuses count as revenue).
- Give result columns short, readable aliases (e.g. revenue, order_count, month).
- Round money to 2 decimals and percentages to 1 decimal.
- Sort results in the most useful order. Return at most 200 rows unless the user asks for a full list.
- Interpret relative dates ("last month", "this year") using the date given with the question.
- Follow-up questions may refer to earlier questions; use the earlier SQL as context.
- If the question can't be answered from these tables, or is too ambiguous to guess sensibly,
  set can_answer to false, leave sql empty, and ask one short clarifying_question.
  Otherwise set can_answer to true and leave clarifying_question empty.
- explanation: one plain-English sentence describing what the query calculates, for a non-technical reader.

{dialect} notes: {dialect_notes}

Business context:
{business_context}

Business definitions:
{definitions}

Tables:
{schema}
"""

ANSWER_INSTRUCTIONS = """You explain query results to business users.

Write the answer in 1-4 short sentences of plain English, in the user's terms, with the key numbers.
Use thousands separators and currency symbols where it fits. Mention notable patterns briefly.
Base every statement only on the result rows given. Don't speculate about causes.
If the result is empty, say that no matching data was found.
If the rows shown are only part of the result, don't present them as complete totals.

Chart: pick "bar" for comparing categories, "line" for values over time, "none" for a single
number or when a chart wouldn't help. x and y must be column names from the result (y numeric);
use empty strings when type is "none".
"""


class AssistantError(Exception):
    """Something went wrong talking to Claude (refusal, truncated reply, ...)."""


@dataclass
class Answer:
    question: str
    answer: str = ""
    sql: str = ""
    explanation: str = ""
    data: pd.DataFrame | None = None
    truncated: bool = False
    chart: dict = field(default_factory=lambda: {"type": "none", "x": "", "y": ""})
    clarifying_question: str = ""
    error: str = ""
    sql_attempts: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def ok(self) -> bool:
        return not self.error and not self.clarifying_question


class DataAssistant:
    def __init__(
        self,
        database,
        semantic: SemanticLayer | None = None,
        client: anthropic.Anthropic | None = None,
        model: str = MODEL,
        sql_effort: str = "medium",
        answer_effort: str = "low",
    ):
        self.db = database
        self.semantic = semantic or SemanticLayer()
        self.client = client or anthropic.Anthropic()
        self.model = model
        self.sql_effort = sql_effort
        self.answer_effort = answer_effort
        self.history: list[Answer] = []
        self._system: str | None = None

    # -- prompt building ---------------------------------------------------

    def system_prompt(self) -> str:
        """Built once and reused, so the API can cache it between questions."""
        if self._system is None:
            tables = self.db.describe()
            wanted = self.semantic.table_names()
            if wanted:
                tables = [t for t in tables if t.name in wanted or t.name.split(".")[-1] in wanted] or tables
            definitions = "\n".join(f"- {d}" for d in self.semantic.definitions) or "- (none given)"
            self._system = SQL_INSTRUCTIONS.format(
                dialect=self.db.dialect,
                dialect_notes=self.db.dialect_notes,
                business_context=self.semantic.business_context or "(none given)",
                definitions=definitions,
                schema=schema_text(tables, self.semantic),
            )
        return self._system

    def _question_message(self, question: str, today: date) -> str:
        parts = []
        earlier = [a for a in self.history if a.sql][-HISTORY_TURNS:]
        if earlier:
            parts.append("Earlier in this conversation:")
            for a in earlier:
                parts.append(f"Q: {a.question}\nSQL: {a.sql}\nA: {a.answer}")
            parts.append("")
        parts.append(f"Today's date: {today.isoformat()}")
        parts.append(f"Question: {question}")
        return "\n".join(parts)

    # -- API calls -------------------------------------------------------------

    def _call(self, system, messages, schema: dict, effort: str, result: Answer):
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            system=system,
            messages=messages,
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
        usage = getattr(response, "usage", None)
        if usage is not None:
            result.input_tokens += (getattr(usage, "input_tokens", 0) or 0) + (
                getattr(usage, "cache_read_input_tokens", 0) or 0) + (
                getattr(usage, "cache_creation_input_tokens", 0) or 0)
            result.output_tokens += getattr(usage, "output_tokens", 0) or 0
        if response.stop_reason == "refusal":
            raise AssistantError("The AI declined to answer this request.")
        if response.stop_reason == "max_tokens":
            raise AssistantError("The AI's reply was cut off. Try a simpler question.")
        text = next((b.text for b in response.content if getattr(b, "type", "") == "text"), None)
        if text is None:
            raise AssistantError("The AI returned no answer.")
        try:
            return response, json.loads(text)
        except json.JSONDecodeError as exc:
            raise AssistantError("The AI returned an unreadable answer.") from exc

    # -- the workflow ------------------------------------------------------------

    def ask(self, question: str, today: date | None = None) -> Answer:
        question = question.strip()
        result = Answer(question=question)
        if not question:
            result.error = "Please type a question."
            return result
        try:
            self._write_and_run_sql(result, today or date.today())
            if result.ok:
                self._explain(result)
        except AssistantError as exc:
            result.error = str(exc)
        except anthropic.AuthenticationError:
            result.error = "The Anthropic API key is missing or invalid."
        except anthropic.RateLimitError:
            result.error = "Too many requests right now. Wait a minute and try again."
        except anthropic.APIConnectionError:
            result.error = "Couldn't reach the Anthropic API. Check your internet connection."
        except anthropic.APIStatusError as exc:
            result.error = f"Anthropic API error ({exc.status_code}): {exc.message}"
        self.history.append(result)
        return result

    def _write_and_run_sql(self, result: Answer, today: date) -> None:
        system = [{"type": "text", "text": self.system_prompt(), "cache_control": {"type": "ephemeral"}}]
        messages: list[dict] = [{"role": "user", "content": self._question_message(result.question, today)}]
        last_error = ""
        for attempt in range(1, MAX_SQL_ATTEMPTS + 1):
            result.sql_attempts = attempt
            response, plan = self._call(system, messages, SQL_SCHEMA, self.sql_effort, result)
            if not plan.get("can_answer"):
                result.clarifying_question = plan.get("clarifying_question") or (
                    "I can't answer that from the available data. Could you rephrase it?")
                return
            result.sql = plan.get("sql", "").strip()
            result.explanation = plan.get("explanation", "")
            try:
                qr = self.db.run_query(result.sql)
                result.data, result.truncated = qr.data, qr.truncated
                return
            except (UnsafeSQLError, QueryError) as exc:
                last_error = str(exc)
            # Show Claude its own reply (unchanged) plus the error, and ask for a fix.
            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content":
                             f"That query failed with this error:\n{last_error}\n"
                             "Return a corrected query for the same question."})
        result.error = f"Couldn't produce a working query after {MAX_SQL_ATTEMPTS} attempts. Last error: {last_error}"

    def _explain(self, result: Answer) -> None:
        df = result.data
        shown = df.head(ROWS_SENT_TO_MODEL)
        note = ""
        if len(df) > len(shown) or result.truncated:
            note = (f"\n(Only the first {len(shown)} of {len(df):,}{'+' if result.truncated else ''} "
                    "rows are shown here.)")
        content = (
            f"Question: {result.question}\n\n"
            f"SQL that was run:\n{result.sql}\n\n"
            f"Result ({len(df):,} rows, columns: {', '.join(map(str, df.columns))}):\n"
            f"{shown.to_csv(index=False)}{note}"
        )
        _, out = self._call(ANSWER_INSTRUCTIONS, [{"role": "user", "content": content}],
                            ANSWER_SCHEMA, self.answer_effort, result)
        result.answer = out.get("answer", "")
        chart = out.get("chart") or {}
        numeric = set(df.select_dtypes("number").columns)
        if chart.get("type") in ("bar", "line") and chart.get("x") in df.columns and chart.get("y") in numeric:
            result.chart = chart

    def reset(self) -> None:
        """Forget earlier questions (start a new conversation)."""
        self.history.clear()
