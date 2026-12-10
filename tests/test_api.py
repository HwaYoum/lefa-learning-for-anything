from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

from fastapi.testclient import TestClient
from langgraph.checkpoint.sqlite import SqliteSaver

from src.api import create_app
from src.learning.demo import demo_services
from src.learning.workflow import make_graph


def settled(client, run_id):
    deadline = monotonic() + 25
    while monotonic() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        status = response.json()
        if status["status"] != "working":
            return status
        sleep(0.05)
    raise AssertionError(f"Run did not settle: {status}")


def respond(client, run_id, interrupt_id, answer):
    return client.post(f"/api/runs/{run_id}/respond", json={"interrupt_id": interrupt_id, "answer": answer})


def test_pending_approval_from_previous_graph_can_resume(tmp_path):
    services = demo_services(tmp_path)
    run_id = "previous-approval"
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite3")) as saver:
        previous = make_graph(services, saver, legacy=True)
        previous.invoke({"request": "SQL을 배우고 싶어"}, {"configurable": {"thread_id": run_id}})

    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost") as client:
        pending = settled(client, run_id)["pending"]
        assert pending["stage"] == "curriculum"
        assert respond(client, run_id, pending["id"], False).status_code == 202
        assert settled(client, run_id)["status"] == "rejected"
        assert not services.video.calls


def test_legacy_course_keeps_progress_and_hides_unreviewed_sources(tmp_path):
    services = demo_services(tmp_path)
    lessons = [
        {"lesson_id": "old-1", "title": "이전 수업", "objective": "표를 읽는다.",
         "notes": ["첫 메모", "[영상](https://youtu.be/oldVideo123)"], "practice": "읽기 연습",
         "recap_question": "표는 무엇을 보여 주나요?", "sources": [{"url": "https://youtu.be/oldVideo123"}]},
        {"lesson_id": "old-2", "title": "이어 볼 수업", "objective": "두 표를 비교한다.", "sources": []},
    ]
    services.repo.call("save_course", course_id="legacy", expected_version=0, operation="seed",
                       course={"title": "기존 과정", "completed": ["old-1"], "lessons": lessons})

    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost") as client:
        assert client.get("/api/courses").json() == {
            "courses": [{"course_id": "legacy", "title": "기존 과정", "version": 1}]
        }
        course = client.get("/api/courses/legacy").json()
        assert course["completed"] == ["old-1"]
        assert course["next_lesson_id"] == "old-2"
        assert course["duration_weeks"] is None
        card = course["lessons"][0]
        assert card["position"] == 1
        assert card["week"] is None
        assert card["estimated_minutes"] is None
        assert not {"markdown", "sources"} & card.keys()
        lesson = client.get("/api/courses/legacy/lessons/old-1").json()
        assert lesson["sources"] == []
        assert all(text in lesson["markdown"] for text in ["첫 메모", "읽기 연습", "표는 무엇을 보여 주나요?"])
        assert "youtu.be" not in lesson["markdown"]
        assert client.get("/api/courses/legacy/lessons/missing").status_code == 404
        complete = "/api/courses/legacy/lessons/old-2/complete"
        for _ in range(2):
            finished = client.post(complete).json()
            assert finished["version"] == 2
            assert finished["next_lesson_id"] is None


def test_run_resumes_from_sqlite_and_accepts_each_approval_once(tmp_path):
    services = demo_services(tmp_path)
    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost") as client:
        assert client.get("/api/runs/missing").status_code == 404
        assert client.post("/api/runs", json={"request": "   "}).status_code == 422
        started = client.post("/api/runs", json={"request": "SQL을 2주 동안 주 1회, 회당 30분씩 배우고 싶어"})
        assert started.status_code == 202
        run_id = started.json()["run_id"]
        draft = settled(client, run_id)
        assert draft["status"] == "waiting"
        assert draft["pending"]["stage"] == "curriculum"
        assert draft["pending"]["lessons"]
        assert "markdown" not in draft["pending"]["lessons"][0]
        assert draft["pending"]["goal"]["title"] == "SQL 입문"
        assert "search_query" not in draft["pending"]["goal"]
        assert services.video.calls == []
        assert client.get("/api/courses").json() == {"courses": []}

    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost") as client:
        assert client.get(f"/api/runs/{run_id}").json() == draft
        approval_id = draft["pending"]["id"]
        assert respond(client, run_id, "stale", True).status_code == 409
        assert respond(client, run_id, approval_id, "승인").status_code == 422
        assert respond(client, run_id, approval_id, True).status_code == 202
        content = settled(client, run_id)
        assert content["pending"]["stage"] == "content"
        lesson_preview = content["pending"]["lessons"][0]
        assert "## 실습" in lesson_preview["markdown"]
        assert [source["id"] for source in lesson_preview["sources"]] == ["SQLdemo0001:30-180"]
        assert client.get("/api/courses").json() == {"courses": []}
        assert respond(client, run_id, approval_id, True).status_code == 409

        with ThreadPoolExecutor(2) as executor:
            approvals = [executor.submit(respond, client, run_id, content["pending"]["id"], True) for _ in range(2)]
            assert sorted(approval.result().status_code for approval in approvals) == [202, 409]
        saved = settled(client, run_id)
        assert saved["status"] == "saved"
        assert saved["course_version"] == 1
        course = client.get(f"/api/courses/{saved['course_id']}").json()
        assert course["version"] == 1
        assert course["next_lesson_id"] == course["lessons"][0]["lesson_id"]
        assert all(lesson["recommended_date"] is None for lesson in course["lessons"])
        lesson = client.get(f"/api/courses/{saved['course_id']}/lessons/{course['next_lesson_id']}").json()
        assert lesson["markdown"] == lesson_preview["markdown"]
        assert lesson["sources"] == lesson_preview["sources"]
        assert all(source["safety"]["verdict"] == "ALLOW" for source in lesson["sources"])
        assert services.calendar.events == []



def test_dated_course_uses_due_lessons_and_omits_invalid_safety_records(tmp_path):
    from src.learning.video_safety import VIDEO_SAFETY_POLICY_VERSION

    services = demo_services(tmp_path)
    approved = {
        "id": "SQLdemo0001:30-180", "video_id": "SQLdemo0001", "title": "SQL SELECT",
        "start": 30, "end": 180, "url": "https://unreviewed.example/redirect",
        "safety": {"verdict": "ALLOW", "policy_version": VIDEO_SAFETY_POLICY_VERSION},
    }
    lessons = [
        {"lesson_id": "first", "title": "첫 일정", "recommended_date": "2999-01-02", "position": 1},
        {"lesson_id": "earlier", "title": "다음 예정", "recommended_date": "2999-01-01", "position": 2},
        {"lesson_id": "due", "title": "오늘까지", "recommended_date": "1999-12-31", "position": 3,
         "sources": [approved, {**approved, "safety": "ALLOW"},
                     {**approved, "safety": {**approved["safety"], "policy_version": "old"}}]},
    ]
    services.repo.call("save_course", course_id="dated", expected_version=0, operation="seed",
                       course={"title": "날짜 있는 과정", "completed": [], "lessons": lessons, "duration_weeks": 3})
    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost") as client:
        course = client.get("/api/courses/dated").json()
        assert course["duration_weeks"] == 3
        assert course["next_lesson_id"] == "due"
        due = client.get("/api/courses/dated/lessons/due").json()
        assert due["sources"] == [{**approved, "url": "https://www.youtube.com/watch?v=SQLdemo0001&t=30s"}]
        completed = client.post("/api/courses/dated/lessons/due/complete").json()
        assert completed["next_lesson_id"] == "earlier"



def test_final_approval_keeps_course_written_by_another_operation(tmp_path):
    services = demo_services(tmp_path)
    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost") as client:
        run = client.post("/api/runs", json={"request": "SQL을 2주 동안 주 1회, 회당 30분씩 배우고 싶어"}).json()
        run_id = run["run_id"]
        draft = settled(client, run_id)
        assert respond(client, run_id, draft["pending"]["id"], True).status_code == 202
        content = settled(client, run_id)
        course_id = content["course_id"]
        services.repo.call("save_course", course_id=course_id, expected_version=0, operation="parallel-write",
                           course={"title": "먼저 저장된 과정", "lessons": [], "completed": []})
        assert respond(client, run_id, content["pending"]["id"], True).status_code == 202
        assert settled(client, run_id)["status"] == "conflict"
        assert respond(client, run_id, content["pending"]["id"], True).status_code == 409
        existing = client.get(f"/api/courses/{course_id}").json()
        assert (existing["version"], existing["title"]) == (1, "먼저 저장된 과정")
        assert services.calendar.events == []


def test_date_only_schedule_saves_recommended_dates_without_calendar(tmp_path):
    services = demo_services(tmp_path)
    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost") as client:
        started = client.post("/api/runs", json={"request": "SQL 과정에 권장 수강일도 붙여줘"})
        assert started.status_code == 202
        run_id = started.json()["run_id"]
        pending = settled(client, run_id)["pending"]
        assert pending["stage"] == "schedule"
        assert pending["date_only"] is True
        assert respond(client, run_id, pending["id"], {"start_date": "2032-02-30"}).status_code == 422
        assert respond(client, run_id, pending["id"], {"start_date": "2032-01-02", "start_time": "19:00"}).status_code == 422
        assert respond(client, run_id, pending["id"], {"start_date": "2032-01-02"}).status_code == 202
        curriculum = settled(client, run_id)["pending"]
        assert [item["recommended_date"] for item in curriculum["lessons"]] == ["2032-01-02", "2032-01-03"]
        assert respond(client, run_id, curriculum["id"], True).status_code == 202
        content = settled(client, run_id)["pending"]
        assert content["events"] == []
        assert respond(client, run_id, content["id"], True).status_code == 202
        result = settled(client, run_id)
        assert result["status"] == "saved"
        saved = client.get(f"/api/courses/{result['course_id']}").json()
        assert [item["recommended_date"] for item in saved["lessons"]] == ["2032-01-02", "2032-01-03"]
        assert services.calendar.events == []


def test_calendar_schedule_requires_time_and_waits_for_final_confirmation(tmp_path):
    services = demo_services(tmp_path)
    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost") as client:
        run_id = client.post("/api/runs", json={"request": "SQL 과정 만들고 캘린더 등록해줘"}).json()["run_id"]
        pending = settled(client, run_id)["pending"]
        assert pending["stage"] == "schedule"
        assert pending["date_only"] is False
        schedule = {"start_date": "2032-01-02", "start_time": "19:00"}
        assert respond(client, run_id, pending["id"], {"start_date": schedule["start_date"]}).status_code == 422
        assert respond(client, run_id, pending["id"], {**schedule, "time_zone": "Unknown/Zone"}).status_code == 422
        assert respond(client, run_id, pending["id"], schedule).status_code == 202
        curriculum = settled(client, run_id)["pending"]
        assert all(item["recommended_date"] is None for item in curriculum["lessons"])
        assert respond(client, run_id, curriculum["id"], True).status_code == 202
        content = settled(client, run_id)["pending"]
        assert content["events"][0]["start"] == "2032-01-02T19:00:00"
        assert services.calendar.events == []
        assert respond(client, run_id, content["id"], True).status_code == 202
        saved = settled(client, run_id)
        assert saved["status"] == "saved"
        assert respond(client, run_id, content["id"], True).status_code == 409
        assert [event["start"] for event in services.calendar.events] == ["2032-01-02T19:00:00", "2032-01-03T19:00:00"]


def test_local_browser_writes_require_the_same_origin(tmp_path):
    services = demo_services(tmp_path)
    services.repo.call("save_course", course_id="legacy", expected_version=0, operation="seed",
                       course={"title": "기존 과정", "completed": [], "lessons": [{"lesson_id": "one", "title": "수업"}]})
    complete = "/api/courses/legacy/lessons/one/complete"

    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost:5173") as client:
        for origin in ("https://example.com", "null", "http://localhost:5174"):
            assert client.post(complete, headers={"Origin": origin}).status_code == 403
        assert client.get("/api/courses/legacy").json()["completed"] == []
        assert client.post(complete, headers={"Origin": "http://localhost:5173"}).json()["completed"] == ["one"]



def test_revision_previews_replacement_and_preserves_new_completion(tmp_path):
    services = demo_services(tmp_path)
    with TestClient(create_app(tmp_path, services=services), base_url="http://localhost") as client:
        run_id = client.post("/api/runs", json={"request": "SQL을 배우고 싶어"}).json()["run_id"]
        for _ in range(2):
            pending = settled(client, run_id)["pending"]
            assert respond(client, run_id, pending["id"], True).status_code == 202
        saved = settled(client, run_id)
        course_path = f"/api/courses/{saved['course_id']}"
        course = client.get(course_path).json()
        first, second = [lesson["lesson_id"] for lesson in course["lessons"]]
        assert client.post(f"{course_path}/lessons/{first}/complete").status_code == 200

        revision_id = client.post("/api/runs", json={
            "request": "SELECT 예제로 수정해줘", "course_id": saved["course_id"],
        }).json()["run_id"]
        pending = settled(client, revision_id)["pending"]
        assert pending["stage"] == "revision"
        assert pending["course_version"] == 2
        preview, = pending["changes"]
        assert preview["lesson_id"] == second
        assert "## 실습" in preview["markdown"]
        assert [source["id"] for source in preview["sources"]] == ["SQLdemo0001:30-180"]

        progress = client.post(f"{course_path}/lessons/{second}/complete").json()
        assert progress["completed"] == [first, second]
        assert respond(client, revision_id, pending["id"], True).status_code == 202
        assert settled(client, revision_id)["status"] == "conflict"
        assert client.get(course_path).json() == progress
