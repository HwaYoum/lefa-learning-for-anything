import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from langchain.agents.middleware import AgentState
from langchain.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import BaseModel
from typing_extensions import TypedDict

from ..integrations.connections import CalendarMCP, SQLiteMCP, ToolRejected
from ..integrations.providers import (
    Embeddings, GeminiVideo, ProviderError, YouTube, embedding_document, secret,
)
from .agent import GUARD, LearningAgent, build_course_agent
from .course import lesson_count, lesson_markdown, outline_lessons
from .models import (
    AnalyzeVideo, ClarificationQuestion, CourseDraft, CourseOutline, LearningIntent,
    MissingEvidence, Revision, RevisionOutline, SearchVideos,
)
from .research import eligible_videos, research_actions, review_candidate, reviewed_segment, validate_research
from .video_safety import VideoSafety

COURSE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
DATE_REQUEST = re.compile(
    r"권장\s*일정|수강\s*일|시작\s*(?:일|날짜)|날짜\s*(?:배정|지정|정해|붙여)|"
    r"[0-9]{4}[-.][0-9]{1,2}[-.][0-9]{1,2}|[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일|"
    r"(?:다음|이번)\s*주\s*[월화수목금토일]요일|\b(?:start date|study dates|due dates)\b", re.I,
)
CALENDAR_REQUEST = re.compile(
    r"(?:캘린더|calendar).{0,24}(?:등록|추가|넣|올려|예약|동기화|add|sync)"
    r"|\b(?:add|put|sync)\b.{0,40}\bcalendar\b", re.I,
)
CALENDAR_NEGATION = re.compile(
    r"(?:캘린더|calendar).{0,28}(?:하지\s*(?:마|말|않)|말고|빼|없이|no\b)"
    r"|\b(?:no|without|don't)\b.{0,25}\bcalendar\b", re.I,
)
STUDY_TIME = re.compile(r"(?:[0-9]+|한|두|세|네)\s*(?:분|시간|minutes?|hours?)", re.I)
MIN_RELEVANCE = 0.35


class Request(TypedDict, total=False):
    request: str
    action: str
    course_id: str
    provider: str
    start_date: str
    start_time: str
    time_zone: str
    recommend_dates: bool
    publish_calendar: bool
    study_minutes: int
    video_budget_seconds: int
    token_budget: int


class RunState(Request, total=False):
    operation: str
    status: str
    explanation: str
    goal: dict
    search_query: str
    searches: list[str]
    analysis_log: list[dict]
    video_seconds: int
    video_tokens: int
    model_tokens: int
    tool_audit: list[dict]
    missing_topics: list[str]
    corpus: list[dict]
    retrieved: list[dict]
    index: dict
    current_course: dict
    lessons: list[dict]
    events: list[dict]
    calendar_results: list[dict]
    course_version: int
    clarification: str
    clarification_count: int
    intent_question: str
    reference_course_id: str
    candidates: dict
    research_done: bool
    revision_plan: dict
    curriculum_approved: bool
    content_approved: bool
    revision_approved: bool
    run_format: int


class CourseAgentState(AgentState, RunState, total=False):
    model_calls: int
    draft_ready: bool
    retried_without_tool: bool
    available_courses: list[dict]


class EmptyInput(BaseModel):
    pass


@dataclass
class Services:
    repo: object
    youtube: object
    video: object
    embeddings: object
    calendar: object
    agent: object
    safety: object


def live_services(data_dir):
    path = Path(data_dir)
    calendar = CalendarMCP(path, calendar_id=secret("LEFA_CALENDAR_ID") or "primary")
    video = GeminiVideo()
    return Services(SQLiteMCP(path / "courses.sqlite3"), YouTube(), video, Embeddings(), calendar,
                    LearningAgent(), VideoSafety(video))


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def decision(services, state, name, evidence, validate=lambda args: None, *, agent_graph=None, proposal=None):
    if proposal is not None:
        validate(proposal)
        return proposal, {}
    options = {} if agent_graph is None else {"agent_graph": agent_graph}
    result, tokens, audit, blocked = services.agent.decide(
        name, evidence, provider=state["provider"], used=state.get("model_tokens", 0),
        limit=state["token_budget"], validate=validate, **options,
    )
    if result is not None:
        validate(result)
    updates = {
        "model_tokens": tokens,
        "tool_audit": [*state.get("tool_audit", []), *audit],
    }
    if result is None:
        updates.update(status="blocked", explanation=blocked or f"{name} 단계에서 유효한 도구 응답을 받지 못했습니다.")
    return result, updates


def parse_request(state, config: RunnableConfig):
    request = state.get("request", "").strip()
    action = state.get("action") or "auto"
    course_id = state.get("course_id") or ""
    provider = state.get("provider") or secret("LEFA_AGENT_PROVIDER") or "gemini"
    event_date = state.get("start_date")
    event_time = state.get("start_time")
    time_zone = state.get("time_zone", "Asia/Seoul")
    study_minutes = state.get("study_minutes", 120)
    video_budget = state.get("video_budget_seconds", 7200)
    token_budget = state.get("token_budget", 140_000)
    try:
        ensure(0 < len(request) <= 4000 and not GUARD.search(request), "학습 요청이 비어 있거나 입력 정책을 위반했습니다.")
        ensure(action in {"create", "revise", "auto"}, "지원하지 않는 학습 작업입니다.")
        ensure((not course_id and action == "auto") or COURSE_ID.fullmatch(course_id), "과정 ID가 잘못됐습니다.")
        ensure(provider in {"gemini", "hai", "ollama"}, "지원하는 모델 공급자를 선택하세요.")
        ensure(type(study_minutes) is int and 1 <= study_minutes <= 720, "회차 학습 시간은 1~720분입니다.")
        ensure(type(video_budget) is int and 1 <= video_budget <= 28800, "영상 분석 한도는 1초~8시간입니다.")
        ensure(type(token_budget) is int and 1 <= token_budget <= 2_000_000, "토큰 예산이 잘못됐습니다.")
        ZoneInfo(time_zone)
        if event_date:
            date.fromisoformat(event_date)
        if event_time:
            ensure(re.fullmatch(r"[0-9]{2}:[0-9]{2}", event_time), "시작 시간은 HH:MM으로 입력하세요.")
            time.fromisoformat(event_time)
    except (ValueError, TypeError, ZoneInfoNotFoundError) as error:
        return {"status": "blocked", "explanation": str(error)}
    return {
        "request": request, "action": action, "course_id": course_id,
        "provider": provider, "operation": str(config["configurable"]["thread_id"]),
        "status": "working", "study_minutes": study_minutes, "video_budget_seconds": video_budget,
        "token_budget": token_budget, "model_tokens": 0, "tool_audit": [], "time_zone": time_zone,
        "recommend_dates": state.get("recommend_dates", bool(event_date)),
        "publish_calendar": state.get("publish_calendar", False),
        "curriculum_approved": False, "content_approved": False, "revision_approved": False,
        "searches": [], "candidates": {}, "analysis_log": [], "corpus": [], "missing_topics": [],
        "video_seconds": 0, "video_tokens": 0, "research_done": False,
        "clarification": "", "clarification_count": 0,
    }


def cited_sources(lesson, source_by_id):
    return [{key: source_by_id[identifier][key] for key in (
        "id", "video_id", "title", "concept", "url", "start", "end", "safety",
    )}
            for identifier in lesson["segment_ids"]]


def inspect_schedule(value):
    if not isinstance(value, dict):
        raise ValueError("날짜와 시작 시간을 지정하세요.")
    start_date = date.fromisoformat(value.get("start_date", ""))
    start_time = value.get("start_time", "")
    ensure(re.fullmatch(r"[0-9]{2}:[0-9]{2}", start_time), "시작 시간은 HH:MM으로 입력하세요.")
    start_time = time.fromisoformat(start_time)
    zone = ZoneInfo(value.get("time_zone", "Asia/Seoul"))
    return start_date, start_time, zone


def make_events(state, specification, calendar_id):
    start_date, start_time, zone = inspect_schedule(specification)
    events = []
    for i, lesson in enumerate(state["lessons"]):
        marker = f"lefa-{state['operation']}-{lesson['lesson_id']}"
        offset = i * state["goal"]["days"] // len(state["lessons"])
        start = datetime.combine(start_date + timedelta(days=offset), start_time)
        end = start + timedelta(minutes=lesson.get("estimated_minutes", state["study_minutes"]))
        links = "\n".join(item["url"] for item in lesson["sources"])
        events.append({
            "key": lesson["lesson_id"], "calendar_id": calendar_id, "summary": f"Lefa · {lesson['title']}",
            "start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds"),
            "time_zone": zone.key, "description": f"{lesson['objective']}\n{links}\n{marker}", "marker": marker,
        })
    return events


def vector_index(embeddings, segments, existing=None, query=None):
    candidates = embeddings.available()
    if not candidates:
        raise ProviderError("임베딩", ".env에 GEMINI_API_KEY 또는 HAI_GPT_API_KEY를 입력하세요.")
    existing = existing or {}
    for provider in candidates:
        space = embeddings.space(provider)
        try:
            if space in existing:
                vectors = existing[space]
            else:
                vectors = embeddings.embed(provider, [embedding_document(segment) for segment in segments])
            if query is None:
                return {**existing, space: vectors}, []
            query_vector = embeddings.embed(provider, [f"task: search result | query: {query}"])[0]
        except ProviderError as error:
            unavailable = error.status in {401, 403, 404, 429} or error.reason in {"API_KEY_INVALID", "API_KEY_EXPIRED", "SERVICE_DISABLED"}
            if provider == candidates[-1] or not unavailable:
                raise
            continue
        if len(vectors) != len(segments) or any(len(vector) != len(query_vector) for vector in vectors):
            raise ValueError("저장된 인덱스와 구간이 일치하지 않습니다.")
        ranked = sorted(
            ((math.fsum(left * right for left, right in zip(vector, query_vector)), segment)
             for segment, vector in zip(segments, vectors)),
            key=lambda item: item[0], reverse=True,
        )
        return {**existing, space: vectors}, [
            {**segment, "score": round(score, 4)} for score, segment in ranked[:8] if score >= MIN_RELEVANCE
        ]
    raise ProviderError("임베딩", "사용 가능한 임베딩 공급자가 없습니다.")


def needs_legacy_graph(saver, config):
    checkpoint = saver.get_tuple(config)
    if checkpoint is None:
        return False
    values = checkpoint.checkpoint["channel_values"]
    return values.get("status") == "working" and values.get("run_format") != 2


def make_graph(services, checkpointer=None, *, studio=False, legacy=False):
    def interpret(state, agent_graph=None, proposal=None):
        courses = services.repo.call("list_courses")["courses"]
        known = {course["course_id"] for course in courses}
        user_text = " ".join((state["request"], state["clarification"]))
        wants_dates = bool(DATE_REQUEST.search(user_text))
        wants_calendar = bool(CALENDAR_REQUEST.search(user_text) and not CALENDAR_NEGATION.search(user_text))

        def validate(candidate):
            if (wants_dates or wants_calendar) and candidate["start_date"]:
                date.fromisoformat(candidate["start_date"])
            if wants_calendar and candidate["start_time"]:
                time.fromisoformat(candidate["start_time"])
            target = candidate["course_id"]
            if target and candidate["action"] == "revise":
                ensure(target in known, "실제 기존 과정의 ID만 지정하세요.")
                if state["course_id"] in known:
                    ensure(target == state["course_id"], "선택한 과정에서만 수정할 수 있습니다.")

        intent, updates = decision(services, state, "interpret_request", {
            "request": state["request"], "clarification": state["clarification"],
            "selected_course_id": state["course_id"], "courses": courses,
            "today": datetime.now(ZoneInfo(state["time_zone"])).date().isoformat(),
        }, validate, agent_graph=agent_graph, proposal=proposal)
        if intent is None:
            return updates
        target = state["course_id"] or intent["course_id"]
        question = intent["question"]
        if intent["action"] == "revise" and target not in known:
            question = question or "어떤 과정을 수정할까요? 기존 과정의 이름을 알려 주세요."
        if question:
            if state["clarification_count"]:
                return {**updates, "status": "blocked", "explanation": question}
            return {**updates, "intent_question": question}
        if intent["action"] == "create":
            target = "course-" + sha256(state["operation"].encode()).hexdigest()[:20]
        recommend_dates = wants_dates and intent["recommend_dates"]
        publish = wants_calendar and intent["publish_calendar"]
        minutes = intent["study_minutes"] if STUDY_TIME.search(user_text) else None
        return {
            **updates, "action": intent["action"], "course_id": target, "intent_question": "",
            "reference_course_id": state["course_id"] if intent["action"] == "create" else "",
            "study_minutes": minutes or state["study_minutes"],
            "recommend_dates": recommend_dates, "publish_calendar": publish,
            "start_date": intent["start_date"] if recommend_dates or publish else None,
            "start_time": intent["start_time"] if publish else None,
        }

    def clarify(state):
        reply = interrupt({"stage": "clarify", "question": state["intent_question"]})
        if not isinstance(reply, str) or not 0 < len(reply.strip()) <= 1000 or GUARD.search(reply):
            return {"status": "blocked", "explanation": "유효한 학습 요청 답변이 필요합니다."}
        return {"clarification": reply.strip(), "clarification_count": 1, "intent_question": ""}

    def dates(state):
        if not (state["recommend_dates"] or state["publish_calendar"]):
            return {}
        needs_time = state["publish_calendar"]
        if state.get("start_date") and (state.get("start_time") or not needs_time):
            return {}
        reply = interrupt({
            "stage": "schedule", "date_only": not needs_time, "time_zone": state["time_zone"],
            "question": "권장 수강 시작일을 알려 주세요." if not needs_time else "Calendar 시작 날짜와 시간을 알려 주세요.",
        })
        if reply is False:
            return {"status": "rejected", "explanation": "날짜 입력을 취소했습니다."}
        try:
            if not isinstance(reply, dict):
                raise ValueError("날짜 정보가 필요합니다.")
            if needs_time:
                day, hour, zone = inspect_schedule({**reply, "time_zone": reply.get("time_zone", state["time_zone"])})
                return {"start_date": day.isoformat(), "start_time": hour.isoformat(timespec="minutes"),
                        "time_zone": zone.key}
            return {"start_date": date.fromisoformat(reply["start_date"]).isoformat()}
        except (ValueError, TypeError, KeyError, ZoneInfoNotFoundError):
            return {"status": "blocked", "explanation": "요청한 날짜나 시간을 확인할 수 없습니다."}

    def define_goal(state, agent_graph=None, proposal=None):
        if services.repo.call("read_course", course_id=state["course_id"])["course"]:
            return {"status": "blocked", "explanation": "이미 존재하는 과정입니다. 수정 요청을 사용하세요."}
        reference = None
        if state.get("reference_course_id"):
            course = services.repo.call("read_course", course_id=state["reference_course_id"])["course"]
            if course:
                reference = {"title": course["title"], "goal": course["goal"]}
        goal, updates = decision(services, state, "define_learning_goal", {
            "request": state["request"], "clarification": state["clarification"],
            "reference": reference, "study_minutes": state["study_minutes"],
        }, agent_graph=agent_graph, proposal=proposal)
        return updates if goal is None else {**updates, "goal": goal}

    def outline(state, agent_graph=None, proposal=None):
        start = date.fromisoformat(state["start_date"]) if state["recommend_dates"] and state.get("start_date") else None

        def cards(candidate):
            return outline_lessons(
                state["goal"], candidate["lessons"], study_minutes=state["study_minutes"], start_date=start,
            )

        candidate, updates = decision(services, state, "draft_outline", {
            "request": state["request"], "goal": state["goal"], "lesson_count": lesson_count(state["goal"]),
            "study_minutes": state["study_minutes"],
        }, cards, agent_graph=agent_graph, proposal=proposal)
        return updates if candidate is None else {**updates, "lessons": cards(candidate)}

    def approve_curriculum(state):
        revision = state["action"] == "revise"
        lessons = state["revision_plan"]["lessons"] if revision else state["lessons"]
        approval = interrupt({
            "stage": "curriculum", "course_id": state["course_id"], "goal": state["goal"], "lessons": lessons,
            "course_version": state["current_course"]["version"] if revision else None,
        })
        if approval is not True:
            return {"status": "rejected", "explanation": "커리큘럼 승인이 거절됐습니다."}
        if revision:
            current = services.repo.call("read_course", course_id=state["course_id"])["course"]
            if not current or current["version"] != state["current_course"]["version"]:
                return {"status": "conflict", "explanation": "과정이 바뀌었습니다. 새 수정 요청을 시작하세요."}
        return {"curriculum_approved": True}

    def research(state, agent_graph=None, proposal=None):
        if proposal is not None:
            validate_research(state, proposal)
        actions = research_actions(state)
        if not actions:
            return {"status": "blocked", "explanation": "조사 승인 또는 모델 예산을 확인하세요."}
        target = state["revision_plan"]["lessons"] if state["action"] == "revise" else state["lessons"]
        choice, updates = decision(services, state, "research", {
            "goal": state["goal"], "outline": target, "allowed_actions": sorted(actions),
            "previous_queries": state["searches"], "analysis_log": state["analysis_log"],
            "candidates": [{key: row[key] for key in ("video_id", "title", "duration")}
                           for row in eligible_videos(state).values()],
            "evidence": [{key: row[key] for key in ("id", "concept", "summary")} for row in state["corpus"]],
        }, lambda value: validate_research(state, value), agent_graph=agent_graph, proposal=proposal)
        if choice is None:
            return updates
        action = choice["action"]
        if action == "search_videos":
            query = choice["query"].strip()
            found = services.youtube.search(query)
            return {**updates, "searches": [*state["searches"], query],
                    "candidates": {**state["candidates"], **{row["video_id"]: row for row in found}}}
        if action == "analyze_video":
            video = state["candidates"][choice["video_id"]]
            added, entry, spent = review_candidate(
                services.safety, video, used=updates.get("model_tokens", state["model_tokens"]), limit=state["token_budget"],
            )
            sources = {row["id"]: row for row in [*state["corpus"], *added]}
            return {**updates, "model_tokens": spent, "corpus": list(sources.values()),
                    "analysis_log": [*state["analysis_log"], entry],
                    "video_seconds": state["video_seconds"] + video["duration"],
                    "video_tokens": state["video_tokens"] + entry["tokens"]}
        if action == "report_missing":
            return {**updates, "status": "insufficient_evidence",
                    "missing_topics": choice["missing_topics"], "explanation": choice["reason"]}
        return {**updates, "research_done": True}

    def segment_seconds(ids, source_by_id):
        ensure(len(ids) == len(set(ids)) and set(ids) <= source_by_id.keys(), "검증된 영상 구간만 사용할 수 있습니다.")
        return sum(source_by_id[key]["end"] - source_by_id[key]["start"] for key in ids)

    def attach_sources(state, agent_graph=None, proposal=None):
        sources = {row["id"]: row for row in state["corpus"]}
        cards = {card["lesson_id"]: card for card in state["lessons"]}

        def validate(candidate):
            ids = [item["lesson_id"] for item in candidate["lessons"]]
            ensure(len(ids) == len(cards) and set(ids) == cards.keys(), "승인한 회차마다 영상 구간을 지정하세요.")
            for item in candidate["lessons"]:
                seconds = segment_seconds(item["segment_ids"], sources)
                ensure(seconds <= (cards[item["lesson_id"]]["estimated_minutes"] - 2) * 60 or not seconds,
                       "회차에 읽기와 실습 시간을 남겨 두세요.")

        result, updates = decision(services, state, "attach_lesson_sources", {
            "outline": state["lessons"], "segments": state["corpus"],
        }, validate, agent_graph=agent_graph, proposal=proposal)
        if result is None:
            return updates
        mapped = {item["lesson_id"]: item for item in result["lessons"]}
        missing = [card["title"] for key, card in cards.items() if not mapped[key]["segment_ids"]]
        if missing:
            return {**updates, "status": "insufficient_evidence", "missing_topics": missing,
                    "explanation": "검증된 자료가 부족한 회차가 있습니다."}
        return {**updates, "lessons": [
            {**card, "segment_ids": mapped[key]["segment_ids"], "sources": cited_sources(mapped[key], sources)}
            for key, card in cards.items()
        ]}

    def validate_duration(item, card, sources, ids):
        seconds = segment_seconds(ids, sources)
        minutes = item["reading_minutes"] + item["practice_minutes"]
        maximum = card.get("estimated_minutes", card.get("study_minutes", 120))
        remaining = (maximum * 60 - seconds) // 60
        ensure(minutes <= remaining, f'{card["lesson_id"]}의 회차 한도는 {maximum}분입니다. '
               f"현재 영상 구간을 사용하면 읽기와 실습의 합이 {remaining}분 이하여야 합니다.")

    def write_content(state, agent_graph=None, proposal=None):
        sources = {row["id"]: row for row in state["corpus"]}
        cards = {card["lesson_id"]: card for card in state["lessons"]}
        used = {key for card in cards.values() for key in card["segment_ids"]}

        def validate(candidate):
            ids = [item["lesson_id"] for item in candidate["lessons"]]
            ensure(len(ids) == len(cards) and set(ids) == cards.keys(), "승인한 회차에만 내용을 작성할 수 있습니다.")
            for content in candidate["lessons"]:
                card = cards[content["lesson_id"]]
                validate_duration(content, card, sources, card["segment_ids"])

        result, updates = decision(services, state, "write_lesson_content", {
            "goal": state["goal"], "lessons": state["lessons"],
            "source_segments": [sources[key] for key in sorted(used)],
        }, validate, agent_graph=agent_graph, proposal=proposal)
        if result is None:
            return updates
        contents = {item["lesson_id"]: item for item in result["lessons"]}
        lessons = [{**card, **contents[key]} for key, card in cards.items()]
        for lesson in lessons:
            lesson["markdown"] = lesson_markdown(lesson)
        return {**updates, "lessons": lessons}

    def approve_content(state):
        events = make_events(state, state, services.calendar.calendar_id) if state["publish_calendar"] else []
        approval = interrupt({
            "stage": "content_and_calendar" if events else "content", "course_id": state["course_id"],
            "calendar_id": services.calendar.calendar_id if events else None,
            "lessons": state["lessons"], "events": events,
        })
        if approval is not True:
            return {"status": "rejected", "explanation": "수업 자료 승인이 거절됐습니다."}
        return {"content_approved": True, "events": events}

    def save_creation(state):
        ensure(state["curriculum_approved"] and state["content_approved"], "두 단계의 승인이 필요합니다.")
        index, _ = vector_index(services.embeddings, state["corpus"])
        course = {
            "title": state["goal"]["title"], "goal": state["goal"], "lessons": state["lessons"],
            "completed": [], "index": index, "corpus": state["corpus"], "events": state["events"],
            "study_minutes": state["study_minutes"], "duration_weeks": (state["goal"]["days"] + 6) // 7,
            "missing_topics": state["missing_topics"],
        }
        result = services.repo.call("save_course", course_id=state["course_id"], expected_version=0,
                                    operation=state["operation"], course=course)
        if result["status"] != "saved":
            return {"status": "conflict", "explanation": "같은 ID의 과정이 이미 저장됐습니다."}
        return {"course_version": result["version"], "status": "working" if state["events"] else "saved"}

    def publish_calendar(state):
        ensure(state["content_approved"], "일정 승인이 필요합니다.")
        ensure("create_event" in services.calendar.check(), "Google Calendar MCP에 create_event 도구가 없습니다.")
        results = []
        for event in state["events"]:
            keys = {"operation": state["operation"], "event_key": event["key"]}
            reservation = services.repo.call("calendar_claim", **keys)
            if reservation["status"] == "done":
                results.append(reservation["event"])
                continue
            if reservation["status"] == "pending":
                receipt = services.calendar.find(event)
                if not receipt:
                    raise RuntimeError(f"이전 Calendar 쓰기 결과를 확인할 수 없습니다. 일정 표식 {event['marker']}")
            else:
                try:
                    receipt = services.calendar.create(event)
                except ToolRejected:
                    services.repo.call("calendar_release", **keys)
                    raise
            services.repo.call("calendar_receipt", **keys, event=receipt)
            results.append(receipt)
        return {"status": "saved", "calendar_results": results}

    def retrieve(state):
        course = services.repo.call("read_course", course_id=state["course_id"])["course"]
        if not course:
            return {"status": "insufficient_evidence", "explanation": "저장된 과정을 찾지 못했습니다."}
        if all(lesson["lesson_id"] in course["completed"] for lesson in course["lessons"]):
            return {"status": "insufficient_evidence", "explanation": "수정할 미완료 수업이 없습니다."}
        corpus = course.get("corpus", [])
        reviewed = [row for row in corpus if reviewed_segment(row)]
        index = course.get("index", {}) if len(reviewed) == len(corpus) else {}
        return {
            **retrieve_evidence(state, reviewed, index),
            "current_course": course, "goal": course["goal"],
        }

    def retrieve_evidence(state, corpus, index=None):
        if not corpus:
            return {"corpus": corpus, "retrieved": [], "index": {}}
        query = " ".join(filter(None, (state["request"], state["clarification"])))
        index, retrieved = vector_index(services.embeddings, corpus, index, query)
        return {"corpus": corpus, "retrieved": retrieved, "index": index}

    def refresh_retrieval(state):
        return retrieve_evidence(state, state["corpus"])

    def plan_revision(state, agent_graph=None, proposal=None):
        course = state["current_course"]
        available = {row["lesson_id"] for row in course["lessons"]} - set(course["completed"])

        def validate(candidate):
            ids = [item["lesson_id"] for item in candidate["lessons"]]
            ensure(len(ids) == len(set(ids)) and set(ids) <= available, "미완료 회차만 변경할 수 있습니다.")
            if ids and not state["retrieved"]:
                ensure(candidate["requires_research"], "검증 근거가 없으면 새 개요를 먼저 승인받으세요.")

        revision, updates = decision(services, state, "plan_revision", {
            "request": state["request"], "clarification": state["clarification"], "goal": course["goal"],
            "completed": course["completed"], "lessons": [
                {key: card[key] for key in ("lesson_id", "title", "objective")} for card in course["lessons"]
            ],
            "evidence": state["retrieved"],
        }, validate, agent_graph=agent_graph, proposal=proposal)
        if revision is None:
            return updates
        if not revision["lessons"]:
            return {**updates, "status": "insufficient_evidence", "explanation": revision["reason"]}
        return {**updates, "revision_plan": revision}

    def draft_revision(state, agent_graph=None, proposal=None):
        course = state["current_course"]
        sources = {row["id"]: row for row in state["retrieved"]}
        targets = {row["lesson_id"]: row for row in state["revision_plan"]["lessons"]}
        cards = {row["lesson_id"]: row for row in course["lessons"]}

        def validate(candidate):
            ids = [item["lesson_id"] for item in candidate["replacements"]]
            ensure(not ids or (len(ids) == len(targets) and set(ids) == targets.keys()),
                   "수정 개요에 있는 회차만 변경하세요.")
            for item in candidate["replacements"]:
                card = {"study_minutes": course["study_minutes"], **cards[item["lesson_id"]]}
                validate_duration(item, card, sources, item["segment_ids"])

        revision, updates = decision(services, state, "draft_revision", {
            "request": state["request"], "goal": course["goal"], "targets": list(targets.values()),
            "retrieved": list(sources.values()), "completed": course["completed"],
            "existing_lessons": [cards[key] for key in targets],
        }, validate, agent_graph=agent_graph, proposal=proposal)
        if revision is None:
            return updates
        if not revision["replacements"]:
            return {**updates, "status": "insufficient_evidence", "explanation": revision["reason"]}
        for item in revision["replacements"]:
            key = item["lesson_id"]
            card = {**cards[key], **item, **targets[key], "summary": targets[key]["objective"],
                    "sources": cited_sources(item, sources)}
            cards[key] = {**card, "markdown": lesson_markdown(card)}
        return {**updates, "lessons": list(cards.values()), "explanation": revision["reason"]}

    def approve_revision(state):
        course = state["current_course"]
        old = {row["lesson_id"]: row for row in course["lessons"]}
        approval = interrupt({
            "stage": "revision", "course_id": state["course_id"], "course_version": course["version"],
            "completed": course["completed"], "explanation": state["explanation"],
            "changes": [row for row in state["lessons"] if row != old[row["lesson_id"]]],
        })
        if approval is not True:
            return {"status": "rejected", "explanation": "수정안 승인이 거절됐습니다."}
        return {"revision_approved": True}

    def save_revision(state):
        ensure(state["revision_approved"], "수정안 승인이 필요합니다.")
        course = {**state["current_course"], "lessons": state["lessons"], "index": state["index"], "corpus": state["corpus"]}
        if course["corpus"] and not course["index"]:
            course["index"], _ = vector_index(services.embeddings, course["corpus"])
        expected_version = course.pop("version")
        result = services.repo.call("save_course", course_id=state["course_id"], expected_version=expected_version,
                                    operation=state["operation"], course=course)
        if result["status"] == "conflict":
            return {"status": "conflict", "explanation": "과정이나 진도가 바뀌었습니다. 새 수정 요청을 시작하세요."}
        return {"status": "saved", "course_version": result["version"]}

    if not legacy:
        def seed_agent(state, config: RunnableConfig):
            prepared = {**parse_request(state, config), "run_format": 2}
            if prepared["status"] == "blocked":
                return prepared
            context = {key: prepared[key] for key in (
                "request", "action", "course_id", "study_minutes", "recommend_dates", "publish_calendar",
            )}
            context.update(
                today=datetime.now(ZoneInfo(prepared["time_zone"])).date().isoformat(),
                start_date=state.get("start_date"), start_time=state.get("start_time"),
            )
            return {
                **prepared, "draft_ready": False, "model_calls": 0, "available_courses": [],
                "messages": [HumanMessage(json.dumps(context, ensure_ascii=False))],
            }

        def list_courses(state, fields):
            courses = services.repo.call("list_courses")["courses"]
            return {"available_courses": courses}, {"courses": courses}

        def choose_intent(state, fields):
            ensure(state["action"] == "auto", "이미 생성 또는 수정으로 요청을 결정했습니다.")
            update = interpret(state, proposal=fields)
            return update, update

        def ask_user(state, fields):
            ensure(not state["clarification_count"], "같은 요청에서 이미 답변을 받았습니다.")
            update = clarify({**state, "intent_question": fields["question"]})
            return update, update

        def request_schedule(state, fields):
            ensure(state["action"] == "create", "새 과정의 일정만 요청할 수 있습니다.")
            ensure(state["recommend_dates"] or state["publish_calendar"], "사용자가 요청한 일정만 지정할 수 있습니다.")
            update = dates(state)
            return update, update or {"start_date": state.get("start_date"), "start_time": state.get("start_time")}

        def propose_curriculum(state, fields):
            ensure(state["action"] == "create", "과정 생성 의도를 먼저 결정하세요.")
            if state["recommend_dates"] or state["publish_calendar"]:
                ensure(state.get("start_date") and (not state["publish_calendar"] or state.get("start_time")),
                       "사용자가 요청한 일정의 시작 정보를 먼저 확인하세요.")
            goal = define_goal(state, proposal=fields["goal"])
            if goal.get("status") == "blocked":
                raise ValueError(goal["explanation"])
            plan = outline({**state, **goal}, proposal={"lessons": fields["lessons"]})
            approval = approve_curriculum({**state, **goal, **plan})
            update = {**goal, **plan, **approval}
            return update, {**approval, **goal, **plan}

        def retrieve_course(state, fields):
            ensure(state["action"] == "revise" and state.get("course_id"), "수정할 과정을 먼저 선택하세요.")
            update = refresh_retrieval(state) if state.get("current_course") else retrieve(state)
            if update.get("status") == "insufficient_evidence":
                return update, update
            course = update.get("current_course") or state["current_course"]
            return update, {
                "goal": course["goal"], "completed": course["completed"],
                "lessons": [{key: card[key] for key in ("lesson_id", "title", "objective")}
                            for card in course["lessons"]],
                "evidence": update["retrieved"],
            }

        def propose_revision(state, fields):
            ensure(state["action"] == "revise" and state.get("current_course"), "수정할 과정과 저장된 근거를 먼저 조회하세요.")
            update = plan_revision(state, proposal=fields)
            if update.get("revision_plan"):
                approval = (approve_curriculum({**state, **update}) if fields["requires_research"]
                            else {"curriculum_approved": False})
                update.update(approval)
            return update, update

        def search_videos(state, fields):
            update = research(state, proposal={"action": "search_videos", **fields})
            candidates = eligible_videos({**state, **update}).values()
            return update, {
                "query": fields["query"],
                "candidates": [{key: row[key] for key in ("video_id", "title", "duration")} for row in candidates],
            }

        def analyze_video(state, fields):
            update = research(state, proposal={"action": "analyze_video", **fields})
            if state["action"] == "revise" and update["corpus"] != state["corpus"]:
                update["index"] = {}
            return update, {
                "analysis": update["analysis_log"][-1],
                "evidence": [{key: row[key] for key in ("id", "concept", "summary", "start", "end")}
                             for row in update["corpus"] if row["video_id"] == fields["video_id"]],
            }

        def submit_course(state, fields):
            ensure(state["action"] == "create" and state["curriculum_approved"], "승인된 새 과정의 자료만 제출할 수 있습니다.")
            assignments = {"lessons": [
                {key: item[key] for key in ("lesson_id", "segment_ids")} for item in fields["lessons"]
            ]}
            linked = attach_sources(state, proposal=assignments)
            ensure(not linked.get("missing_topics"), "검증 근거가 부족한 회차: " + ", ".join(linked.get("missing_topics", [])))
            draft = write_content({**state, **linked}, proposal={"lessons": [
                {key: value for key, value in item.items() if key != "segment_ids"} for item in fields["lessons"]
            ]})
            return {**draft, "draft_ready": True}, {"draft_ready": True}

        def submit_revision(state, fields):
            ensure(state["action"] == "revise" and state.get("revision_plan"), "변경할 회차를 먼저 제안하세요.")
            ensure(not state["revision_plan"]["requires_research"] or state["curriculum_approved"],
                   "추가 조사에는 커리큘럼 승인이 필요합니다.")
            ensure(bool(fields["replacements"]), "변경할 자료를 제출하거나 근거가 부족한 이유를 보고하세요.")
            draft = draft_revision(state, proposal=fields)
            return {**draft, "draft_ready": True}, {"draft_ready": True}

        def report_missing(state, fields):
            update = {"status": "insufficient_evidence", "missing_topics": fields["missing_topics"],
                      "explanation": fields["reason"]}
            return update, update

        actions = {
            "list_courses": (EmptyInput, list_courses),
            "interpret_request": (LearningIntent, choose_intent),
            "ask_user": (ClarificationQuestion, ask_user),
            "request_schedule": (EmptyInput, request_schedule),
            "propose_curriculum": (CourseOutline, propose_curriculum),
            "retrieve_course": (EmptyInput, retrieve_course),
            "propose_revision": (RevisionOutline, propose_revision),
            "search_videos": (SearchVideos, search_videos),
            "analyze_video": (AnalyzeVideo, analyze_video),
            "submit_course": (CourseDraft, submit_course),
            "submit_revision": (Revision, submit_revision),
            "report_missing": (MissingEvidence, report_missing),
        }

        def next_step(state):
            if state["status"] != "working":
                return END
            if not state["draft_ready"]:
                return "no_draft"
            return "approve_revision" if state["action"] == "revise" else "approve_content"

        graph = StateGraph(CourseAgentState, input_schema=Request)
        graph.add_node("validate_request", seed_agent)
        graph.add_node("agent", build_course_agent(CourseAgentState, services.agent.model_for, actions))
        graph.add_node("no_draft", lambda state: {
            "status": "blocked", "explanation": "검토에 제출할 학습 자료를 받지 못했습니다.",
        })
        for name, node in {
            "approve_content": approve_content, "save_creation": save_creation, "publish_calendar": publish_calendar,
            "approve_revision": approve_revision, "save_revision": save_revision,
        }.items():
            graph.add_node(name, node)
        graph.add_edge(START, "validate_request")
        graph.add_conditional_edges("validate_request", lambda state: "agent" if state["status"] == "working" else END,
                                    ["agent", END])
        graph.add_conditional_edges("agent", next_step, ["approve_content", "approve_revision", "no_draft", END])
        for source, target in {
            "approve_content": "save_creation", "save_creation": "publish_calendar", "approve_revision": "save_revision",
        }.items():
            graph.add_conditional_edges(source, lambda state, target=target: target if state["status"] == "working" else END,
                                        [target, END])
        for node in ("publish_calendar", "save_revision", "no_draft"):
            graph.add_edge(node, END)
        saver = None if studio else checkpointer if checkpointer is not None else InMemorySaver()
        return graph.compile(checkpointer=saver).with_config({"recursion_limit": 180})

    graph = StateGraph(RunState, input_schema=Request)
    nodes = {
        "validate_request": parse_request, "interpret": interpret, "clarify": clarify, "dates": dates,
        "define_goal": define_goal, "draft_outline": outline, "approve_curriculum": approve_curriculum,
        "research": research, "attach_sources": attach_sources, "write_content": write_content,
        "approve_content": approve_content, "save_creation": save_creation, "publish_calendar": publish_calendar,
        "retrieve": retrieve, "plan_revision": plan_revision, "refresh_retrieval": refresh_retrieval,
        "draft_revision": draft_revision, "approve_revision": approve_revision, "save_revision": save_revision,
    }
    stages = {
        "interpret": "interpret_request", "define_goal": "define_learning_goal", "draft_outline": "draft_outline",
        "research": "research", "attach_sources": "attach_lesson_sources", "write_content": "write_lesson_content",
        "plan_revision": "plan_revision", "draft_revision": "draft_revision",
    }

    def with_agent(node, agent_graph):
        def run(state):
            return node(state, agent_graph)
        return run

    for name, node in nodes.items():
        if name in stages and isinstance(services.agent, LearningAgent):
            node = with_agent(node, services.agent.build_graph(stages[name]))
        graph.add_node(name, node)
    graph.add_edge(START, "validate_request")

    def active(route):
        def proceed(state):
            return route(state) if state["status"] == "working" else END
        return proceed

    def start_route(state):
        return {"auto": "interpret", "create": "dates", "revise": "retrieve"}[state["action"]]

    def intent_route(state):
        return "clarify" if state.get("intent_question") else start_route(state)

    def research_route(state):
        if not state["research_done"]:
            return "research"
        return "attach_sources" if state["action"] == "create" else "refresh_retrieval"

    graph.add_conditional_edges("validate_request", active(start_route), ["interpret", "dates", "retrieve", END])
    graph.add_conditional_edges("interpret", active(intent_route), ["clarify", "dates", "retrieve", END])
    graph.add_conditional_edges("research", active(research_route), ["research", "attach_sources", "refresh_retrieval", END])
    graph.add_conditional_edges("plan_revision", active(
        lambda state: "approve_curriculum" if state["revision_plan"]["requires_research"] else "draft_revision",
    ), ["approve_curriculum", "draft_revision", END])
    transitions = {
        "clarify": "interpret", "dates": "define_goal", "define_goal": "draft_outline",
        "draft_outline": "approve_curriculum", "approve_curriculum": "research",
        "attach_sources": "write_content", "write_content": "approve_content",
        "approve_content": "save_creation", "save_creation": "publish_calendar",
        "retrieve": "plan_revision", "refresh_retrieval": "draft_revision",
        "draft_revision": "approve_revision", "approve_revision": "save_revision",
    }
    for source, target in transitions.items():
        graph.add_conditional_edges(source, active(lambda state, target=target: target), [target, END])
    graph.add_edge("publish_calendar", END)
    graph.add_edge("save_revision", END)
    saver = None if studio else checkpointer if checkpointer is not None else InMemorySaver()
    return graph.compile(checkpointer=saver).with_config({"recursion_limit": 64})
