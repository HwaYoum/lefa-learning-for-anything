"""The seven tools. Each returns a Command so the facts it learned land in the agent state."""
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Annotated

from langchain.messages import ToolMessage
from langchain.tools import ToolRuntime, tool
from langgraph.types import Command
from pydantic import BaseModel, Field, field_validator

from .config import env, topics_dir
from .integrations.connections import create_calendar_events, internal_mcp
from .integrations.providers import extract_video as gemini_extract
from .integrations.providers import search_youtube as youtube_search
from .models import get_model, provider, tokens_of
from .prompts import WRITER
from .rag import doc_chunks, retrieve, video_chunks

Slug = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{1,39}$", description="영문 소문자·숫자·하이픈 토픽 폴더명")]
LessonId = Annotated[str, Field(pattern=r"^lesson-\d{2}$", description="lesson-01 형식")]


def local_time(value):
    """Parse an ISO time and express it as naive local time, so aware and naive inputs compare and send alike."""
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    if moment.tzinfo:
        moment = moment.astimezone(ZoneInfo(env("LEFA_TIME_ZONE", "Asia/Seoul"))).replace(tzinfo=None)
    return moment


def reply(runtime: ToolRuntime, content, **update):
    message = ToolMessage(json.dumps(content, ensure_ascii=False), tool_call_id=runtime.tool_call_id)
    return Command(update={"messages": [message], **update})


def curriculum_file(topic):
    return topics_dir() / topic / "curriculum.json"


def read_curriculum(topic):
    file = curriculum_file(topic)
    return json.loads(file.read_text(encoding="utf-8")) if file.is_file() else None


# --- internal MCP -------------------------------------------------------------------------------------------

@tool
def list_topics(runtime: ToolRuntime, query: str = "") -> Command:
    """사용자의 학습 토픽 목록을 조회한다(내부 MCP). query를 주면 제목에 포함된 토픽만 보여준다."""
    topics = internal_mcp("list_topics")["topics"]
    shown = [t for t in topics if query.casefold() in t["title"].casefold() or query.casefold() in t["topic"]]
    return reply(runtime, {"topics": shown}, topics={t["topic"]: t for t in topics})


@tool
def topic_progress(topic: Slug, runtime: ToolRuntime) -> Command:
    """한 토픽의 진행도와 전체 목차(회차별 완료 여부)를 조회한다(내부 MCP). 커리큘럼을 수정하기 전에 반드시 호출한다."""
    result = internal_mcp("topic_progress", topic=topic)
    return reply(runtime, result, **({} if "error" in result else {"progress": {topic: result}}))


# --- YouTube + Gemini -------------------------------------------------------------------------------------

@tool
def search_youtube(query: str, runtime: ToolRuntime) -> Command:
    """YouTube에서 키워드로 학습 영상을 검색한다(YouTube Data API). 영상 ID·제목·채널·길이(초)를 돌려준다."""
    videos = youtube_search(query.strip())
    return reply(runtime, {"videos": videos}, queries=[query.strip()],
                 search_results={v["video_id"]: {"title": v["title"], "duration": v["duration"]} for v in videos})


@tool
def extract_video(video_id: str, focus: str, runtime: ToolRuntime) -> Command:
    """검색 결과의 영상 하나를 Gemini가 시청하고 요약·핵심 내용(시각 포함)을 추출한다. focus는 학습 주제."""
    found = runtime.state["search_results"][video_id]
    notes = gemini_extract(video_id, found["duration"], focus)
    spent = 0 if notes["cached"] else notes.get("tokens", 0)
    return reply(runtime, {"video_id": video_id, "title": found["title"], **notes},
                 extracted=[video_id], thread_tokens=spent)


# --- curriculum / materials / calendar -----------------------------------------------------------------

class Lesson(BaseModel):
    lesson_id: LessonId
    title: str = Field(min_length=2, max_length=80)
    objective: str = Field(min_length=5, max_length=200)
    estimated_minutes: int = Field(ge=10, le=180)


@tool
def write_curriculum(topic: Slug, title: str, goal: str, lessons: Annotated[list[Lesson], Field(min_length=1, max_length=14)],
                     runtime: ToolRuntime) -> Command:
    """토픽 폴더에 curriculum.json을 저장한다(새로 만들거나 전체 교체). 사용자 승인이 필요하다."""
    file = curriculum_file(topic)
    file.parent.mkdir(parents=True, exist_ok=True)
    body = {"topic": topic, "title": title, "goal": goal, "lessons": [x.model_dump() for x in lessons]}
    file.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
    ids = [x.lesson_id for x in lessons]
    return reply(runtime, {"saved": str(file), "lessons": ids}, curriculum={topic: ids})


class Evidence(BaseModel):
    sufficient: bool = Field(description="근거만으로 이 회차 자료를 쓸 수 있는가")
    markdown: str = Field(default="")
    citations: list[str] = Field(default_factory=list)


@tool
def write_materials(topic: Slug, runtime: ToolRuntime, lesson_ids: list[LessonId] | None = None,
                    video_ids: list[str] | None = None) -> Command:
    """저장된 커리큘럼의 회차별 학습 자료를 RAG로 작성해 토픽 폴더의 materials/*.md로 저장한다.
    근거는 extract_video로 추출한 영상(video_ids, 생략하면 이번 대화에서 추출한 전부)과 토픽 docs 폴더다.
    근거가 부족한 회차는 만들지 않고 insufficient로 알린다. lesson_ids를 생략하면 전체."""
    course = read_curriculum(topic)
    wanted = set(lesson_ids or [x["lesson_id"] for x in course["lessons"]])
    writer = get_model(provider(runtime)).with_structured_output(Evidence, include_raw=True)
    videos = video_ids or runtime.state.get("extracted", [])
    docs, written, insufficient, spent = doc_chunks(topic) + [c for v in videos for c in video_chunks(v)], [], [], 0
    for lesson in course["lessons"]:
        if lesson["lesson_id"] not in wanted:
            continue
        found = retrieve(f"{lesson['title']} {lesson['objective']}", docs)
        known = {c["id"] for c in found}
        evidence = "\n".join(f"[{c['id']}] {c['text']}" for c in found) or "(없음)"
        out = writer.invoke([("system", WRITER), ("human", f"회차: {lesson['title']}\n목표: {lesson['objective']}\n[근거]\n{evidence}")])
        spent += tokens_of(out["raw"])
        result = out["parsed"]
        cited = [c for c in (result.citations if result else []) if c in known]
        if not (result and result.sufficient and result.markdown.strip() and cited):
            insufficient.append(lesson["lesson_id"])
            continue
        file = topics_dir() / topic / "materials" / f"{lesson['lesson_id']}.md"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"# {lesson['title']}\n\n{result.markdown.strip()}\n\n---\n근거: {', '.join(cited)}\n", encoding="utf-8")
        written.append(file.name)
    return reply(runtime, {"written": written, "insufficient": insufficient}, thread_tokens=spent,
                 materials={topic: written})


class Session(BaseModel):
    lesson_id: LessonId
    start: datetime = Field(description="시작 일시(ISO 8601, 로컬 시간)")
    minutes: int = Field(ge=10, le=180)

    @field_validator("start")
    @classmethod
    def naive_local(cls, value):
        return local_time(value)


@tool
def create_calendar_event(topic: Slug, sessions: Annotated[list[Session], Field(min_length=1, max_length=14)],
                          runtime: ToolRuntime) -> Command:
    """회차별 학습 일정을 Google Calendar에 등록한다(외부 MCP). 커리큘럼과 자료가 있어야 하고 사용자 승인이 필요하다."""
    course = read_curriculum(topic)
    titles = {x["lesson_id"]: x["title"] for x in course["lessons"]}
    events = [{
        "summary": f"[Lefa] {course['title']} · {titles[s.lesson_id]}",
        "description": f"자료: topics/{topic}/materials/{s.lesson_id}.md",
        "start": s.start.isoformat(), "end": (s.start + timedelta(minutes=s.minutes)).isoformat(),
    } for s in sessions]
    created = create_calendar_events(events)
    return reply(runtime, {"created": created}, events=created)


TOOLS = [list_topics, topic_progress, search_youtube, extract_video, write_curriculum, write_materials, create_calendar_event]
