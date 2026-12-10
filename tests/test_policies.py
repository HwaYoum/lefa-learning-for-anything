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


def test_video_budget_and_window_policy(monkeypatch, tmp_path):
    monkeypatch.setenv("LEFA_VIDEO_BUDGET_SECONDS", "900")
    file = tmp_path / "topics/asyncio/curriculum.json"
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps(CURRICULUM), encoding="utf-8")
    state = {"search_results": {"v" * 11: chaptered(200, 400, 900, 1200)}, "analyzed_seconds": 0}
    args = {"video_id": "v" * 11, "focus": "x", "topic": "asyncio", "lesson_ids": ["lesson-01"]}
    assert policies.check_tool("extract_video", {**args, "chapters": [0, 1]}, state) is None
    assert "한도" in policies.check_tool("extract_video", {**args, "chapters": [4]}, state)
    assert "챕터" in policies.check_tool("extract_video", {**args, "windows": [{"start": 0, "end": 100}]}, state)
    assert "한도" in policies.check_tool("extract_video", {**args, "chapters": [0, 1]}, {**state, "analyzed_seconds": 800})
    assert "없는 회차" in policies.check_tool("extract_video", {**args, "lesson_ids": ["lesson-09"], "chapters": [0]}, state)
    assert "먼저 저장" in policies.check_tool("extract_video", {**args, "topic": "nope", "chapters": [0]}, state)


def test_materials_use_linked_video_and_fall_back_to_general_knowledge(tmp_path, monkeypatch):
    import src.tools as tools
    folder = tmp_path / "topics/asyncio"
    folder.mkdir(parents=True)
    two = {**CURRICULUM, "lessons": [LESSON, {**LESSON, "lesson_id": "lesson-02", "title": "Task"}]}
    (folder / "curriculum.json").write_text(json.dumps(two), encoding="utf-8")
    (folder / "sources.json").write_text(json.dumps({"lesson-01": {"abcdefghijk": ["0-60"]}}), encoding="utf-8")
    cache = tmp_path / "sources"
    cache.mkdir()
    (cache / "abcdefghijk.json").write_text(json.dumps({"title": "영상", "chapters": [], "windows": {
        "0-60": {"start": 0, "end": 60, "summary": "루프 요약", "key_points": [{"seconds": 30, "point": "루프는 작업을 번갈아 실행한다"}]},
        "60-120": {"start": 60, "end": 120, "summary": "연결 안 됨", "key_points": []}}}), encoding="utf-8")
    seen = []
    monkeypatch.setattr(tools, "retrieve", lambda query, pool: seen.append([c["id"] for c in pool]) or pool)
    answers = iter([tools.Evidence(grounded=True, markdown="루프 설명 [출처: abcdefghijk@30s]", citations=["abcdefghijk@30s"]),
                    tools.Evidence(grounded=False, markdown="Task는 코루틴을 감싼 것입니다.", citations=[])])

    class Writer:
        def invoke(self, messages):
            return {"parsed": next(answers), "raw": say("ok")}

    monkeypatch.setattr(tools, "get_model", lambda name: type("M", (), {"with_structured_output": lambda self, *a, **k: Writer()})())
    runtime = type("R", (), {"tool_call_id": "x", "state": {}, "context": {"provider": "hai"}})()
    command = tools.write_materials.func(topic="asyncio", runtime=runtime)
    assert seen[0] == ["abcdefghijk@0s", "abcdefghijk@30s"] and seen[1] == []   # only the window linked to lesson-01
    assert json.loads(command.update["messages"][0].content)["general_knowledge"] == ["lesson-02"]
    assert "watch?v=abcdefghijk&t=30s" in (folder / "materials/lesson-01.md").read_text(encoding="utf-8")
    assert tools.NO_EVIDENCE in (folder / "materials/lesson-02.md").read_text(encoding="utf-8")


def test_links_are_made_once_and_own_urls_are_replaced():
    from src.tools import link_citations
    text = ("루프 [출처: abcdefghijk@14s](https://youtu.be/abcdefghijk?t=14) 또 [출처: abcdefghijk@14s] 가까움 [출처: abcdefghijk@25s] "
            "멀리 [출처: abcdefghijk@110s] 문서 [출처: guide.md#2] 합본 [출처: abcdefghijk@110s, abcdefghijk@200s]")
    out = link_citations(text)
    assert out.count("▶ 영상 보기 0:14") == 1 and "0:25" not in out and out.count("▶ 영상 보기 1:50") == 1   # duplicates and neighbours dropped
    assert "youtu.be" not in out and "[출처: guide.md#2]" in out and "3:20" in out


def test_video_chunk_ids_are_unique_when_summary_and_point_share_a_second(tmp_path):
    from src.rag import video_chunks
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources/abcdefghijk.json").write_text(json.dumps({"windows": {"0-60": {
        "start": 0, "end": 60, "summary": "요약", "key_points": [{"seconds": 0, "point": "시작"}, {"seconds": 30, "point": "중간"}]}}}), encoding="utf-8")
    ids = [c["id"] for c in video_chunks("abcdefghijk")]
    assert ids == ["abcdefghijk@0s", "abcdefghijk@30s"]


def test_clips_cover_a_window_and_invented_times_are_dropped(monkeypatch):
    import src.integrations.providers as providers
    assert providers.split_clips(0, 385) == [(0, 120), (120, 240), (240, 385)]   # a tail under 30 seconds joins the last clip
    assert providers.split_clips(100, 160) == [(100, 160)]
    sent = {}

    def fake(service, method, url, **kwargs):
        sent.update(kwargs["json"])
        point = lambda at, detail: {"at": at, "label": "라벨", "detail": detail, "quote": "말"}
        clips = [{"index": 1, "summary": "첫", "key_points": [point(5, "A 설명"), point(5, "A 설명"), point(130, "범위 밖")]},
                 {"index": 2, "summary": "둘", "key_points": [point(140, "B 설명")]}]
        return {"candidates": [{"content": {"parts": [{"text": json.dumps({"clips": clips})}]}}], "usageMetadata": {"totalTokenCount": 7}}

    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(providers, "request_json", fake)
    notes = providers.extract_windows("abcdefghijk", "t", [], [(0, 200)], "x")
    window = notes["windows"][0]
    assert [(p["seconds"], p["detail"]) for p in window["key_points"]] == [(5, "A 설명"), (140, "B 설명")]  # the second clip starts at 120
    assert window["dropped"] == 2 and window["summary"] == "첫 둘"
    assert window["dropped_why"] == ["클립 0-120: 5초 반복", "클립 0-120: 130초 범위 밖"]
    assert sum(1 for part in sent["contents"][0]["parts"] if "videoMetadata" in part) == 2   # one request, two clips


def test_clip_relative_times_are_shifted_not_dropped(monkeypatch):
    import src.integrations.providers as providers
    point = lambda at, detail: {"at": at, "label": "라벨", "detail": detail, "quote": "말"}
    clips = [{"index": 1, "summary": "a", "key_points": [point(10, "A")]}, {"index": 2, "summary": "b", "key_points": [point(15, "B")]}]
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(providers, "request_json", lambda *a, **k: {"candidates": [{"content": {"parts": [{"text": json.dumps({"clips": clips})}]}}]})
    window = providers.extract_windows("abcdefghijk", "t", [], [(300, 540)], "x")["windows"][0]
    assert [p["seconds"] for p in window["key_points"]] == [310, 435] and window["dropped"] == 0   # 15 in clip 2 (420-540) means 420+15


def test_topics_and_progress_live_in_sqlite(tmp_path, monkeypatch):
    from src.integrations import sqlite_mcp as mcp
    monkeypatch.setenv("LEFA_TOPICS_DIR", str(tmp_path / "topics"))
    monkeypatch.setenv("LEFA_PROGRESS_DB", str(tmp_path / "p.sqlite3"))
    assert mcp.list_topics() == {"topics": []}
    (tmp_path / "topics/asyncio").mkdir(parents=True)
    (tmp_path / "topics/asyncio/curriculum.json").write_text(json.dumps(CURRICULUM), encoding="utf-8")
    assert mcp.list_topics() == {"topics": []}                       # a folder alone is not a registered topic
    mcp.register_topic("asyncio", "비동기")
    assert mcp.list_topics()["topics"][0]["lessons_done"] == 0
    assert mcp.mark_lesson_done("asyncio", "lesson-01")["completed"] == ["lesson-01"]
    assert mcp.mark_lesson_done("asyncio", "lesson-01")["completed"] == ["lesson-01"]   # idempotent
    assert "error" in mcp.mark_lesson_done("asyncio", "lesson-99") and "error" in mcp.mark_lesson_done("nope", "lesson-01")
    assert mcp.list_topics()["topics"][0]["lessons_done"] == 1
    (tmp_path / "topics/asyncio/curriculum.json").parent.mkdir(exist_ok=True)
    assert policies.check_tool("mark_lesson_done", {"topic": "asyncio", "lesson_id": "lesson-99"}, {})
