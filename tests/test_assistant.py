from datetime import date
from types import SimpleNamespace

from conftest import answer_reply, sql_reply

from ask_your_data.assistant import FALLBACK_BETA, MAX_SQL_ATTEMPTS, MODEL

REVENUE_BY_REGION = (
    "SELECT c.region, ROUND(SUM(s.net_amount), 2) AS revenue FROM fact_sales s "
    "JOIN dim_customer c ON c.customer_id = s.customer_id WHERE s.status <> 'Cancelled' "
    "GROUP BY c.region ORDER BY revenue DESC"
)


def test_happy_path(make_assistant):
    assistant, fake = make_assistant([
        sql_reply(REVENUE_BY_REGION, "Revenue per region."),
        answer_reply("North leads.", ("bar", "region", "revenue")),
    ])
    a = assistant.ask("Revenue by region?", today=date(2026, 6, 15))
    assert a.ok, a.error
    assert list(a.data.columns) == ["region", "revenue"] and len(a.data) == 4
    assert a.answer == "North leads." and a.chart["type"] == "bar"
    assert a.sql_attempts == 1 and a.input_tokens == 200 and a.output_tokens == 40

    first, second = fake.calls
    assert first["model"] == MODEL and first["fallbacks"] == "default" and FALLBACK_BETA in first["betas"]
    assert first["output_config"]["format"]["type"] == "json_schema"
    system = first["system"][0]
    assert system["cache_control"] == {"type": "ephemeral"}
    assert "Revenue / sales / turnover" in system["text"] and "TABLE fact_sales" in system["text"]
    assert "2026-06-15" in first["messages"][0]["content"]
    assert "2026-06-15" not in system["text"]  # keep the cached prompt stable
    assert "North" in second["messages"][0]["content"]  # the result rows reach the answer step


def test_bad_sql_is_retried_with_the_error(make_assistant):
    assistant, fake = make_assistant([
        sql_reply("SELECT revenue FROM fact_sales"),  # no such column
        sql_reply(REVENUE_BY_REGION),
        answer_reply("Fixed."),
    ])
    a = assistant.ask("Revenue by region?")
    assert a.ok and a.sql_attempts == 2
    retry_messages = fake.calls[1]["messages"]
    assert retry_messages[1]["role"] == "assistant"
    assert retry_messages[1]["content"][0].type == "thinking"  # Claude's reply passed back unchanged
    assert "no such column" in retry_messages[2]["content"]


def test_unsafe_sql_is_never_run(make_assistant):
    assistant, fake = make_assistant([sql_reply("DELETE FROM fact_sales")] * MAX_SQL_ATTEMPTS)
    a = assistant.ask("Delete everything")
    assert not a.ok and "Only SELECT" in a.error
    assert a.sql_attempts == MAX_SQL_ATTEMPTS
    assert assistant.db.run_query("SELECT COUNT(*) AS n FROM fact_sales").data.iloc[0]["n"] > 0


def test_clarifying_question(make_assistant):
    assistant, fake = make_assistant([{
        "can_answer": False, "sql": "", "explanation": "",
        "clarifying_question": "Do you mean revenue or number of orders?",
    }])
    a = assistant.ask("How are we doing?")
    assert a.clarifying_question.startswith("Do you mean") and a.data is None
    assert len(fake.calls) == 1


def test_follow_up_questions_include_history(make_assistant):
    assistant, fake = make_assistant([
        sql_reply(REVENUE_BY_REGION), answer_reply("North leads."),
        sql_reply(REVENUE_BY_REGION + " LIMIT 1"), answer_reply("Only North."),
    ])
    assistant.ask("Revenue by region?")
    assistant.ask("Just the top one")
    follow_up = fake.calls[2]["messages"][0]["content"]
    assert "Earlier in this conversation" in follow_up and "Revenue by region?" in follow_up
    assistant.reset()
    assert assistant.history == []


def test_refusal_and_cut_off_replies(make_assistant):
    refusal = SimpleNamespace(stop_reason="refusal", content=[], usage=None)
    assistant, _ = make_assistant([refusal])
    assert "declined" in assistant.ask("anything").error
    cut = SimpleNamespace(stop_reason="max_tokens", content=[], usage=None)
    assistant, _ = make_assistant([cut])
    assert "cut off" in assistant.ask("anything").error


def test_invalid_chart_suggestion_is_ignored(make_assistant):
    assistant, _ = make_assistant([
        sql_reply(REVENUE_BY_REGION), answer_reply("ok", ("bar", "region", "not_a_column")),
    ])
    assert assistant.ask("Revenue by region?").chart["type"] == "none"


def test_large_results_are_cut_before_sending(make_assistant):
    assistant, fake = make_assistant([
        sql_reply("SELECT order_id, net_amount FROM fact_sales"), answer_reply("Lots of rows."),
    ])
    a = assistant.ask("List all order lines")
    sent = fake.calls[1]["messages"][0]["content"]
    assert len(a.data) == 1000 and a.truncated
    assert "Only the first 60" in sent and sent.count("SO-") == 60


def test_empty_question(make_assistant):
    assistant, fake = make_assistant([])
    assert assistant.ask("   ").error and not fake.calls
