import os

from langchain_core.language_models import BaseChatModel

from archon.core.config import get_settings


class LLMNotConfigured(RuntimeError):
    pass


def make_llm(model: str | None = None) -> BaseChatModel:
    """Chat model via LiteLLM, so any provider (or a LiteLLM proxy) works by changing FINANCE_MODEL."""
    import litellm
    from langchain_litellm import ChatLiteLLM

    litellm.suppress_debug_info = True  # otherwise every rate-limit retry prints a "Give Feedback" banner
    settings = get_settings()
    model = model or settings.finance_model
    provider_env = f"{model.split('/', 1)[0].upper()}_API_KEY"
    if not (settings.llm_api_key or settings.llm_api_base or os.environ.get(provider_env)):
        raise LLMNotConfigured(f"Set LLM_API_KEY (or {provider_env}) to use the finance agent with {model}")
    return ChatLiteLLM(
        model=model,
        api_key=settings.llm_api_key,
        api_base=settings.llm_api_base,
        temperature=0,
        # One owner message can take several LLM calls; free tiers (Groq: 8k tokens/min) need backoff.
        max_retries=6,
    )
