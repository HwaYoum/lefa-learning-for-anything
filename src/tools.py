"""The seven tools. Each returns a Command so the facts it learned land in the agent state."""
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Annotated

from langchain.messages import ToolMessage
from langchain.tools import ToolRuntime, tool
from langgraph.types import Command
from pydantic import BaseModel, Field

from .config import env, topics_dir
from .integrations.connections import create_calendar_events, internal_mcp
from .integrations.providers import VIDEO_ID
from .integrations.providers import extract_video as gemini_extract
from .integrations.providers import search_youtube as youtube_search
from .models import get_model, provider, tokens_of
from .prompts import WRITER
from .rag import doc_chunks, retrieve, video_chunks, video_title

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
    notes = gemini_extract(video_id, found["duration"], focus, found["title"])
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


CITATION = re.compile(r"\[출처: ([A-Za-z0-9_-]{11})@(summary|\d+)s?\]")


def video_url(video_id, seconds=0):
    return f"https://www.youtube.com/watch?v={video_id}" + (f"&t={seconds}s" if seconds else "")


def link_citations(markdown):
    """Turn [출처: 영상ID@120s] into a link that opens the video at that second."""
    def link(match):
        seconds = 0 if match[2] == "summary" else int(match[2])
        label = f"▶ 영상 보기 {seconds // 60}:{seconds % 60:02d}" if seconds else "▶ 영상 보기"
        return f"[{label}]({video_url(match[1], seconds)})"
    return CITATION.sub(link, markdown)


def references(cited):
    lines = []
    for source in dict.fromkeys(c.split("@")[0] if "@" in c else c.split("#")[0] for c in cited):
        lines.append(f"- [{video_title(source)}]({video_url(source)})" if VIDEO_ID.fullmatch(source) else f"- {source} (사용자 문서)")
    return "\n".join(lines)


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
        body = link_citations(result.markdown.strip())
        file.write_text(f"# {lesson['title']}\n\n{body}\n\n## 참고 자료\n\n{references(cited)}\n", encoding="utf-8")
        written.append(file.name)
    return reply(runtime, {"written": written, "insufficient": insufficient}, thread_tokens=spent,
                 materials={topic: written})


def local_now():
    return datetime.now(ZoneInfo(env("LEFA_TIME_ZONE", "Asia/Seoul"))).replace(tzinfo=None)


def plan_sessions(topic, lesson_ids=None, first_start=None, every_days=2, minutes=None):
    """Schedule of the lessons that have materials. Defaults: today 15:00 (tomorrow if past), every other day."""
    course = read_curriculum(topic)
    if course is None:
        return []
    ready = [x for x in course["lessons"] if (topics_dir() / topic / "materials" / f"{x['lesson_id']}.md").is_file()
             and (not lesson_ids or x["lesson_id"] in lesson_ids)]
    now = local_now()
    start = local_time(first_start) if first_start else now.replace(hour=15, minute=0, second=0, microsecond=0)
    if not first_start and start <= now:
        start += timedelta(days=1)
    return [{"lesson_id": x["lesson_id"], "title": x["title"], "start": start + timedelta(days=every_days * n),
             "minutes": minutes or x["estimated_minutes"]} for n, x in enumerate(ready)]


@tool
def create_calendar_event(topic: Slug, runtime: ToolRuntime, lesson_ids: list[LessonId] | None = None,
                          first_start: datetime | None = None, every_days: Annotated[int, Field(ge=1, le=14)] = 2,
                          minutes: Annotated[int | None, Field(ge=10, le=180)] = None) -> Command:
    """자료가 있는 회차들의 학습 일정을 Google Calendar에 등록한다(외부 MCP). 사용자 승인이 필요하다.
    날짜·시각을 몰라도 인자를 생략하면 된다: 기본은 한국 시간 오늘 오후 3시(지났으면 내일), 하루 건너(2일 간격), 회차의 예상 소요 시간.
    사용자가 정했을 때만 first_start(ISO), every_days, minutes, lesson_ids를 준다."""
    plan = plan_sessions(topic, lesson_ids, first_start, every_days, minutes)
    course = read_curriculum(topic)
    events = [{
        "summary": f"[Lefa] {course['title']} · {p['title']}",
        "description": f"자료: topics/{topic}/materials/{p['lesson_id']}.md",
        "start": p["start"].isoformat(), "end": (p["start"] + timedelta(minutes=p["minutes"])).isoformat(),
    } for p in plan]
    created = create_calendar_events(events)
    return reply(runtime, {"created": created}, events=created)


TOOLS = [list_topics, topic_progress, search_youtube, extract_video, write_curriculum, write_materials, create_calendar_event]
