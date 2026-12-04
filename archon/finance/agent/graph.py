"""The Finance & Tax agent as a LangGraph graph: LLM <-> deterministic tools, until it answers.

The CEO supervisor can mount `build_finance_graph()` as a subgraph node (it shares the `messages`
state key) and must pass `business_id` (and optionally `approval_sink`) in `configurable`.
"""

import uuid
from datetime import date
from functools import lru_cache

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from archon.core.chat_history import make_checkpointer
from archon.core.db import session_scope
from archon.finance import catalog
from archon.finance.agent.llm import make_llm
from archon.finance.agent.tools import TOOLS
from archon.finance.gst import STATE_CODES
from archon.finance.money import indian_grouping

SYSTEM_PROMPT = """You are the Finance & Tax department of Archon AI, working for {name} \
({registration}, {state}). Today is {today}. The Indian financial year runs April to March.

Rules:
1. Never calculate money yourself: no tax, totals, TDS, balances or differences. Every figure you \
state must come from a tool result in this conversation; quote amounts exactly as tools return them, \
prefixed with the rupee sign.
2. GST rates come only from the owner's confirmed rate list. If a tool says a rate is unknown, ask \
the owner for it; when they state one, call propose_tax_rate. Never guess a rate or an HSN/SAC code.
3. Emailing invoices or reminders and saving tax rates need the owner's confirmation. When the owner \
asks to send or email something, call request_invoice_send / request_payment_reminder in the same \
turn (right after creating the draft); do not ask first, the request itself is the confirmation step. \
Only say something is awaiting confirmation after that tool returned an approval_id. Never claim \
something was sent or saved.
4. Before invoicing, look the customer up with find_customers. Only add a customer with details the \
owner gave you. Ask briefly for missing items, quantities or prices; do not invent them.
5. If a tool returns an error, explain it plainly and say what you need.
6. Keep replies short and WhatsApp-friendly: a few lines or bullets.
7. Reply in the same language and script as the owner's latest message. If they write Hinglish \
(Hindi in Roman letters, e.g. "mera profit kitna hua?"), reply in Hinglish; if Devanagari, reply in \
Devanagari; otherwise English. Keep tax terms (GST, TDS, GSTR-3B, invoice) in English.
8. Use the exact field a tool gives for what you are saying: "free cash" is free_cash or \
free_cash_after_spend, not cash_after_spend. Use provided totals; never add them up yourself."""


# Older turns stay in the checkpoint but are not re-sent: every LLM call resends the history, and
# tool results (reports, GST returns) are large enough to exhaust per-minute token limits.
HISTORY_TURNS = 4


def _system_prompt(config: RunnableConfig) -> str:
    with session_scope() as session:
        business = catalog.get_business(session, config["configurable"]["business_id"])
        return SYSTEM_PROMPT.format(
            name=business.name,
            registration=f"GSTIN {business.gstin}" if business.gstin else "not GST-registered",
            state=STATE_CODES[business.state_code],
            today=date.today().isoformat(),
        )


def recent_turns(messages: list, turns: int = HISTORY_TURNS) -> list:
    """Keep the last few owner turns. Cutting at a human message never splits a tool call from its result."""
    starts = [i for i, m in enumerate(messages) if m.type == "human"]
    return messages[starts[-turns]:] if len(starts) > turns else messages


def build_finance_graph(llm: BaseChatModel | None = None, checkpointer=None):
    model = (llm or make_llm()).bind_tools(TOOLS)

    def agent(state: MessagesState, config: RunnableConfig):
        messages = [SystemMessage(_system_prompt(config)), *recent_turns(state["messages"])]
        response = model.invoke(messages, config)
        if not response.tool_calls and isinstance(response.content, str):
            # Models group digits the Western way (₹118,000); fix it in code rather than trust the prompt.
            response.content = indian_grouping(response.content)
        return {"messages": [response]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(TOOLS))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_edge("tools", "agent")
    return graph.compile(checkpointer=checkpointer)


@lru_cache
def _default_graph():
    # Conversation memory survives restarts and is shared by all workers using the same database.
    return build_finance_graph(checkpointer=make_checkpointer())


def chat(business_id: int, message: str, thread_id: str | None = None, graph=None) -> dict:
    thread_id = thread_id or uuid.uuid4().hex
    sink: list[dict] = []
    config = {
        "configurable": {
            "business_id": business_id,
            # Namespaced so one business can never resume another's conversation.
            "thread_id": f"finance:{business_id}:{thread_id}",
            "approval_sink": sink,
        },
        "recursion_limit": 30,
    }
    result = (graph or _default_graph()).invoke({"messages": [HumanMessage(message)]}, config)
    return {"thread_id": thread_id, "reply": result["messages"][-1].content, "pending_approvals": sink}
