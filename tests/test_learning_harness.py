from langchain.messages import ToolMessage
from langgraph.types import Command

from src.learning.demo import DemoAgent, GROUP, SELECT, demo_services
from src.learning.workflow import make_graph


def test_du_du_creates_a_course_without_dates_and_uses_real_research_choices(tmp_path):
    services = demo_services(tmp_path)
    graph = make_graph(services)
    config = {"configurable": {"thread_id": "dudu-creation"}}
    first = graph.invoke({"request": "SQL을 2일 동안 배우고 싶어"}, config)
    assert first["__interrupt__"][0].value["stage"] == "curriculum"
    assert not services.video.calls

    second = graph.invoke(Command(resume=True), config)
    assert second["__interrupt__"][0].value["stage"] == "content"
    assert any(step["tool"] == "search_videos" for step in second["tool_audit"])
    assert any(step["tool"] == "analyze_video" for step in second["tool_audit"])
    first_lesson, second_lesson = second["lessons"]
    assert first_lesson["sources"][0]["video_id"] == second_lesson["sources"][0]["video_id"]
    assert first_lesson["sources"][0]["start"] != second_lesson["sources"][0]["start"]
    assert "## 실습" in first_lesson["markdown"]
    assert all("recommended_date" not in lesson for lesson in second["lessons"])

    saved = graph.invoke(Command(resume=True), config)
    assert saved["status"] == "saved"
    assert services.calendar.events == []


def test_ambiguous_revision_asks_once_and_does_not_search(tmp_path):
    graph = make_graph(demo_services(tmp_path))
    config = {"configurable": {"thread_id": "dudu-clarify"}}
    initial = graph.invoke({"request": "다음 수업을 JOIN으로 바꿔줘"}, config)
    assert initial["__interrupt__"][0].value["stage"] == "clarify"
    final = graph.invoke(Command(resume="아직 만든 과정이 없어"), config)
    assert final["status"] == "blocked"
    assert final["searches"] == []
    assert not final.get("__interrupt__")


def test_recommended_dates_do_not_opt_in_to_calendar(tmp_path):
    services = demo_services(tmp_path)
    graph = make_graph(services)
    config = {"configurable": {"thread_id": "dudu-dated"}}
    result = graph.invoke({"request": "SQL 과정에 권장 수강일도 붙여줘"}, config)
    assert result["__interrupt__"][0].value["date_only"]
    result = graph.invoke(Command(resume={"start_date": "2032-01-02"}), config)
    lessons = result["__interrupt__"][0].value["lessons"]
    assert [lesson["recommended_date"] for lesson in lessons] == ["2032-01-02", "2032-01-03"]
    content = graph.invoke(Command(resume=True), config)
    assert content["__interrupt__"][0].value["events"] == []
    assert graph.invoke(Command(resume=True), config)["status"] == "saved"
    assert services.calendar.events == []


def test_a_course_duration_does_not_allow_model_invented_dates_or_calendar(tmp_path):
    services = demo_services(tmp_path)
    original_decide = services.agent.decide

    def invented_schedule(name, evidence, **options):
        result, used, audit, blocked = original_decide(name, evidence, **options)
        if name == "interpret_request" and result:
            result = {**result, "recommend_dates": True, "publish_calendar": True,
                      "start_date": "2032-01-02", "start_time": "19:00", "study_minutes": 4}
        return result, used, audit, blocked

    services.agent.decide = invented_schedule
    graph = make_graph(services)
    config = {"configurable": {"thread_id": "duration-is-not-a-schedule"}}
    result = graph.invoke({"request": "SQL을 4주 동안 주 3회씩 공부할 새 과정을 만들어 줘"}, config)
    assert result["__interrupt__"][0].value["stage"] == "curriculum"
    assert not result["recommend_dates"]
    assert not result["publish_calendar"]
    assert result["study_minutes"] == 120
    assert all("recommended_date" not in lesson for lesson in result["__interrupt__"][0].value["lessons"])


def test_calendar_schedule_resume_keeps_the_selected_time(tmp_path):
    services = demo_services(tmp_path)
    graph = make_graph(services)
    config = {"configurable": {"thread_id": "dudu-calendar"}}
    result = graph.invoke({"request": "SQL 과정 만들고 캘린더 등록해줘"}, config)
    assert result["__interrupt__"][0].value["stage"] == "schedule"
    result = graph.invoke(Command(resume={"start_date": "2032-01-02", "start_time": "19:00"}), config)
    assert result["__interrupt__"][0].value["stage"] == "curriculum"
    result = graph.invoke(Command(resume=True), config)
    assert result["__interrupt__"][0].value["events"][0]["start"] == "2032-01-02T19:00:00"
    assert services.calendar.events == []


def test_revision_that_needs_research_waits_for_the_new_outline_approval(tmp_path):
    services = demo_services(tmp_path)
    graph = make_graph(services)
    create = {"configurable": {"thread_id": "create-before-revision"}}
    graph.invoke({"request": "SQL 배우기", "action": "create", "course_id": "sql"}, create)
    graph.invoke(Command(resume=True), create)
    assert graph.invoke(Command(resume=True), create)["status"] == "saved"
    video_calls = list(services.video.calls)
    revise = {"configurable": {"thread_id": "revision-needs-research"}}

    result = graph.invoke(
        {"request": "JOIN까지 다루도록 추가 조사해서 수정해줘", "course_id": "sql"}, revise,
    )
    review = result["__interrupt__"][0].value
    assert review["stage"] == "curriculum" and review["course_version"] == 1
    assert result["searches"] == [] and services.video.calls == video_calls

    assert graph.invoke(Command(resume=False), revise)["status"] == "rejected"
    assert services.repo.call("read_course", course_id="sql")["course"]["version"] == 1
    assert services.video.calls == video_calls


def test_agent_can_choose_more_research_after_a_failed_draft(tmp_path):
    class AdaptiveAgent(DemoAgent):
        def choose(self, state):
            audit = state["tool_audit"]
            if not audit:
                return "search_videos", {"query": "Before user approval"}
            if state["curriculum_approved"] and state["corpus"] and not any(
                entry["tool"] == "submit_course" for entry in audit
            ):
                source_list = (SELECT, None)
                draft = [
                    {"lesson_id": lesson["lesson_id"], "notes": ["예제에서 열과 조건을 확인합니다."],
                     "practice": "작은 SQL 쿼리를 써 보세요.", "recap_question": "어떤 조건이 필요한가요?",
                     "reading_minutes": 2, "practice_minutes": 4, "segment_ids": [source] if source else []}
                    for lesson, source in zip(state["lessons"], source_list, strict=True)
                ]
                return "submit_course", {"lessons": draft}
            if (isinstance(state["messages"][-1], ToolMessage)
                    and "검증 근거가 부족한 회차" in state["messages"][-1].content):
                return "search_videos", {"query": "SQL JOIN 기초"}
            return super().choose(state)

    services = demo_services(tmp_path)
    services.agent = AdaptiveAgent()
    graph = make_graph(services)
    config = {"configurable": {"thread_id": "adaptive-tool-selection"}}
    first = graph.invoke({"request": "SQL을 두 회차로 배우고 싶어", "action": "create", "course_id": "adaptive"}, config)
    assert first["__interrupt__"][0].value["stage"] == "curriculum"
    assert first["searches"] == [] and services.video.calls == []

    review = graph.invoke(Command(resume=True), config)
    assert review["__interrupt__"][0].value["stage"] == "content"
    assert review["tool_audit"][0] == {"tool": "search_videos", "executed": False}
    assert [(item["tool"], item["executed"]) for item in review["tool_audit"]][-6:] == [
        ("search_videos", True), ("analyze_video", True), ("submit_course", False),
        ("search_videos", True), ("analyze_video", True), ("submit_course", True),
    ]
    assert review["lessons"][1]["segment_ids"] == [GROUP]
