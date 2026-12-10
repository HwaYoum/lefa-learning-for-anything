"""State and runtime context of the agent. Everything the policies decide on lives here, so Studio shows it."""
import operator
from typing import Annotated, Any, Literal

from langchain.agents import AgentState
from typing_extensions import NotRequired, TypedDict


def merge(old, new):
    return {**(old or {}), **(new or {})}


def unique(old, new):
    return list(dict.fromkeys([*(old or []), *(new or [])]))


class LefaState(AgentState):
    # --- budget (thread scoped): every model call, guardrail call and in-tool model call adds to it ---
    thread_tokens: NotRequired[Annotated[int, operator.add]]
    # --- decisions of the policies, overwritten each time ---
    blocked: NotRequired[str | None]          # why the last run was stopped: budget / guardrail
    guardrail: NotRequired[dict[str, Any]]    # last verdict: {"verdict": "ALLOW" | "BLOCK", "reason": ...}
    # --- facts the tools learned, read by wrap_tool_call ---
    topics: NotRequired[Annotated[dict[str, Any], merge]]           # list_topics: slug -> summary
    progress: NotRequired[Annotated[dict[str, Any], merge]]         # topic_progress: slug -> outline + completed
    queries: NotRequired[Annotated[list[str], unique]]              # YouTube searches already made
    search_results: NotRequired[Annotated[dict[str, Any], merge]]   # video_id -> {title, duration}
    extracted: NotRequired[Annotated[list[str], unique]]            # video ids analysed by Gemini
    uncovered: NotRequired[Annotated[dict[str, Any], merge]]        # topic -> lessons that still have no video evidence
    analyzed_seconds: NotRequired[Annotated[int, operator.add]]     # video seconds Gemini analysed this thread
    curriculum: NotRequired[Annotated[dict[str, Any], merge]]       # slug -> lesson ids written this thread
    materials: NotRequired[Annotated[dict[str, Any], merge]]        # slug -> md files written this thread
    events: NotRequired[Annotated[list[dict], operator.add]]        # calendar events created
    tool_audit: NotRequired[Annotated[list[dict], operator.add]]    # every tool call: executed or rejected
    hitl_edited_tool_calls: NotRequired[dict[str, Any]]             # used by the HITL helper


class LefaContext(TypedDict, total=False):
    """Editable in Studio's context panel."""
    provider: Literal["hai", "ollama"]   # model of the main agent
    token_budget: int                    # tokens allowed per thread
