from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from .config import env

HAI_API = "https://factchat-cloud.mindlogic.ai/v1/gateway"
DEFAULT_OLLAMA = "qwen3:4b-instruct-2507-q4_K_M"


def context_value(runtime, key, default):
    value = (getattr(runtime, "context", None) or {}).get(key)
    return default if value is None else value


def provider(runtime):
    return context_value(runtime, "provider", env("LEFA_AGENT_PROVIDER", "hai"))


def token_budget(runtime):
    return int(context_value(runtime, "token_budget", env("LEFA_TOKEN_BUDGET", "300000")))


def ollama(model=None):
    return ChatOllama(model=model or env("LEFA_OLLAMA_MODEL", DEFAULT_OLLAMA), temperature=0, num_predict=2048, num_ctx=int(env("LEFA_OLLAMA_NUM_CTX", "8192")),
                      base_url=env("LEFA_OLLAMA_URL", "http://127.0.0.1:11434"), client_kwargs={"timeout": 120})


def get_model(name):
    if name == "ollama":
        return ollama()
    if name == "hai":
        if not env("HAI_GPT_API_KEY"):
            raise RuntimeError("HAI GPT 모델 · .env에 HAI_GPT_API_KEY를 입력하세요.")
        return ChatOpenAI(model=env("LEFA_HAI_AGENT_MODEL", "gpt-6-luna"), api_key=env("HAI_GPT_API_KEY"),
                          base_url=HAI_API, max_tokens=4096, max_retries=0, timeout=90)
    raise ValueError("provider는 hai 또는 ollama여야 합니다.")


def guard_model():
    return ollama(env("LEFA_GUARD_MODEL") or None)


def tokens_of(message):
    """Provider usage when available, otherwise a rough length-based estimate (Korean ≈ 1 token/char)."""
    usage = getattr(message, "usage_metadata", None) or {}
    return usage.get("total_tokens") or len(str(message.content))
