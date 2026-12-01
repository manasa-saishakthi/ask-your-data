import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ask_your_data import DataAssistant, SemanticLayer, SQLiteDatabase  # noqa: E402


class FakeClaude:
    """Stands in for anthropic.Anthropic(); returns scripted JSON replies in order."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, SimpleNamespace):  # a full custom response
            return reply
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="thinking", thinking=""),
                     SimpleNamespace(type="text", text=json.dumps(reply))],
            usage=SimpleNamespace(input_tokens=100, output_tokens=20,
                                  cache_read_input_tokens=0, cache_creation_input_tokens=0),
        )


def sql_reply(sql, explanation="Calculates it."):
    return {"can_answer": True, "sql": sql, "explanation": explanation, "clarifying_question": ""}


def answer_reply(text, chart=("none", "", "")):
    return {"answer": text, "chart": {"type": chart[0], "x": chart[1], "y": chart[2]}}


@pytest.fixture(scope="session")
def sample_db(tmp_path_factory):
    import importlib.util

    spec = importlib.util.spec_from_file_location("gen", ROOT / "sample_data" / "create_sample_db.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.DB_PATH = tmp_path_factory.mktemp("db") / "sales.db"
    return gen.main()


@pytest.fixture
def make_assistant(sample_db):
    def _make(replies):
        fake = FakeClaude(replies)
        sem = SemanticLayer.load(ROOT / "config" / "semantic_layer.yaml")
        return DataAssistant(SQLiteDatabase(sample_db), sem, client=fake), fake
    return _make
