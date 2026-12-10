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
from .integrations.providers import VIDEO_ID, WINDOW_SECONDS, extract_windows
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


@tool
def mark_lesson_done(topic: Slug, lesson_id: LessonId, runtime: ToolRuntime) -> Command:
    """사용자가 한 회차를 끝냈다고 말하면 진행도에 완료로 기록한다(내부 MCP)."""
    result = internal_mcp("mark_lesson_done", topic=topic, lesson_id=lesson_id)
    return reply(runtime, result, **({} if "error" in result else {"progress": {topic: result}}))


# --- YouTube + Gemini -------------------------------------------------------------------------------------

MAX_WINDOWS = 8


class Window(BaseModel):
    start: int = Field(ge=0, description="시작 초")
    end: int = Field(gt=0, description="끝 초")


def plan_windows(video, chapters=None, windows=None):
    """The (start, end) windows Gemini will watch. Videos with chapters are cut along chapter edges only."""
    limit, duration = WINDOW_SECONDS, video["duration"]
    if video["chapters"]:
        if windows:
            raise ValueError("챕터가 있는 영상은 windows가 아니라 chapters(챕터 번호)로 구간을 고르세요.")
        if not chapters:
            raise ValueError("챕터가 있는 영상은 회차에 필요한 챕터 번호를 chapters로 지정하세요.")
        by_index = {c["index"]: c for c in video["chapters"]}
        if set(chapters) - set(by_index):
            raise ValueError("영상에 없는 챕터 번호입니다.")
        spans = []
        for number in sorted(set(chapters)):
            start, end = by_index[number]["start"], by_index[number]["end"]
            while end - start > limit:  # a long chapter is cut into 10-minute pieces
                spans.append((start, start + limit))
                start += limit
            spans.append((start, end))
        merged = []
        for start, end in spans:  # neighbouring chapters share one window while it stays within 10 minutes
            if merged and merged[-1][1] == start and end - merged[-1][0] <= limit:
                merged[-1] = (merged[-1][0], end)
            else:
                merged.append((start, end))
    else:
        if chapters:
            raise ValueError("이 영상에는 챕터가 없습니다. windows(시작·끝 초)로 구간을 지정하세요.")
        if not windows:
            raise ValueError("챕터가 없는 영상은 windows(시작·끝 초)로 분석할 구간을 지정하세요.")
        merged = [(w["start"], w["end"]) if isinstance(w, dict) else (w.start, w.end) for w in windows]
        for start, end in merged:
            if end - start < 15 or end - start > limit or end > duration:
                raise ValueError(f"구간은 15초~{limit // 60}분이며 영상 길이({duration}초) 안이어야 합니다.")
    if len(merged) > MAX_WINDOWS:
        raise ValueError(f"한 번에 분석할 구간은 최대 {MAX_WINDOWS}개입니다. 더 중요한 구간만 고르세요.")
    return merged


def chapter_lines(video):
    stamp = lambda s: f"{s // 60}:{s % 60:02d}"
    return [f"{c['index']}|{stamp(c['start'])}~{stamp(c['end'])}|{c['title']}" for c in video["chapters"]]


@tool
def search_youtube(query: str, runtime: ToolRuntime) -> Command:
    """YouTube에서 키워드로 학습 영상을 검색한다(YouTube Data API). 영상 ID·제목·채널·길이(초)와, 챕터가 있으면
    챕터 목록('번호|시작~끝|제목')을 돌려준다. 챕터가 있는 영상이 먼저 나온다."""
    videos = youtube_search(query.strip())
    shown = [{**{k: v for k, v in x.items() if k != "chapters"}, **({"chapters": chapter_lines(x)} if x["chapters"] else {})} for x in videos]
    return reply(runtime, {"videos": shown}, queries=[query.strip()],
                 search_results={v["video_id"]: {"title": v["title"], "duration": v["duration"], "chapters": v["chapters"]} for v in videos})


def links_file(topic):
    return topics_dir() / topic / "sources.json"


def read_links(topic):
    """lesson_id -> {video_id: [window keys]}: which analysed windows were chosen for which lesson."""
    file = links_file(topic)
    return json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}


@tool
def extract_video(video_id: str, focus: str, topic: Slug, lesson_ids: Annotated[list[LessonId], Field(min_length=1)],
                  runtime: ToolRuntime, chapters: list[int] | None = None, windows: list[Window] | None = None) -> Command:
    """검색 결과 영상에서 필요한 구간만 Gemini가 시청해 구간별 요약·핵심 내용(시각 포함)을 추출한다.
    topic과 lesson_ids는 이 구간이 근거가 될 커리큘럼 회차다(그 회차의 자료가 이 구간을 우선 근거로 쓴다). focus는 학습 주제.
    챕터가 있는 영상은 반드시 chapters(회차에 필요한 챕터 번호)로 고른다. 없는 영상은 windows(시작·끝 초, 구간당 최대 10분)로 고른다.
    같은 영상의 구간은 한 번의 호출에 모아서 요청하고, 필요 없는 구간은 고르지 않는다(스레드당 분석 시간 한도가 있다)."""
    found = runtime.state["search_results"][video_id]
    plan = plan_windows(found, chapters, windows)
    notes = extract_windows(video_id, found["title"], found["chapters"], plan, focus)
    links = read_links(topic)
    for lesson_id in lesson_ids:
        keys = links.setdefault(lesson_id, {}).setdefault(video_id, [])
        keys += [f"{s}-{e}" for s, e in plan if f"{s}-{e}" not in keys]
    links_file(topic).write_text(json.dumps(links, ensure_ascii=False, indent=1), encoding="utf-8")
    remaining = [x for x in runtime.state.get("uncovered", {}).get(topic, []) if x not in lesson_ids]
    return reply(runtime, {**notes, "lessons_without_video_evidence": remaining}, extracted=[video_id],
                 analyzed_seconds=notes["new_seconds"], thread_tokens=notes["tokens"], uncovered={topic: remaining})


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
    internal_mcp("register_topic", topic=topic, title=title)   # the topic list lives in SQLite
    ids = [x.lesson_id for x in lessons]
    pending = [x for x in ids if not (topics_dir() / topic / "materials" / f"{x}.md").is_file()]
    return reply(runtime, {"saved": str(file), "lessons": ids}, curriculum={topic: ids}, uncovered={topic: pending})


CITATION = re.compile(r"\[출처:\s*([^\]]+)\](?:\(https?://[^)]*\))?")  # also eats a link the model wrote itself
NEAR = 20  # a second link to the same video within this many seconds is a duplicate


def video_url(video_id, seconds=0):
    return f"https://www.youtube.com/watch?v={video_id}" + (f"&t={seconds}s" if seconds else "")


def link_citations(markdown):
    """Turn [출처: 영상ID@120s] into a link that opens the video at that second; each moment is linked once per document."""
    shown = []  # (video_id, seconds) already linked

    def link(match):
        links = []
        for ref in re.split(r"[,\s]+", match[1].strip()):
            video = re.fullmatch(r"([A-Za-z0-9_-]{11})@(summary|\d+)s?", ref)
            if not video:
                links.append(f"[출처: {ref}]")  # a user document
                continue
            seconds = 0 if video[2] == "summary" else int(video[2])
            if any(v == video[1] and abs(seconds - s) < NEAR for v, s in shown):
                continue
            shown.append((video[1], seconds))
            links.append(f"[▶ 영상 보기 {seconds // 60}:{seconds % 60:02d}]({video_url(video[1], seconds)})")
        return " ".join(links)

    return re.sub(r" +([.,\n])", r"\1", CITATION.sub(link, markdown))


def references(cited):
    lines = []
    for source in dict.fromkeys(c.split("@")[0] if "@" in c else c.split("#")[0] for c in cited):
        lines.append(f"- [{video_title(source)}]({video_url(source)})" if VIDEO_ID.fullmatch(source) else f"- {source} (사용자 문서)")
    return "\n".join(lines)


class Evidence(BaseModel):
    grounded: bool = Field(description="[근거]가 이 회차의 주제를 직접 다루는가")
    markdown: str = Field(default="")
    citations: list[str] = Field(default_factory=list)


NO_EVIDENCE = "> 이 자료는 연결된 영상·문서 근거 없이 AI의 일반 지식으로 작성했습니다. 중요한 내용은 다른 자료로도 확인해 보세요."


@tool
def write_materials(topic: Slug, runtime: ToolRuntime, lesson_ids: list[LessonId] | None = None) -> Command:
    """저장된 커리큘럼의 회차별 학습 자료를 작성해 토픽 폴더의 materials/*.md로 저장한다(RAG).
    근거는 그 회차에 연결해 추출한 영상 구간과 토픽 docs 폴더다. 근거가 없거나 주제와 맞지 않는 회차는 AI의 일반 지식으로 쓰고
    자료 맨 위에 그 사실을 표시한다(general_knowledge). lesson_ids를 생략하면 전체."""
    course = read_curriculum(topic)
    wanted = set(lesson_ids or [x["lesson_id"] for x in course["lessons"]])
    writer = get_model(provider(runtime)).with_structured_output(Evidence, include_raw=True)
    docs, links = doc_chunks(topic), read_links(topic)
    written, general, failed, spent = [], [], [], 0
    for lesson in course["lessons"]:
        if lesson["lesson_id"] not in wanted:
            continue
        pool = docs + [c for video, keys in links.get(lesson["lesson_id"], {}).items() for c in video_chunks(video, keys)]
        found = retrieve(f"{lesson['title']} {lesson['objective']}", pool)
        known = {c["id"] for c in found}
        evidence = "\n".join(f"[{c['id']}] {c['text']}" for c in found) or "(없음)"
        out = writer.invoke([("system", WRITER), ("human", f"회차: {lesson['title']}\n목표: {lesson['objective']}\n[근거]\n{evidence}")])
        spent += tokens_of(out["raw"])
        result = out["parsed"]
        if not (result and result.markdown.strip()):
            failed.append(lesson["lesson_id"])
            continue
        cited = [c for c in result.citations if c in known]
        grounded = result.grounded and bool(cited)
        body = link_citations(result.markdown.strip()) if grounded else CITATION.sub("", result.markdown).strip()
        tail = f"\n\n## 참고 자료\n\n{references(cited)}" if grounded else ""
        file = topics_dir() / topic / "materials" / f"{lesson['lesson_id']}.md"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"# {lesson['title']}\n\n{'' if grounded else NO_EVIDENCE + chr(10) * 2}{body}{tail}\n", encoding="utf-8")
        written.append(file.name)
        if not grounded:
            general.append(lesson["lesson_id"])
    return reply(runtime, {"written": written, "general_knowledge": general, "failed": failed}, thread_tokens=spent,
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


TOOLS = [list_topics, topic_progress, mark_lesson_done, search_youtube, extract_video, write_curriculum, write_materials, create_calendar_event]
