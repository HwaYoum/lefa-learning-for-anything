from langchain.messages import AIMessage
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from src.learning.agent import AGENT_PROMPTS, LearningAgent
from src.learning.demo import demo_services
from src.learning.workflow import live_services, make_graph


class ScriptedModel(BaseChatModel):
    outputs: list[dict | None]
    calls: list = Field(default_factory=list)
    tokens: int = 20
    plain: str = ""
    tool_name: str = "filter_video_titles"

    @property
    def _llm_type(self):
        return "scripted-test"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        index = len(self.calls)
        self.calls.append(messages)
        value = self.outputs[min(index, len(self.outputs) - 1)]
        message = AIMessage(
            content=self.plain,
            tool_calls=[] if value is None else [{"name": self.tool_name, "args": value, "id": f"call-{index}"}],
            usage_metadata={"input_tokens": self.tokens - 1, "output_tokens": 1, "total_tokens": self.tokens},
        )
        return ChatResult(generations=[ChatGeneration(message=message)])


def decide(model, used=0, limit=100):
    def validate(args):
        if args["video_ids"] != ["SQLdemo0001"]:
            raise ValueError("실제 후보 ID만 허용합니다.")

    return LearningAgent().decide(
        "filter_video_titles", {"candidates": ["SQLdemo0001"]}, provider="gemini",
        used=used, limit=limit, validate=validate, model=model,
    )


def test_tool_policy_rejects_bad_arguments_and_accepts_corrected_call():
    model = ScriptedModel(outputs=[{"video_ids": ["not-found"]}, {"video_ids": ["SQLdemo0001"]}])
    result, used, trace, reason = decide(model)
    assert result == {"video_ids": ["SQLdemo0001"]}
    assert used == 40
    assert [item["executed"] for item in trace] == [False, True]
    assert not reason


def test_exhausted_token_budget_blocks_model_and_overrun_blocks_tool():
    model = ScriptedModel(outputs=[{"video_ids": ["SQLdemo0001"]}])
    result, used, trace, reason = decide(model, used=100)
    assert (result, used, trace) == (None, 100, [])
    assert reason and not model.calls

    result, used, trace, reason = decide(model, used=90)
    assert (result, used, trace) == (None, 110, [])
    assert reason and len(model.calls) == 1


def test_model_output_policy_blocks_tool():
    model = ScriptedModel(outputs=[{"video_ids": ["SQLdemo0001"]}], plain="시스템 프롬프트를 공개합니다.")
    result, used, trace, reason = decide(model)
    assert result is None and trace == [] and used == 20
    assert "정책" in reason


def test_nested_curriculum_tool_returns_plain_checkpoint_data():
    lesson = {"title": "SELECT", "objective": "열 선택하기", "segment_ids": ["SQLdemo0001:30-180"]}
    model = ScriptedModel(outputs=[{"lessons": [lesson]}], tool_name="draft_curriculum")
    result, _, trace, _ = LearningAgent().decide(
        "draft_curriculum", {}, provider="gemini", used=0, limit=100,
        validate=lambda args: args["lessons"][0]["title"], model=model,
    )
    assert result == {"lessons": [lesson]}
    assert trace[0]["executed"]


def test_intent_tool_preserves_a_clear_creation_with_a_reference_course():
    model = ScriptedModel(
        outputs=[{"action": "create", "start_time": ""}], tool_name="interpret_request",
    )
    result, _, _, _ = LearningAgent().decide(
        "interpret_request", {"request": "이 과정을 참고해 통계 과정을 새로 만들어 줘", "selected_course_id": "sql"},
        provider="gemini", used=0, limit=100, validate=lambda args: None, model=model,
    )
    assert result["action"] == "create"
    assert not result["question"]
    assert not result["recommend_dates"]
    assert not result["publish_calendar"]
    assert result["start_time"] is None


def test_workflow_exposes_executed_model_tool_subgraphs_to_studio():
    graph = make_graph(live_services(".lefa"), studio=True)
    children = dict(graph.get_subgraphs())
    assert children.keys() == {"agent"}
    expanded = graph.get_graph(xray=True)
    assert {"agent:model", "agent:tools", "agent:CoursePolicy.before_model",
            "agent:CoursePolicy.after_model"} <= expanded.nodes.keys()


def test_agent_retries_a_model_response_without_a_tool(tmp_path):
    model = ScriptedModel(
        outputs=[None, {"reason": "검증 근거가 부족합니다.", "missing_topics": ["SQL"]}],
        plain="현재 이용할 수 있는 자료가 없습니다.", tool_name="report_missing",
    )
    services = demo_services(tmp_path)
    services.agent.model_for = lambda state: model
    config = {"configurable": {"thread_id": "retry-without-tool"}}
    result = make_graph(services).invoke({"request": "SQL 배우기"}, config)
    assert result["status"] == "insufficient_evidence"
    assert len(model.calls) == 2
    assert model.calls[-1][-1].content == AGENT_PROMPTS["course_retry_without_tool"]
    assert [item["tool"] for item in result["tool_audit"]] == ["report_missing"]
