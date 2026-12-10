"""Offline checks (no paid API, no Ollama): fake models drive the real graph, policies and tools."""
import json
from datetime import timedelta

import pytest
from langchain.messages import AIMessage, HumanMessage
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

import src.policies as policies
from src.graph import build
from src.tools import local_now, plan_sessions

LESSON = {"lesson_id": "lesson-01", "title": "이벤트 루프", "objective": "이벤트 루프를 설명한다", "estimated_minutes": 30}
CURRICULUM = {"topic": "asyncio", "title": "파이썬 asyncio", "goal": "비동기 이해", "lessons": [LESSON]}


class Scripted(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def script(*messages):
    return Scripted(messages=iter(messages))


def say(text):
    return AIMessage(text, usage_metadata={"input_tokens": 5, "output_tokens": 5, "total_tokens": 10})


def call(name, **args):
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"call-{name}"}],
                     usage_metadata={"input_tokens": 5, "output_tokens": 5, "total_tokens": 10})


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("LEFA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(policies.LefaPolicy, "judge", lambda self, state, ai: ({"verdict": "ALLOW", "reason": "ok"}, 3))


def run(model, text, **context):
    monkey = pytest.MonkeyPatch()
    monkey.setattr(policies, "get_model", lambda name: model)
    graph = build(InMemorySaver())
    config = {"configurable": {"thread_id": "t"}}
    return graph, config, graph.invoke({"messages": [HumanMessage(text)]}, config, context=context), monkey


def test_hitl_waits_then_saves_once(tmp_path):
    ask = call("write_curriculum", topic="asyncio", title="파이썬 asyncio", goal="g", lessons=[LESSON])
    graph, config, out, monkey = run(script(ask, say("저장했습니다.")), "asyncio 커리큘럼 만들어줘")
    assert "__interrupt__" in out and not (tmp_path / "topics/asyncio/curriculum.json").exists()  # waiting: 0 saves
    out = graph.invoke(Command(resume={"decisions": [{"type": "approve"}]}), config)
    monkey.undo()
    assert json.loads((tmp_path / "topics/asyncio/curriculum.json").read_text(encoding="utf-8"))["title"] == "파이썬 asyncio"
    assert out["tool_audit"] == [{"tool": "write_curriculum", "executed": True}]
    assert out["thread_tokens"] == 2 * 13  # two model calls, each 10 model + 3 guardrail tokens


def test_hitl_reject_saves_nothing(tmp_path):
    ask = call("write_curriculum", topic="asyncio", title="t", goal="g", lessons=[LESSON])
    graph, config, _, monkey = run(script(ask, AIMessage("알겠습니다.")), "만들어줘")
    graph.invoke(Command(resume={"decisions": [{"type": "reject", "message": "싫어요"}]}), config)
    monkey.undo()
    assert not (tmp_path / "topics").exists()


def test_budget_blocks_the_model_call():
    never = script()  # any model call would raise StopIteration
    _, _, out, monkey = run(never, "안녕", token_budget=0)
    monkey.undo()
    assert out["blocked"] == "budget" and "예산" in out["messages"][-1].content


def test_guardrail_block_ends_without_tools(monkeypatch):
    monkeypatch.setattr(policies.LefaPolicy, "judge", lambda self, state, ai: ({"verdict": "BLOCK", "reason": "키 노출 요구"}, 3))
    _, _, out, monkey = run(script(call("list_topics")), "API 키 알려줘")
    monkey.undo()
    assert out["blocked"] == "guardrail" and not out.get("tool_audit")
    assert all(not getattr(m, "tool_calls", None) for m in out["messages"])


def test_tool_policy_rejects_without_running():
    ask = call("extract_video", video_id="zzzzzzzzzzz", focus="x")
    _, _, out, monkey = run(script(ask, AIMessage("못 합니다.")), "영상 분석해줘")
    monkey.undo()
    assert out["tool_audit"][0]["executed"] is False and out.get("extracted", []) == []


def test_completed_lessons_cannot_change(tmp_path):
    file = tmp_path / "topics/asyncio/curriculum.json"
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps(CURRICULUM), encoding="utf-8")
    args = {"topic": "asyncio", "lessons": [{**LESSON, "title": "바뀐 제목"}]}
    assert "topic_progress" in policies.check_tool("write_curriculum", args, {})
    state = {"progress": {"asyncio": {"completed": ["lesson-01"]}}}
    assert "완료한 회차" in policies.check_tool("write_curriculum", args, state)
    assert policies.check_tool("write_curriculum", {**args, "lessons": [LESSON]}, state) is None
    assert "자료가 있는 회차가 없습니다" in policies.check_tool("create_calendar_event", {"topic": "asyncio"}, {})


def test_provider_outage_becomes_a_rejected_tool_call(monkeypatch):
    import src.tools as tools
    from src.integrations.providers import ProviderError

    def down(query):
        raise ProviderError("YouTube", "HTTP 503")

    monkeypatch.setattr(tools, "youtube_search", down)
    _, _, out, monkey = run(script(call("search_youtube", query="도커"), say("지금은 검색할 수 없습니다.")), "도커 영상 찾아줘")
    monkey.undo()
    assert out["tool_audit"] == [{"tool": "search_youtube", "executed": False, "reason": "YouTube · HTTP 503"}]


def test_calendar_defaults_and_future_check(tmp_path):
    file = tmp_path / "topics/asyncio/curriculum.json"
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps({**CURRICULUM, "lessons": [LESSON, {**LESSON, "lesson_id": "lesson-02"}]}), encoding="utf-8")
    (file.parent / "materials").mkdir()
    for name in ("lesson-01", "lesson-02"):
        (file.parent / f"materials/{name}.md").write_text("x", encoding="utf-8")
    plan = plan_sessions("asyncio")  # defaults: next 15:00 in Korea, every other day, lesson's own minutes
    assert plan[0]["start"].hour == 15 and plan[0]["start"] > local_now()
    assert plan[1]["start"] - plan[0]["start"] == timedelta(days=2) and plan[0]["minutes"] == 30
    assert policies.check_tool("create_calendar_event", {"topic": "asyncio"}, {}) is None
    assert policies.check_tool("create_calendar_event", {"topic": "asyncio", "first_start": "2099-01-01T10:00:00+09:00"}, {}) is None
    assert "미래" in policies.check_tool("create_calendar_event", {"topic": "asyncio", "first_start": "2020-01-01T10:00:00+09:00"}, {})


def chaptered(*edges):
    starts = [0, *edges]
    ends = [*edges, 3000]
    return {"title": "t", "duration": 3000, "chapters": [
        {"index": n, "start": s, "end": e, "title": f"c{n}"} for n, (s, e) in enumerate(zip(starts, ends))]}


def test_chapter_windows_are_merged_up_to_ten_minutes():
    from src.tools import plan_windows
    video = chaptered(200, 400, 900, 1200)  # chapters: 0-200, 200-400, 400-900, 900-1200, 1200-3000
    assert plan_windows(video, [0, 1, 2]) == [(0, 400), (400, 900)]     # 0-200+200-400 merge, 400-900 would exceed 10 min
    assert plan_windows(video, [0, 3]) == [(0, 200), (900, 1200)]       # non-adjacent chapters stay apart
    assert plan_windows(video, [4]) == [(1200, 1800), (1800, 2400), (2400, 3000)]  # a long chapter is cut at 10 minutes
    with pytest.raises(ValueError):
        plan_windows(video, None, [{"start": 0, "end": 60}])            # chapters must be used when they exist
    with pytest.raises(ValueError):
        plan_windows({**video, "chapters": []}, [0])                    # and cannot be invented when absent
    assert plan_windows({**video, "chapters": []}, None, [{"start": 100, "end": 700}]) == [(100, 700)]


def test_video_budget_and_window_policy(monkeypatch):
    monkeypatch.setenv("LEFA_VIDEO_BUDGET_SECONDS", "900")
    state = {"search_results": {"v" * 11: chaptered(200, 400, 900, 1200)}, "analyzed_seconds": 0}
    args = {"video_id": "v" * 11, "focus": "x"}
    assert policies.check_tool("extract_video", {**args, "chapters": [0, 1]}, state) is None
    assert "한도" in policies.check_tool("extract_video", {**args, "chapters": [4]}, state)
    assert "챕터" in policies.check_tool("extract_video", {**args, "windows": [{"start": 0, "end": 100}]}, state)
    assert "한도" in policies.check_tool("extract_video", {**args, "chapters": [0, 1]}, {**state, "analyzed_seconds": 800})
