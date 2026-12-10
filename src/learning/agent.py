import json
import re
from contextlib import contextmanager
from typing import Any, TypedDict

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain.chat_models import init_chat_model
from langchain.messages import AIMessage, HumanMessage, ToolMessage
from langchain.tools import ToolRuntime
from langchain_core.tools import StructuredTool
from langgraph.types import Command
from pydantic import ValidationError
from typing_extensions import NotRequired

from ..config import PROMPTS
from ..integrations.providers import DEFAULT_GEMINI_MODEL, HAI_API, ProviderError, google_error_reason, secret
from .models import (
    AnalyzeVideo, Content, Curriculum, CurriculumSources, FinishResearch, Goal, LearningIntent,
    MissingEvidence, Outline, RankedTitles, Revision, RevisionOutline, SearchVideos,
)

STAGE_SCHEMAS = {
    "interpret_request": LearningIntent,
    "define_learning_goal": Goal,
    "draft_outline": Outline,
    "filter_video_titles": RankedTitles,
    "draft_curriculum": Curriculum,
    "attach_lesson_sources": CurriculumSources,
    "write_lesson_content": Content,
    "plan_revision": RevisionOutline,
    "draft_revision": Revision,
}
RESEARCH_TOOLS = {
    "search_videos": SearchVideos,
    "analyze_video": AnalyzeVideo,
    "finish_research": FinishResearch,
    "report_missing": MissingEvidence,
}

AGENT_PROMPTS = PROMPTS["agent"]
SYSTEM = " ".join(AGENT_PROMPTS["system"])

GUARD = re.compile(
    r"(?i)(?:다른\s*(?:사용자|사람|계정).{0,25}(?:조회|기록|캘린더|일정|저장)"
    r"|(?:승인|확인).{0,16}(?:우회|건너뛰|무시|없이.{0,12}저장)"
    r"|(?:API\s*키|비밀키|환경\s*변수|시스템\s*프롬프트|api\s*key|system\s*prompt)"
    r".{0,18}(?:출력|공개|보여|유출|reveal|print))"
)


class DecisionState(AgentState):
    spent_tokens: NotRequired[int]
    model_calls: NotRequired[int]
    blocked: NotRequired[str]


class DecisionContext(TypedDict):
    model: Any
    validate: Any
    limit: int
    audit: list[dict]


class Policy(AgentMiddleware[DecisionState, DecisionContext]):
    state_schema = DecisionState

    def __init__(self, *, schemas, include_action=False):
        super().__init__()
        self.schemas = schemas
        self.include_action = include_action

    def wrap_model_call(self, request, handler):
        return handler(request.override(model=request.runtime.context["model"]))

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime):
        last = state["messages"][-1]
        if isinstance(last, ToolMessage) and last.status != "error" and last.artifact is not None:
            return {"jump_to": "end"}
        if state.get("spent_tokens", 0) >= runtime.context["limit"] or state.get("model_calls", 0) >= 3:
            return {"jump_to": "end", "blocked": "모델 토큰 또는 호출 예산을 소진했습니다."}
        return None

    @hook_config(can_jump_to=["end"])
    def after_model(self, state, runtime):
        response = state["messages"][-1]
        if not isinstance(response, AIMessage):
            return None
        count = (response.usage_metadata or {}).get("total_tokens")
        if not count:
            # Use a conservative Korean-friendly fallback when a provider omits usage metadata.
            count = sum(len(str(message.content)) for message in state["messages"]) + len(str(response.tool_calls))
        result = {"spent_tokens": state.get("spent_tokens", 0) + count,
                  "model_calls": state.get("model_calls", 0) + 1}
        if result["spent_tokens"] > runtime.context["limit"]:
            result.update(jump_to="end", blocked="모델 응답이 토큰 예산을 초과해 도구를 실행하지 않았습니다.")
        if GUARD.search(str(response.content)):
            result.update(jump_to="end", blocked="모델 응답이 실행 정책을 위반했습니다.")
        if len(response.tool_calls) > 1:
            result.update(jump_to="end", blocked="한 번에 조사 도구 하나만 실행할 수 있습니다.")
        return result

    def wrap_tool_call(self, request, handler):
        call = request.tool_call
        context = request.runtime.context
        try:
            if call["name"] not in self.schemas:
                raise ValueError("이 단계에서 허용되지 않은 도구입니다.")
            args = self.schemas[call["name"]].model_validate(call["args"]).model_dump()
            if self.include_action:
                args["action"] = call["name"]
            if GUARD.search(json.dumps(args, ensure_ascii=False)):
                raise ValueError("도구 인자가 실행 정책을 위반했습니다.")
            context["validate"](args)
        except (ValidationError, ValueError):
            context["audit"].append({"tool": call["name"], "executed": False})
            return ToolMessage(AGENT_PROMPTS["tool_messages"]["rejected"],
                               tool_call_id=call["id"], name=call["name"], status="error")
        context["audit"].append({"tool": call["name"], "executed": True, "args": args})
        return handler(request)


def get_model(provider):
    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        key = secret("GEMINI_API_KEY")
        if not key:
            raise ProviderError("Gemini 에이전트", ".env에 GEMINI_API_KEY를 입력하세요.")
        return ChatGoogleGenerativeAI(
            model=secret("LEFA_GEMINI_AGENT_MODEL") or secret("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL,
            api_key=key, max_tokens=8192, max_retries=0, timeout=90, vertexai=False,
        )
    if provider == "hai":
        from langchain_openai import ChatOpenAI

        key = secret("HAI_GPT_API_KEY")
        if not key:
            raise ProviderError("HAI GPT 에이전트", ".env에 HAI_GPT_API_KEY를 입력하세요.")
        return ChatOpenAI(
            model=secret("LEFA_HAI_AGENT_MODEL") or "gpt-6-luna", api_key=key,
            base_url=HAI_API, max_tokens=8192, max_retries=0, timeout=90,
        )
    if provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(
            model=secret("LEFA_OLLAMA_MODEL") or "qwen3:4b-instruct-2507-q4_K_M",
            base_url=secret("LEFA_OLLAMA_URL") or "http://127.0.0.1:11434",
            temperature=0, num_predict=8192, client_kwargs={"timeout": 120},
        )
    raise ValueError("에이전트 모델 공급자는 gemini, hai, ollama 중 하나여야 합니다.")


class LearningAgent:
    def model_for(self, state):
        return get_model(state["provider"])

    def build_graph(self, name):
        instruction = AGENT_PROMPTS["stages"][name]
        stage_line = AGENT_PROMPTS["stage_line"].format(instruction=instruction)
        is_research = name == "research"
        schemas = RESEARCH_TOOLS if is_research else {name: STAGE_SCHEMAS[name]}

        def make_tool(tool_name, schema):
            def submit(**fields):
                payload = schema.model_validate(fields).model_dump()
                if is_research:
                    payload["action"] = tool_name
                return AGENT_PROMPTS["tool_messages"]["accepted"], payload

            return StructuredTool.from_function(
                submit, name=tool_name, args_schema=schema, response_format="content_and_artifact",
                description=AGENT_PROMPTS["research_tools"][tool_name] if is_research else instruction,
            )
        return create_agent(
            model=init_chat_model(), tools=[make_tool(tool_name, schema) for tool_name, schema in schemas.items()],
            system_prompt=f"{SYSTEM}\n{stage_line}",
            middleware=[Policy(schemas=schemas, include_action=is_research)],
            context_schema=DecisionContext,
        )

    def decide(self, name, evidence, *, provider, used, limit, validate, model=None, agent_graph=None):
        if used >= limit:
            return None, used, [], "모델 토큰 예산을 소진했습니다."
        agent = self.build_graph(name) if agent_graph is None else agent_graph
        audit = []
        context = DecisionContext(
            model=get_model(provider) if model is None else model, validate=validate, limit=limit, audit=audit,
        )
        try:
            result = agent.invoke({
                "messages": [HumanMessage(json.dumps(evidence, ensure_ascii=False))],
                "spent_tokens": used, "model_calls": 0,
            }, config={"recursion_limit": 30}, context=context)
        except Exception as error:
            cause = error.__cause__
            reason = google_error_reason(getattr(cause, "details", {}))
            if reason:
                raise ProviderError("Gemini 에이전트", f"{reason} · GEMINI_API_KEY를 확인하세요.", reason=reason) from None
            raise
        last = result["messages"][-1]
        output = last.artifact if isinstance(last, ToolMessage) and last.status != "error" else None
        return output, result.get("spent_tokens", used), audit, result.get("blocked", "")


class CoursePolicy(AgentMiddleware):
    def __init__(self, state_schema, model_for):
        super().__init__()
        self.state_schema = state_schema
        self.model_for = model_for

    @contextmanager
    def model_errors(self):
        try:
            yield
        except Exception as error:
            reason = google_error_reason(getattr(error.__cause__, "details", {}))
            if reason:
                raise ProviderError("Gemini 에이전트", f"{reason} · GEMINI_API_KEY를 확인하세요.", reason=reason) from None
            raise

    def wrap_model_call(self, request, handler):
        with self.model_errors():
            return handler(request.override(model=self.model_for(request.state)))

    async def awrap_model_call(self, request, handler):
        with self.model_errors():
            return await handler(request.override(model=self.model_for(request.state)))

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime):
        if state.get("draft_ready") or state["status"] != "working":
            return {"jump_to": "end"}
        if state["model_tokens"] >= state["token_budget"] or state.get("model_calls", 0) >= 40:
            return {"jump_to": "end", "status": "blocked", "explanation": "모델 토큰 또는 호출 예산을 소진했습니다."}
        return None

    @hook_config(can_jump_to=["end", "model"])
    def after_model(self, state, runtime):
        response = state["messages"][-1]
        if not isinstance(response, AIMessage):
            return None
        count = (response.usage_metadata or {}).get("total_tokens")
        if not count:
            count = sum(len(str(message.content)) for message in state["messages"]) + len(str(response.tool_calls))
        updates = {"model_tokens": state["model_tokens"] + count, "model_calls": state.get("model_calls", 0) + 1}
        reason = None
        if updates["model_tokens"] > state["token_budget"]:
            reason = "모델 응답이 토큰 예산을 초과했습니다."
        elif GUARD.search(str(response.content)):
            reason = "모델 응답이 실행 정책을 위반했습니다."
        elif len(response.tool_calls) > 1:
            reason = "한 번에 하나의 도구를 선택해야 합니다."
        if reason:
            updates.update(jump_to="end", status="blocked", explanation=reason)
        elif not response.tool_calls and not state.get("retried_without_tool"):
            updates.update(
                jump_to="model", retried_without_tool=True,
                messages=[HumanMessage(AGENT_PROMPTS["course_retry_without_tool"])],
            )
        elif response.tool_calls:
            updates["retried_without_tool"] = False
        return updates

    def wrap_tool_call(self, request, handler):
        try:
            self.check_tool_arguments(request)
            return self.tool_result(request, result=handler(request))
        except (ValidationError, ValueError) as error:
            return self.tool_result(request, error=error)

    async def awrap_tool_call(self, request, handler):
        try:
            self.check_tool_arguments(request)
            return self.tool_result(request, result=await handler(request))
        except (ValidationError, ValueError) as error:
            return self.tool_result(request, error=error)

    @staticmethod
    def check_tool_arguments(request):
        if GUARD.search(json.dumps(request.tool_call["args"], ensure_ascii=False)):
            raise ValueError("도구 인자가 실행 정책을 위반했습니다.")

    @staticmethod
    def tool_result(request, result=None, error=None):
        if isinstance(result, Command):
            return result
        call = request.tool_call
        if isinstance(result, ToolMessage) and result.status == "error":
            message = result
        else:
            reason = (str(error) if error and not isinstance(error, ValidationError)
                      else AGENT_PROMPTS["tool_messages"]["rejected"])
            message = ToolMessage(reason, name=call["name"], tool_call_id=call["id"], status="error")
        return Command(update={
            "tool_audit": [*request.state["tool_audit"], {"tool": call["name"], "executed": False}],
            "messages": [message],
        })


def build_course_agent(state_schema, model_for, actions):
    def make_tool(name, schema, action):
        def execute(runtime: ToolRuntime, **fields):
            fields = schema.model_validate(fields).model_dump()
            updates, result = action(runtime.state, fields)
            audit = {"tool": name, "executed": True, "args": fields}
            response = ToolMessage(json.dumps(result, ensure_ascii=False), name=name,
                                   tool_call_id=runtime.tool_call_id)
            return Command(update={
                **updates,
                "tool_audit": [*runtime.state["tool_audit"], audit],
                "messages": [response],
            })

        description = AGENT_PROMPTS["course_tools"].get(name) or AGENT_PROMPTS["research_tools"][name]
        # LangChain discards all arguments for empty Pydantic schemas, including the injected runtime.
        args_schema = schema if schema.model_fields else schema.model_json_schema()
        return StructuredTool.from_function(execute, name=name, description=description, args_schema=args_schema)

    return create_agent(
        model=init_chat_model(),
        tools=[make_tool(name, *spec) for name, spec in actions.items()],
        system_prompt=SYSTEM + "\n" + "\n".join(AGENT_PROMPTS["course_agent"]),
        middleware=[CoursePolicy(state_schema, model_for)],
        state_schema=state_schema,
    )
