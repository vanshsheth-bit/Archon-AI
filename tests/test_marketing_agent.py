"""Marketing agent wiring with ScriptedModel: tool routing, affordability check, and token isolation."""

import json

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from archon.core.chat_history import make_checkpointer
from archon.finance import expenses
from archon.marketing import approvals, brand, campaigns
from archon.marketing.agent.graph import build_marketing_graph, chat


class ScriptedModel(BaseChatModel):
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


def test_marketing_agent_checks_affordability_and_gates_launch(session, business):
    expenses.add_capital(session, business, amount="150000")
    brand.create_offer(session, business.id, name="Annual Care", price="12000")
    session.commit()

    model = ScriptedModel(script=[
        call("get_brand_and_offers", {}, "c1"),
        call("check_campaign_affordability", {"amount": 20000, "purpose": "Diwali Instagram Ads"}, "c2"),
        call(
            "create_campaign_draft",
            {"name": "Diwali Ads", "channel": "instagram", "budget": 20000, "offer_id": 1},
            "c3",
        ),
        call("request_campaign_launch", {"campaign_id": 1}, "c4"),
        AIMessage(content="Campaign drafted for ₹20000 and waiting for your confirmation."),
    ])
    graph = build_marketing_graph(model, checkpointer=InMemorySaver())
    out = chat(business.id, "Launch a 20k Diwali Instagram campaign for Annual Care", graph=graph)

    offers_res, afford_res, draft_res, launch_res = tool_results(model)
    assert offers_res["active_offers"][0]["name"] == "Annual Care"
    assert afford_res["verdict"] == "affordable"
    assert draft_res["status"] == "draft"
    assert launch_res["status"] == "awaiting_owner_confirmation"
    assert out["reply"] == "Campaign drafted for ₹20,000 and waiting for your confirmation."

    [pending] = out["pending_approvals"]
    prompt_text = "".join(str(m.content) for msgs in model.seen for m in msgs)
    assert pending["token"] not in prompt_text

    session.expire_all()
    camp = campaigns.get_campaign(session, business.id, 1)
    assert camp.status == "draft"
    assert approvals.approve(session, business, pending["id"], pending["token"]).status == "executed"
    assert camp.status == "active"


def test_marketing_agent_blocks_pdf_and_isolates_threads(session, business, tmp_path):
    session.commit()
    url = f"sqlite:///{(tmp_path / 'mkt_history.db').as_posix()}"
    model = ScriptedModel(script=[
        call("create_content_draft", {"channel": "whatsapp", "body": "Sale!", "media_format": "pdf"}, "c1"),
        AIMessage(content="PDFs are not allowed for WhatsApp ads; I will prepare plain text instead."),
        AIMessage(content="Sure, here is the Instagram caption."),
    ])
    graph = build_marketing_graph(model, checkpointer=make_checkpointer(url))
    first = chat(business.id, "Make a WhatsApp ad PDF", graph=graph)
    [err] = tool_results(model)
    assert "not allowed" in err["error"]

    second = chat(business.id, "Now write an Instagram caption", thread_id=first["thread_id"], graph=graph)
    assert [m.content for m in model.seen[-1] if m.type == "human"] == [
        "Make a WhatsApp ad PDF",
        "Now write an Instagram caption",
    ]
    assert "Instagram" in second["reply"]
