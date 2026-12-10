"""LangGraph Studio entry point: tools + policies joined by create_agent()."""
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.chat_models import init_chat_model

load_dotenv(override=True)

from .policies import LefaPolicy  # noqa: E402  (policies read the environment lazily, but keep .env loaded first)
from .prompts import SYSTEM  # noqa: E402
from .state import LefaContext  # noqa: E402
from .tools import TOOLS  # noqa: E402



def build(checkpointer=None):
    return create_agent(
        model=init_chat_model(),  # placeholder: LefaPolicy.wrap_model_call swaps in the provider chosen in the context
        tools=TOOLS,
        system_prompt=SYSTEM,
        middleware=[LefaPolicy()],
        context_schema=LefaContext,
        checkpointer=checkpointer,  # Studio (langgraph dev) supplies its own
    )


graph = build()
