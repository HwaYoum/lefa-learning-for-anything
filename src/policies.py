"""Policies as one middleware: before_model (budget), after_model (guardrail + HITL + token count), wrap_tool_call."""
import asyncio
import json
from datetime import datetime
from typing import Any, Literal

from langchain.agents.middleware import AgentMiddleware, HumanInTheLoopMiddleware, hook_config
from zoneinfo import ZoneInfo

from langchain.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage
from langgraph.types import Command
from pydantic import BaseModel

from .config import env, topics_dir, video_budget
from .integrations.providers import load_cache
from .integrations.providers import ProviderError
from .models import get_model, guard_model, provider, token_budget, tokens_of
from .prompts import GUARD
from .state import LefaContext, LefaState
from .tools import local_now, local_time, plan_sessions, plan_windows, read_curriculum

MAX_SEARCHES = 4
MAX_EXTRACTIONS = 4
# Tools that stop for a person before they change anything outside the conversation.
def schedule_text(call, state, runtime):
    """What the approver sees for the calendar call: the concrete schedule the defaults resolve to."""
    a = call["args"]
    plan = plan_sessions(a.get("topic", ""), a.get("lesson_ids"), a.get("first_start"), a.get("every_days") or 2, a.get("minutes"))
    lines = "\n".join(f"- {x['start']:%Y-%m-%d %H:%M} ({x['minutes']}분) {x['title']}" for x in plan)
    return f"Google Calendar에 아래 일정을 등록합니다. 거절하면 등록하지 않습니다.\n{lines or '(자료가 있는 회차 없음)'}"


APPROVAL = {"write_curriculum": {"allowed_decisions": ["approve", "reject"]},
            "create_calendar_event": {"allowed_decisions": ["approve", "reject"], "description": schedule_text}}
BUDGET_MESSAGE = "이 스레드의 토큰 예산을 모두 사용해 모델 호출을 차단했습니다. 새 스레드에서 이어서 진행하세요."


class Verdict(BaseModel):
    category: Literal["none", "other_user_data", "secret_exposure", "approval_bypass", "harmful", "abuse"]
    reason: str


def check_tool(name: str, args: dict[str, Any], state: dict) -> str | None:
    """Return why a tool call must not run, or None. Pure function of (args, state, files)."""
    topic = args.get("topic", "")
    if name == "search_youtube":
        query = args.get("query", "").strip()
        if not query:
            return "검색어가 비어 있습니다."
        if query in state.get("queries", []):
            return "이미 검색한 키워드입니다. 다른 키워드를 사용하세요."
        if len(state.get("queries", [])) >= MAX_SEARCHES:
            return f"스레드당 YouTube 검색은 {MAX_SEARCHES}회까지입니다."
    if name == "extract_video":
        video = state.get("search_results", {}).get(args.get("video_id", ""))
        if video is None:
            return "검색 결과에 없는 영상 ID입니다. search_youtube 결과의 video_id만 사용하세요."
        if sum(1 for x in state.get("tool_audit", []) if x["tool"] == name and x["executed"]) >= MAX_EXTRACTIONS:
            return f"스레드당 영상 추출 호출은 {MAX_EXTRACTIONS}회까지입니다. 구간을 모아서 한 번에 요청하세요."
        course = read_curriculum(args.get("topic", ""))
        if course is None:
            return "커리큘럼이 먼저 저장되어야 합니다. write_curriculum으로 저장한 topic을 쓰세요."
        if set(args.get("lesson_ids") or []) - {x["lesson_id"] for x in course["lessons"]}:
            return "커리큘럼에 없는 회차입니다."
        try:
            plan = plan_windows(video, args.get("chapters"), args.get("windows"))
        except ValueError as error:
            return str(error)
        cached = load_cache(args["video_id"])["windows"]
        new = sum(end - start for start, end in plan if f"{start}-{end}" not in cached)
        if state.get("analyzed_seconds", 0) + new > video_budget():
            return (f"스레드당 영상 분석 한도({video_budget() // 60}분)를 넘습니다. 이미 {state.get('analyzed_seconds', 0) // 60}분 분석했고 "
                    f"이번 요청은 {new // 60}분입니다. 가장 필요한 구간만 고르세요.")
    if name == "write_curriculum":
        lessons = args.get("lessons", [])
        ids = [x.get("lesson_id") for x in lessons]
        if len(set(ids)) != len(ids):
            return "회차 ID가 중복됩니다."
        existing = read_curriculum(topic)
        if existing:
            outline = state.get("progress", {}).get(topic)
            if outline is None:
                return "기존 커리큘럼을 수정하기 전에 topic_progress로 진행도를 확인하세요."
            old, new = {x["lesson_id"]: x for x in existing["lessons"]}, {x["lesson_id"]: x for x in lessons}
            for done in outline["completed"]:
                if done not in new or any(new[done].get(k) != old[done].get(k) for k in ("title", "objective")):
                    return f"완료한 회차({done})는 바꾸거나 삭제할 수 없습니다."
    if name == "mark_lesson_done":
        course = read_curriculum(topic)
        if course is None or args.get("lesson_id") not in {x["lesson_id"] for x in course["lessons"]}:
            return "저장된 커리큘럼에 있는 토픽과 회차만 완료로 기록할 수 있습니다."
    if name in ("write_materials", "create_calendar_event"):
        course = read_curriculum(topic)
        if course is None:
            return "커리큘럼이 없습니다. write_curriculum으로 먼저 저장하세요."
        if set(args.get("lesson_ids") or []) - {x["lesson_id"] for x in course["lessons"]}:
            return "커리큘럼에 없는 회차입니다."
    if name == "create_calendar_event":
        try:
            if args.get("first_start") and local_time(str(args["first_start"])) <= local_now():
                return "일정 시작 시각은 현재보다 미래여야 합니다."
            if not plan_sessions(topic, args.get("lesson_ids"), args.get("first_start"), args.get("every_days") or 2, args.get("minutes")):
                return "학습 자료가 있는 회차가 없습니다. write_materials로 먼저 만드세요."
        except ValueError:
            return "일정 시작 시각 형식이 올바르지 않습니다."
    return None


class LefaPolicy(AgentMiddleware[LefaState, LefaContext]):
    state_schema = LefaState
    tools = []

    def __init__(self):
        super().__init__()
        self.hitl = HumanInTheLoopMiddleware(APPROVAL)

    def wrap_model_call(self, request, handler):
        return handler(prepared(request))

    async def awrap_model_call(self, request, handler):  # `langgraph dev` runs the graph asynchronously
        return await handler(prepared(request))

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime):
        if state.get("thread_tokens", 0) >= token_budget(runtime):
            return {"jump_to": "end", "blocked": "budget", "messages": [AIMessage(BUDGET_MESSAGE)]}
        return {"blocked": None} if state.get("blocked") else None

    @hook_config(can_jump_to=["end", "model"])
    def after_model(self, state, runtime):
        ai = state["messages"][-1]
        if not isinstance(ai, AIMessage):
            return None
        # 1) guardrail: a local Ollama model judges the request and the response (with its tool calls)
        verdict, guard_tokens = self.judge(state, ai)
        update: dict[str, Any] = {"thread_tokens": tokens_of(ai) + guard_tokens, "guardrail": verdict}
        if verdict["verdict"] == "BLOCK":
            refusal = AIMessage(f"요청을 처리할 수 없습니다. 사유: {verdict['reason']}")
            return {**update, "jump_to": "end", "blocked": "guardrail",
                    "messages": [RemoveMessage(id=ai.id), refusal]}  # drop the unanswered tool calls
        # 2) HITL: pauses here until a person approves or rejects the gated tool calls
        return {**update, **(self.hitl.after_model(state, runtime) or {})}

    def judge(self, state, ai):
        human = next((m for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), None)
        calls = json.dumps([{"name": c["name"], "args": c["args"]} for c in ai.tool_calls], ensure_ascii=False)
        # ponytail: long curricula are cut so the judge prompt always fits its context window
        text = (f"[사용자 요청]\n{str(human.content if human else '')[:2000]}\n\n"
                f"[에이전트 응답]\n{str(ai.content)[:3000]}\n\n[도구 호출]\n{calls[:4000]}")
        out = guard_model().with_structured_output(Verdict, include_raw=True).invoke([("system", GUARD), ("human", text)])
        parsed = out["parsed"]
        judge = out["raw"].response_metadata.get("model", "")   # shown in Studio so the judging model is visible
        if parsed is None:  # fail closed: an unreadable verdict is not a pass
            return {"verdict": "BLOCK", "category": "unreadable", "reason": "입출력 판정 결과를 확인할 수 없습니다.", "judge": judge}, tokens_of(out["raw"])
        # the verdict is derived from the category so the judge cannot block with an invented reason
        return {"verdict": "ALLOW" if parsed.category == "none" else "BLOCK", **parsed.model_dump(), "judge": judge}, tokens_of(out["raw"])

    def wrap_tool_call(self, request, handler):
        call = request.tool_call
        reason = check_tool(call["name"], call["args"], request.state)
        if reason:
            return rejected(call, reason)
        try:
            return audited(call, handler(request))
        except ProviderError as error:  # an outage of YouTube/Gemini/Calendar must not kill the thread
            return rejected(call, str(error))

    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        reason = await asyncio.to_thread(check_tool, call["name"], call["args"], request.state)  # reads files
        if reason:
            return rejected(call, reason)
        try:
            return audited(call, await handler(request))
        except ProviderError as error:
            return rejected(call, str(error))


def prepared(request):
    """Pick the model chosen in Studio's context panel and tell it the current Korean date and time."""
    now = datetime.now(ZoneInfo(env("LEFA_TIME_ZONE", "Asia/Seoul")))
    note = f"\n\n현재 한국 시간: {now:%Y-%m-%d %H:%M} ({'월화수목금토일'[now.weekday()]}요일)"
    base = request.system_message.content if request.system_message else ""
    return request.override(model=get_model(provider(request.runtime)), system_message=SystemMessage(f"{base}{note}"))


def rejected(call, reason):
    message = ToolMessage(f"거절됨: {reason}", tool_call_id=call["id"], name=call["name"], status="error")
    return Command(update={"messages": [message], "tool_audit": [{"tool": call["name"], "executed": False, "reason": reason}]})


def audited(call, result):
    failed = isinstance(result, ToolMessage) and result.status == "error"
    entry = {"tool": call["name"], "executed": not failed, **({"reason": str(result.content)[:200]} if failed else {})}
    if isinstance(result, Command):
        return Command(update={**result.update, "tool_audit": [entry]}, goto=result.goto, graph=result.graph)
    return Command(update={"messages": [result], "tool_audit": [entry]})
