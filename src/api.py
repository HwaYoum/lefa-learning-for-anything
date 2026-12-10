"""Local web access to the same learning graph used in Studio."""

import argparse
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import uuid4

import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import START
from langgraph.types import Command
from pydantic import BaseModel, Field, StrictBool, StrictStr, StringConstraints
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import data_dir
from .integrations.connections import ToolRejected
from .integrations.providers import VIDEO_ID
from .learning.demo import demo_services
from .learning.video_safety import VIDEO_SAFETY_POLICY_VERSION
from .learning.workflow import inspect_schedule, live_services, make_graph, needs_legacy_graph

log = logging.getLogger(__name__)
WEB_DIST = Path(__file__).resolve().parents[1] / "web" / "dist"
MARKDOWN_LINK = re.compile(r"!?\[([^\]\n]*)\]\([^)\n]*\)")
URL = re.compile(r"(?:https?://|www\.|(?:youtube(?:-nocookie)?\.com|youtu\.be)/)[^\s<>()\[\]\"']+", re.I)


class RunRequest(BaseModel):
    request: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    course_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class RunAnswer(BaseModel):
    interrupt_id: str = Field(min_length=1, max_length=100)
    answer: StrictBool | StrictStr | dict


def display_text(text):
    return URL.sub("", MARKDOWN_LINK.sub(r"\1", text or ""))


def lesson_card(lesson, position):
    return {
        "lesson_id": lesson["lesson_id"],
        "title": display_text(lesson["title"]),
        "summary": display_text(lesson.get("summary") or lesson.get("objective")),
        "position": lesson.get("position") or position,
        "week": lesson.get("week"),
        "estimated_minutes": lesson.get("estimated_minutes"),
        "recommended_date": lesson.get("recommended_date"),
    }


def lesson_markdown(lesson):
    if lesson.get("markdown"):
        return display_text(lesson["markdown"])
    sections = [display_text(lesson.get("objective"))]
    sections.extend(f"- {display_text(note)}" for note in lesson.get("notes", []))
    if lesson.get("practice"):
        sections.append(f"## 연습\n\n{display_text(lesson['practice'])}")
    if lesson.get("recap_question"):
        sections.append(f"## 확인 질문\n\n{display_text(lesson['recap_question'])}")
    return "\n\n".join(section for section in sections if section)


def reviewed_sources(lesson):
    sources = []
    for source in lesson.get("sources", []):
        if not isinstance(source, dict):
            continue
        safety = source.get("safety")
        if not isinstance(safety, dict) or safety.get("verdict") != "ALLOW":
            continue
        if safety.get("policy_version") != VIDEO_SAFETY_POLICY_VERSION:
            continue
        identifier, video_id, title = source.get("id"), source.get("video_id"), source.get("title")
        start, end = source.get("start"), source.get("end")
        if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id):
            continue
        if not isinstance(identifier, str) or not identifier or not isinstance(title, str):
            continue
        if type(start) is not int or type(end) is not int or not 0 <= start < end:
            continue
        sources.append({
            "id": identifier, "video_id": video_id, "title": display_text(title),
            "start": start, "end": end, "url": f"https://www.youtube.com/watch?v={video_id}&t={start}s",
            "safety": {"verdict": "ALLOW", "policy_version": VIDEO_SAFETY_POLICY_VERSION},
        })
    return sources


def next_lesson(cards, completed):
    remaining = [card for card in cards if card["lesson_id"] not in completed]
    today = date.today().isoformat()
    dated = [card for card in remaining if card["recommended_date"]]
    chosen = next((card for card in dated if card["recommended_date"] <= today), None)
    if chosen is None:
        chosen = min(dated, key=lambda card: card["recommended_date"], default=remaining[0] if remaining else None)
    return chosen["lesson_id"] if chosen else None


def course_detail(course_id, course):
    cards = [lesson_card(lesson, pos) for pos, lesson in enumerate(course["lessons"], 1)]
    cards.sort(key=lambda card: card["position"])
    completed = course["completed"]
    return {
        "course_id": course_id, "title": display_text(course["title"]), "version": course["version"],
        "duration_weeks": course.get("duration_weeks"), "lessons": cards, "completed": completed,
        "next_lesson_id": next_lesson(cards, set(completed)),
    }


def preview_text(value):
    if isinstance(value, str):
        return display_text(value)
    if isinstance(value, list):
        return [preview_text(item) for item in value]
    if isinstance(value, dict):
        return {key: preview_text(item) for key, item in value.items()}
    return value


def pending_response(interrupt):
    draft = interrupt.value
    stage = draft["stage"]
    if stage == "content_and_calendar":
        stage = "content"
    fields = ("question", "course_id", "course_version", "completed", "explanation", "date_only", "time_zone")
    pending = {"id": interrupt.id, "stage": stage}
    pending.update({key: preview_text(draft[key]) for key in fields if key in draft})
    if "goal" in draft:
        fields = ("title", "level", "days", "lesson_count", "topics")
        pending["goal"] = {key: preview_text(draft["goal"][key]) for key in fields if key in draft["goal"]}
    for key in ("lessons", "changes"):
        if key in draft:
            pending[key] = []
            for pos, lesson in enumerate(draft[key], 1):
                preview = {**lesson_card(lesson, pos), "objective": display_text(lesson.get("objective"))}
                if stage in {"content", "revision"}:
                    preview.update(markdown=lesson_markdown(lesson), sources=reviewed_sources(lesson))
                pending[key].append(preview)
    if "events" in draft:
        fields = ("key", "summary", "start", "end", "time_zone")
        pending["events"] = [{key: preview_text(event[key]) for key in fields if key in event}
                             for event in draft["events"]]
    return pending


def validate_answer(pending, answer):
    stage = pending["stage"]
    if stage in {"curriculum", "content", "revision"} and isinstance(answer, bool):
        return
    if stage == "clarify" and isinstance(answer, str) and 0 < len(answer.strip()) <= 1000:
        return
    if stage == "schedule":
        if answer is False:
            return
        if isinstance(answer, dict):
            try:
                if pending["date_only"] and answer.keys() == {"start_date"}:
                    date.fromisoformat(answer["start_date"])
                    return
                if not pending["date_only"] and answer.keys() <= {"start_date", "start_time", "time_zone"}:
                    inspect_schedule({"time_zone": pending["time_zone"], **answer})
                    return
            except (TypeError, ValueError, KeyError):
                pass
    raise HTTPException(422, "현재 질문에 맞는 응답을 입력하세요.")


def require_local_origin(request: Request):
    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "이 사이트에서 요청을 보낼 수 없습니다.")


class Runs:
    def __init__(self, services, saver, worker):
        self.graph = make_graph(services, saver)
        self.legacy_graph = make_graph(services, saver, legacy=True)
        self.saver = saver
        self.worker = worker
        self.lock = Lock()
        self.active = set()

    @staticmethod
    def config(run_id):
        return {"configurable": {"thread_id": run_id}}

    def read(self, run_id):
        with self.lock:
            return self.snapshot(run_id)

    def graph_for(self, config):
        return self.legacy_graph if needs_legacy_graph(self.saver, config) else self.graph

    def snapshot(self, run_id):
        config = self.config(run_id)
        state = self.graph_for(config).get_state(config)
        if state.created_at is None:
            raise HTTPException(404, "이 요청을 찾지 못했습니다.")

        values = state.values
        status = values.get("status")
        pending = None
        explanation = values.get("explanation")
        if run_id in self.active:
            status, explanation = "working", None
        elif any(task.error for task in state.tasks):
            status, explanation = "blocked", "요청 처리 중 오류가 발생했습니다."
        elif state.interrupts:
            pending = pending_response(state.interrupts[0])
            status = "waiting"
        elif state.next or status in {None, "working"}:
            # A process may have stopped after a write and before its next checkpoint.
            status, explanation = "blocked", "요청 처리가 중단됐습니다. 저장된 과정과 진도를 확인하세요."

        return {
            "run_id": run_id, "status": status, "pending": pending,
            "course_id": values.get("course_id") or (pending or {}).get("course_id"),
            "course_version": values.get("course_version") or (pending or {}).get("course_version"),
            "explanation": display_text(explanation) or None,
        }

    def launch(self, run_id, input_):
        self.worker.submit(self.execute, run_id, input_)
        self.active.add(run_id)

    def execute(self, run_id, input_):
        try:
            config = self.config(run_id)
            self.graph_for(config).invoke(input_, config, durability="sync")
        except Exception as error:
            log.error("Learning run %s stopped (%s)", run_id, type(error).__name__)
        finally:
            with self.lock:
                self.active.remove(run_id)

    def start(self, request):
        run_id = uuid4().hex
        with self.lock:
            self.graph.update_state(self.config(run_id), request, as_node=START)
            self.launch(run_id, None)
            return self.snapshot(run_id)

    def respond(self, run_id, reply):
        with self.lock:
            current = self.snapshot(run_id)
            pending = current["pending"]
            if pending is None or pending["id"] != reply.interrupt_id:
                raise HTTPException(409, "이미 처리됐거나 변경된 응답입니다.")
            validate_answer(pending, reply.answer)
            self.launch(run_id, Command(resume={reply.interrupt_id: reply.answer}))
            return {**current, "status": "working", "pending": None, "explanation": None}


def create_app(directory=None, *, services=None, demo=False):
    @asynccontextmanager
    async def lifespan(app):
        if services is None and not demo:
            load_dotenv()
        root = Path(directory) if directory is not None else data_dir()
        if demo:
            root /= "demo"
        root.mkdir(parents=True, exist_ok=True)
        connected = services if services is not None else (demo_services(root) if demo else live_services(root))
        # Keep a dedicated worker so polling and course reads can run while the graph is busy.
        with SqliteSaver.from_conn_string(str(root / "checkpoints.sqlite3")) as saver, ThreadPoolExecutor(1) as worker:
            app.state.repo = connected.repo
            app.state.runs = Runs(connected, saver, worker)
            yield

    app = FastAPI(title="Lefa", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.exception_handler(ToolRejected)
    async def tool_rejected(_request, _error):
        return JSONResponse({"detail": "저장된 학습 정보를 처리할 수 없습니다."}, status_code=502)

    def read_course(course_id):
        record = app.state.repo.call("read_course", course_id=course_id)["course"]
        if record is None:
            raise HTTPException(404, "저장된 과정을 찾지 못했습니다.")
        return record

    def find_lesson(course, lesson_id):
        for position, lesson in enumerate(course["lessons"], 1):
            if lesson["lesson_id"] == lesson_id:
                return position, lesson
        raise HTTPException(404, "저장된 수업을 찾지 못했습니다.")

    @app.get("/api/courses")
    def list_courses():
        items = app.state.repo.call("list_courses")["courses"]
        return {"courses": [
            {"course_id": item["course_id"], "title": display_text(item["title"]), "version": item["version"]}
            for item in items
        ]}

    @app.get("/api/courses/{course_id}")
    def get_course(course_id: str):
        return course_detail(course_id, read_course(course_id))

    @app.get("/api/courses/{course_id}/lessons/{lesson_id}")
    def get_lesson(course_id: str, lesson_id: str):
        position, lesson = find_lesson(read_course(course_id), lesson_id)
        return {
            **lesson_card(lesson, position), "markdown": lesson_markdown(lesson),
            "sources": reviewed_sources(lesson),
        }

    @app.post("/api/courses/{course_id}/lessons/{lesson_id}/complete", dependencies=[Depends(require_local_origin)])
    def complete_lesson(course_id: str, lesson_id: str):
        try:
            app.state.repo.call("complete_lesson", course_id=course_id, lesson_id=lesson_id)
        except ToolRejected:
            find_lesson(read_course(course_id), lesson_id)
            raise
        return get_course(course_id)

    @app.post("/api/runs", status_code=202, dependencies=[Depends(require_local_origin)])
    def start_run(request: RunRequest):
        return app.state.runs.start(request.model_dump(exclude_none=True))

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        return app.state.runs.read(run_id)

    @app.post("/api/runs/{run_id}/respond", status_code=202, dependencies=[Depends(require_local_origin)])
    def respond_to_run(run_id: str, reply: RunAnswer):
        return app.state.runs.respond(run_id, reply)

    if WEB_DIST.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIST, html=True), name="web")
    return app


app = create_app()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Serve the local Lefa web app.")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args()
    uvicorn.run(create_app(demo=options.demo), host="127.0.0.1", port=options.port)
