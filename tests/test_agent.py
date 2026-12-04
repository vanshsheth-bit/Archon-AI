"""Agent wiring with a scripted model: tool routing, tenant scoping and approval-token isolation."""

import json
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from archon.core.chat_history import make_checkpointer
from archon.finance import approvals, invoices
from archon.finance.agent.graph import build_finance_graph, chat


class ScriptedModel(BaseChatModel):
    """Replays a fixed list of AI messages and records every prompt it was shown."""

    script: list
    seen: list = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=self.script.pop(0))])


def call(name, args, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def tool_results(model):
    return [json.loads(m.content) for m in model.seen[-1] if isinstance(m, ToolMessage)]


def test_agent_drafts_invoice_and_only_requests_sending(session, business, local_customer):
    session.commit()
    model = ScriptedModel(script=[
        call("find_customers", {"name_query": "patil"}, "c1"),
        call("create_invoice_draft", {"customer_id": local_customer.id, "items": [
            {"description": "Website build", "hsn_code": "998314", "quantity": 2, "unit_price": 50000}]}, "c2"),
        call("request_invoice_send", {"invoice_id": 1}, "c3"),
        AIMessage(content="Invoice for Rs 118000.00 is ready and waiting for your confirmation."),
    ])
    graph = build_finance_graph(model, checkpointer=InMemorySaver())
    out = chat(business.id, "Bill Patil Retail for 2 website builds at 50k each and email it", graph=graph)

    found, drafted, requested = tool_results(model)
    assert found[0]["name"] == "Patil Retail Pvt Ltd"
    assert drafted["grand_total"] == "118000.00" and drafted["cgst_total"] == "9000.00"
    assert requested["status"] == "awaiting_owner_confirmation"
    assert "waiting for your confirmation" in out["reply"]

    [pending] = out["pending_approvals"]
    prompt_text = "".join(str(m.content) for msgs in model.seen for m in msgs)
    assert pending["token"] not in prompt_text  # the model never sees the token

    session.expire_all()
    inv = invoices.get_invoice(session, business.id, 1)
    assert inv.status == "draft"  # nothing issued or sent until a human approves
    assert approvals.approve(session, business, pending["id"], pending["token"]).status == "executed"
    assert inv.status == "issued"


def test_agent_gets_error_instead_of_guessed_rate(session, business, local_customer):
    session.commit()
    model = ScriptedModel(script=[
        call("calculate_gst", {"amount": 1000, "hsn_code": "998311"}, "c1"),
        call("propose_tax_rate", {"hsn_code": "998311", "rate": 18, "description": "Consulting"}, "c2"),
        AIMessage(content="I've asked you to confirm 18% for SAC 998311."),
    ])
    out = chat(business.id, "GST on 1000 consulting? It's 18%", graph=build_finance_graph(model))
    unknown, proposed = tool_results(model)
    assert "No GST rate on record" in unknown["error"]
    assert proposed["status"] == "awaiting_owner_confirmation"
    assert out["pending_approvals"][0]["action_type"] == "set_hsn_rate"


def test_conversation_memory_is_per_business_thread(session, business):
    session.commit()
    model = ScriptedModel(script=[AIMessage(content="first"), AIMessage(content="second")])
    graph = build_finance_graph(model, checkpointer=InMemorySaver())
    first = chat(business.id, "hello", graph=graph)
    chat(business.id, "again", thread_id=first["thread_id"], graph=graph)
    assert [m.content for m in model.seen[-1] if m.type == "human"] == ["hello", "again"]


def test_chat_history_survives_a_restart(session, business, tmp_path):
    session.commit()
    url = f"sqlite:///{(tmp_path / 'history.db').as_posix()}"
    before = ScriptedModel(script=[AIMessage(content="Noted: ₹118,000 due.")])
    first = chat(business.id, "remember invoice 7", graph=build_finance_graph(before, make_checkpointer(url)))
    assert first["reply"] == "Noted: ₹1,18,000 due."  # Indian grouping applied to the final answer

    # "Restart": fresh connection and graph on the same database file.
    after = ScriptedModel(script=[AIMessage(content="ok")])
    chat(business.id, "what did I ask?", first["thread_id"], graph=build_finance_graph(after, make_checkpointer(url)))
    assert [m.content for m in after.seen[-1] if m.type == "human"] == ["remember invoice 7", "what did I ask?"]


def test_sqlite_history_lives_in_its_own_file(tmp_path):
    saver = make_checkpointer(f"sqlite:///{(tmp_path / 'archon.db').as_posix()}")
    [(_, _, path)] = saver.conn.execute("PRAGMA database_list").fetchall()
    assert Path(path).name == "archon_chat_history.db"


def test_concurrent_writers_wait_instead_of_failing(tmp_path):
    """A read-then-write transaction must not fail when another writer commits in between."""
    import threading

    from archon.core import db
    from archon.finance import catalog

    db.configure(f"sqlite:///{(tmp_path / 'books.db').as_posix()}")
    with db.session_scope() as s:
        biz_id = catalog.create_business(s, name="Lock Test", state_code="27").id
    errors, read_done = [], threading.Event()

    def reader_then_writer():
        try:
            with db.session_scope() as s:
                catalog.get_business(s, biz_id)  # read first...
                read_done.set()
                threading.Event().wait(0.3)
                catalog.create_customer(s, biz_id, name="A", state_code="27")  # ...then write
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def other_writer():
        read_done.wait()
        try:
            with db.session_scope() as s:
                catalog.create_customer(s, biz_id, name="B", state_code="27")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=reader_then_writer), threading.Thread(target=other_writer)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with db.session_scope() as s:
        assert sorted(c.name for c in catalog.search_customers(s, biz_id)) == ["A", "B"]


def test_postgres_url_is_routed_to_postgres_store(monkeypatch):
    import pytest

    with pytest.raises(ModuleNotFoundError, match="psycopg"):  # extra not installed in dev
        make_checkpointer("postgresql+psycopg://u:p@db.example.supabase.co:5432/postgres")


def test_only_recent_turns_are_resent(session, business):
    session.commit()
    model = ScriptedModel(script=[AIMessage(content=f"reply {i}") for i in range(6)])
    graph = build_finance_graph(model, checkpointer=InMemorySaver())
    thread = None
    for i in range(6):
        thread = chat(business.id, f"question {i}", thread, graph=graph)["thread_id"]
    sent = [m.content for m in model.seen[-1] if m.type == "human"]
    assert sent == ["question 2", "question 3", "question 4", "question 5"]
