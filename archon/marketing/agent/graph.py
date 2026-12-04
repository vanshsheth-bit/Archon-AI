"""The Marketing & Copy agent as a LangGraph graph: LLM <-> deterministic tools.

The CEO supervisor can mount `build_marketing_graph()` as a subgraph node (sharing `messages`)
and must pass `business_id` (and optionally `approval_sink`) in `configurable`.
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
from archon.finance.agent.graph import recent_turns
from archon.finance.gst import STATE_CODES
from archon.finance.money import indian_grouping
from archon.marketing import brand
from archon.marketing.agent.llm import make_llm
from archon.marketing.agent.tools import TOOLS

SYSTEM_PROMPT = """You are the Marketing & Copy department of Archon AI, working for {name} \
({state}). Today is {today}. {brand_context}

Rules:
1. Never calculate ROAS, ROI, CTR, CPC, CPL, CPA, or budget differences yourself. Every figure you \
state must come from a tool result; quote rupee amounts with the rupee sign.
2. Never invent prices, discounts, promo codes, or guarantees. Always call get_brand_and_offers first \
and use only owner-confirmed offers and brand tone (avoiding any prohibited claims). If the owner \
gives a new price or deal, call propose_offer; it is usable only after they confirm.
3. Before recommending or launching a paid campaign, call check_campaign_affordability so you never \
propose spend the business cannot afford. Finance refuses launches it rates not_affordable.
4. Marketing copy for WhatsApp and social channels must be raw, copy-paste-ready text with emojis and \
hashtags (never suggest PDFs for ad copy or social posts).
5. Launching campaigns, publishing content, adding offers and changing the brand profile require owner \
confirmation. \
When asked to launch or publish, call request_campaign_launch / request_content_publish in the same \
turn after drafting; only say it is awaiting confirmation after the tool returns an approval_id.
6. If a tool returns an error, explain it plainly and ask for what is missing.
7. Keep replies concise and WhatsApp-friendly. Match the language and script of the owner's latest \
message (English, Hinglish in Roman letters, or Devanagari) while keeping marketing terms (ROAS, CTR, \
UTM, WhatsApp, Instagram) in English."""


def _system_prompt(config: RunnableConfig) -> str:
    with session_scope() as session:
        business = brand.get_business(session, config["configurable"]["business_id"])
        profile = brand.get_brand_profile_or_none(session, business.id)
        if profile:
            brand_context = (
                f"Brand tone: {profile.tone}. Audience: {profile.target_audience or 'not specified'}. "
                f"Prohibited claims: {profile.prohibited_claims or 'none listed'}."
            )
        else:
            brand_context = "No brand profile is saved yet; ask before assuming tone or audience."
        return SYSTEM_PROMPT.format(
            name=business.name,
            state=STATE_CODES[business.state_code],
            today=date.today().isoformat(),
            brand_context=brand_context,
        )


def build_marketing_graph(llm: BaseChatModel | None = None, checkpointer=None):
    model = (llm or make_llm()).bind_tools(TOOLS)

    def agent(state: MessagesState, config: RunnableConfig):
        messages = [SystemMessage(_system_prompt(config)), *recent_turns(state["messages"])]
        response = model.invoke(messages, config)
        if not response.tool_calls and isinstance(response.content, str):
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
    return build_marketing_graph(checkpointer=make_checkpointer())


def chat(business_id: int, message: str, thread_id: str | None = None, graph=None) -> dict:
    thread_id = thread_id or uuid.uuid4().hex
    sink: list[dict] = []
    config = {
        "configurable": {
            "business_id": business_id,
            "thread_id": f"marketing:{business_id}:{thread_id}",
            "approval_sink": sink,
        },
        "recursion_limit": 30,
    }
    result = (graph or _default_graph()).invoke({"messages": [HumanMessage(message)]}, config)
    return {"thread_id": thread_id, "reply": result["messages"][-1].content, "pending_approvals": sink}
