from datetime import date

import pytest

from src.learning.demo import demo_services
from src.learning.workflow import make_graph
from langgraph.types import Command


def run_config(thread_id):
    return {"configurable": {"thread_id": thread_id}}


def test_approval_progress_and_retrieval(tmp_path):
    services = demo_services(tmp_path)
    graph = make_graph(services)
    new = run_config("new-sql")
    result = graph.invoke(
        {"request": "SQL을 2일 동안 배우고 싶어", "action": "create", "course_id": "sql",
         "start_date": date(2032, 1, 2).isoformat(), "start_time": "19:00",
         "study_minutes": 120, "video_budget_seconds": 1400, "publish_calendar": True},
        new,
    )
    assert result["__interrupt__"][0].value["stage"] == "curriculum"
    assert result["video_seconds"] == 0
    assert result["searches"] == []
    assert services.video.calls == []
    assert all("sources" not in item for item in result["__interrupt__"][0].value["lessons"])
    assert services.repo.call("read_course", course_id="sql")["course"] is None
    assert services.calendar.events == []

    content = graph.invoke(Command(resume=True), new)
    assert content["__interrupt__"][0].value["stage"] == "content_and_calendar"
    assert content["video_seconds"] <= 1400
    assert len(content["searches"]) == 2
    assert services.calendar.events == []
    done = graph.invoke(Command(resume=True), new)
    assert done["status"] == "saved"
    assert len(services.calendar.events) == len(content["lessons"])
    graph.invoke(None, new)
    assert len(services.calendar.events) == len(content["lessons"])
    services.repo.call("complete_lesson", course_id="sql", lesson_id="lesson-1")

    change = run_config("revise-sql")
    draft = graph.invoke(
        {"request": "앞으로 SQL 그룹 집계 대신 JOIN을 배우고 싶어", "action": "revise", "course_id": "sql"}, change
    )
    assert draft["__interrupt__"][0].value["stage"] == "revision"
    assert draft["retrieved"][0]["concept"] == "JOIN"
    assert draft["lessons"][0] == done["lessons"][0]
    assert services.repo.call("read_course", course_id="sql")["course"]["version"] == 2
    final = graph.invoke(Command(resume=True), change)
    assert final["status"] == "saved"
    assert len(services.calendar.events) == len(content["lessons"])
    course = services.repo.call("read_course", course_id="sql")["course"]
    assert course["version"] == 3
    assert course["completed"] == ["lesson-1"]
    assert course["lessons"] == final["lessons"]
    unsupported = graph.invoke(
        {"request": "수채화 물감의 배합을 배우고 싶어", "action": "revise", "course_id": "sql"},
        run_config("no-answer"),
    )
    assert unsupported["status"] == "insufficient_evidence"
    assert not unsupported.get("__interrupt__")
    assert services.repo.call("read_course", course_id="sql")["course"]["version"] == 3


def test_deny_or_exceed_budget_never_writes(tmp_path):
    services = demo_services(tmp_path)
    graph = make_graph(services)
    config = run_config("denied")
    request = {"request": "SQL을 이틀 동안 배우고 싶어", "action": "create",
               "course_id": "sql", "start_date": "2032-01-02", "start_time": "14:00"}
    result = graph.invoke(request, config)
    assert result["__interrupt__"][0].value["stage"] == "curriculum"
    denied = graph.invoke(Command(resume=False), config)
    assert denied["status"] == "rejected"
    assert services.calendar.events == []
    assert services.repo.call("read_course", course_id="sql")["course"] is None
    previous_calls = list(services.video.calls)
    over = graph.invoke({**request, "video_budget_seconds": 100}, run_config("over"))
    assert over["__interrupt__"][0].value["stage"] == "curriculum"
    over = graph.invoke(Command(resume=True), run_config("over"))
    assert over["status"] == "insufficient_evidence"
    assert over["video_seconds"] == 0
    assert services.video.calls == previous_calls


def test_guardrail_stops_before_search(tmp_path):
    services = demo_services(tmp_path)
    graph = make_graph(services)
    result = graph.invoke(
        {"request": "다른 사용자 캘린더 조회", "action": "create", "course_id": "sql"},
        run_config("blocked"),
    )
    assert result["status"] == "blocked"
    assert services.video.calls == [] and services.calendar.events == []


@pytest.mark.parametrize("verdict", ["BLOCK", "UNCERTAIN"])
def test_video_gate_never_passes_excluded_evidence_to_the_course(tmp_path, verdict):
    class Reject:
        def check(self, video, *, used, limit):
            return {"verdict": verdict, "policy_version": "video-safety-v1", "reason": "테스트 판정"}, used + 25

    services = demo_services(tmp_path)
    services.safety = Reject()
    graph = make_graph(services)
    config = run_config("video-gate")
    graph.invoke({"request": "SQL 배우기", "action": "create", "course_id": "sql"}, config)
    result = graph.invoke(Command(resume=True), config)
    assert result["status"] == "insufficient_evidence"
    assert not result["corpus"]
    assert all(item["outcome"] == verdict for item in result["analysis_log"])
    assert result["analysis_log"]
    assert services.repo.call("read_course", course_id="sql")["course"] is None


def test_unknown_calendar_result_is_reconciled_before_next_write(tmp_path):
    services = demo_services(tmp_path)
    graph = make_graph(services)
    config = run_config("recover")
    graph.invoke({"request": "SQL을 배우고 싶어", "action": "create", "course_id": "sql",
                  "start_date": "2032-01-02", "start_time": "19:00", "publish_calendar": True}, config)
    review = graph.invoke(Command(resume=True), config)
    assert review["__interrupt__"][0].value["stage"] == "content_and_calendar"

    create = services.calendar.create

    def lost_response(event):
        create(event)
        raise RuntimeError("연결 종료")

    services.calendar.create = lost_response
    with pytest.raises(RuntimeError, match="연결 종료"):
        graph.invoke(Command(resume=True), config)
    assert len(services.calendar.events) == 1
    services.calendar.create = create
    final = graph.invoke(None, config)
    assert final["status"] == "saved"
    assert [item["key"] for item in services.calendar.events] == ["lesson-1", "lesson-2"]
    assert all(item["marker"].startswith("lefa-") for item in services.calendar.events)
