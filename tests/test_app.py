"""Load the Streamlit page with a fake Claude and click through it."""

from pathlib import Path

import anthropic
import pytest
from conftest import FakeClaude, answer_reply, sql_reply

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "app.py")
SQL = ("SELECT c.region, ROUND(SUM(s.net_amount), 2) AS revenue FROM fact_sales s "
       "JOIN dim_customer c USING (customer_id) WHERE s.status <> 'Cancelled' GROUP BY c.region")


def test_page_asks_for_api_key_first(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert any("API key" in i.value for i in at.info)


def test_question_and_answer_flow(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    fake = FakeClaude([sql_reply(SQL, "Revenue per region."),
                       answer_reply("**North** has the most revenue.", ("bar", "region", "revenue"))])
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: fake)

    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert any("revenue" in b.label.lower() for b in at.button)  # example questions shown

    at.chat_input[0].set_value("Revenue by region?").run()
    assert not at.exception, at.exception
    markdown = " ".join(m.value for m in at.markdown)
    assert "North" in markdown and "Revenue by region?" in markdown
    assert any(SQL in c.value for c in at.code)
    assert len(fake.calls) == 2
