"""Chat web page.  Run:  streamlit run app.py"""

from __future__ import annotations

import os
from pathlib import Path

import anthropic
import pandas as pd
import streamlit as st

from ask_your_data.assistant import DataAssistant
from ask_your_data.database import FabricSQLDatabase, SQLiteDatabase
from ask_your_data.semantic import SemanticLayer

ROOT = Path(__file__).resolve().parent
SAMPLE_DB = ROOT / "sample_data" / "sales.db"
SEMANTIC_FILE = ROOT / "config" / "semantic_layer.yaml"

st.set_page_config(page_title="Ask Your Data", page_icon="💬", layout="wide")


# ---------------------------------------------------------------- sidebar ---
with st.sidebar:
    st.header("Settings")

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        api_key = st.text_input(
            "Anthropic API key", type="password",
            help="Get one at console.anthropic.com. It's kept only for this browser session.",
        )

    source = st.radio("Data source", ["Sample database", "Microsoft Fabric"], horizontal=True)
    if source == "Microsoft Fabric":
        server = st.text_input("SQL endpoint / server", os.environ.get("FABRIC_SQL_SERVER", ""),
                               placeholder="xxxx.datawarehouse.fabric.microsoft.com")
        database = st.text_input("Warehouse / Lakehouse name", os.environ.get("FABRIC_SQL_DATABASE", ""))
        auth = st.selectbox("Sign-in", ["interactive", "default", "service_principal"],
                            help="interactive opens a browser sign-in; default uses `az login`.")
        tables_text = st.text_input("Tables the assistant may use (comma separated)",
                                    os.environ.get("FABRIC_TABLES", ""), placeholder="dbo.fact_sales, dbo.dim_customer")
        semantic_path = st.text_input("Business rules file", str(SEMANTIC_FILE))
        conn_key = ("fabric", server, database, auth, tables_text, semantic_path)
    else:
        if not SAMPLE_DB.exists():
            import importlib.util
            spec = importlib.util.spec_from_file_location("create_sample_db", ROOT / "sample_data" / "create_sample_db.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.DB_PATH = SAMPLE_DB
            module.main()
        semantic_path = str(SEMANTIC_FILE)
        conn_key = ("sqlite", str(SAMPLE_DB), semantic_path)

    if st.button("New conversation", use_container_width=True):
        st.session_state.pop("messages", None)
        if "assistant" in st.session_state:
            st.session_state.assistant.reset()

    st.caption("The assistant can only read data. Questions, table structure and up to 60 "
               "result rows are sent to the Anthropic API to write SQL and answers.")


# ------------------------------------------------------------- assistant ---
def build_assistant() -> DataAssistant | None:
    if not api_key:
        return None
    if conn_key[0] == "fabric":
        if not (server and database):
            return None
        tables = [t.strip() for t in tables_text.split(",") if t.strip()]
        db = FabricSQLDatabase(server, database, auth=auth, tables=tables)
    else:
        db = SQLiteDatabase(SAMPLE_DB)
    return DataAssistant(db, SemanticLayer.load(semantic_path), client=anthropic.Anthropic(api_key=api_key))


if st.session_state.get("conn_key") != (conn_key, api_key):
    st.session_state.conn_key = (conn_key, api_key)
    st.session_state.messages = []
    try:
        st.session_state.assistant = build_assistant()
        st.session_state.setup_error = ""
    except Exception as exc:  # show setup problems on the page instead of crashing
        st.session_state.assistant = None
        st.session_state.setup_error = str(exc)

assistant: DataAssistant | None = st.session_state.assistant
st.session_state.setdefault("messages", [])


# ------------------------------------------------------------------ page ---
st.title("💬 Ask Your Data")
st.caption("Ask a business question in plain English. You'll get an answer, the SQL behind it, and the data.")

if st.session_state.setup_error:
    st.error(f"Couldn't connect: {st.session_state.setup_error}")
elif assistant is None:
    st.info("Enter your Anthropic API key in the sidebar to start." if not api_key
            else "Fill in the Fabric connection details in the sidebar.")


def render_answer(a) -> None:
    if a.error:
        st.error(a.error)
        return
    if a.clarifying_question:
        st.warning(a.clarifying_question)
        return
    st.markdown(a.answer)
    df: pd.DataFrame = a.data
    chart = a.chart
    if chart["type"] != "none" and len(df) > 1:
        plot = df[[chart["x"], chart["y"]]].set_index(chart["x"])
        (st.line_chart if chart["type"] == "line" else st.bar_chart)(plot, height=280)
    with st.expander(f"Data ({len(df):,} rows{'+, cut off' if a.truncated else ''})"):
        st.dataframe(df, use_container_width=True, hide_index=True)
        st.download_button("Download CSV", df.to_csv(index=False).encode(), "result.csv", "text/csv",
                           key=f"dl-{id(a)}")
    with st.expander("SQL"):
        st.caption(a.explanation)
        st.code(a.sql, language="sql")
    st.caption(f"{a.sql_attempts} SQL attempt(s) · {a.input_tokens:,} input / {a.output_tokens:,} output tokens")


for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        if msg["role"] == "user":
            st.markdown(msg["content"])
        else:
            render_answer(msg["content"])

pending = None
if assistant is not None and not st.session_state.messages:
    examples = assistant.semantic.example_questions
    if examples:
        st.write("Try one of these:")
        cols = st.columns(2)
        for i, q in enumerate(examples):
            if cols[i % 2].button(q, key=f"ex-{i}", use_container_width=True):
                pending = q

typed = st.chat_input("Ask a question about your data", disabled=assistant is None)
question = typed or pending
if question and assistant is not None:
    st.session_state.messages.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Writing SQL and checking the data..."):
            answer = assistant.ask(question)
        render_answer(answer)
    st.session_state.messages.append({"role": "assistant", "content": answer})
