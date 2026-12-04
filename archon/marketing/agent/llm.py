from langchain_core.language_models import BaseChatModel

from archon.core.config import get_settings
from archon.finance.agent.llm import make_llm as make_base_llm


def make_llm(model: str | None = None) -> BaseChatModel:
    """Chat model via LiteLLM for Marketing, defaulting to MARKETING_MODEL."""
    return make_base_llm(model or get_settings().marketing_model)
