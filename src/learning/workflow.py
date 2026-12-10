import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import TypedDict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ..integrations.connections import CalendarMCP, SQLiteMCP, ToolRejected
from ..integrations.providers import (
    Embeddings, GeminiVideo, ProviderError, YouTube, embedding_document, secret,
)
from .agent import GUARD, LearningAgent
from .course import lesson_count, outline_lessons
from .research import review_candidate, reviewed_segment
from .video_safety import VideoSafety

COURSE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_SEARCHES = 5
MAX_ANALYSES = 12
MIN_RELEVANCE = 0.35


class Request(TypedDict, total=False):
    request: str
    action: str
    course_id: str
    provider: str
    start_date: str
    start_time: str
    time_zone: str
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
    curriculum_approved: bool
    content_approved: bool
    revision_approved: bool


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


def decision(services, state, name, evidence, validate=lambda args: None, *, agent_graph=None):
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
    action = state.get("action", "")
    course_id = state.get("course_id", "")
    provider = state.get("provider") or secret("LEFA_AGENT_PROVIDER") or "gemini"
    event_date = state.get("start_date")
    event_time = state.get("start_time")
    time_zone = state.get("time_zone", "Asia/Seoul")
    study_minutes = state.get("study_minutes", 120)
    video_budget = state.get("video_budget_seconds", 7200)
    token_budget = state.get("token_budget", 140_000)
    try:
        ensure(0 < len(request) <= 4000 and not GUARD.search(request), "학습 요청이 비어 있거나 입력 정책을 위반했습니다.")
        ensure(action in {"create", "revise"} and COURSE_ID.fullmatch(course_id), "작업 또는 과정 ID가 잘못됐습니다.")
        ensure(provider in {"gemini", "hai", "ollama"}, "지원하는 모델 공급자를 선택하세요.")
        ensure(type(study_minutes) is int and 1 <= study_minutes <= 720, "하루 학습 시간은 1~720분입니다.")
        ensure(type(video_budget) is int and 1 <= video_budget <= 28800, "영상 분석 한도는 1초~8시간입니다.")
        ensure(type(token_budget) is int and 1 <= token_budget <= 2_000_000, "토큰 예산이 잘못됐습니다.")
        if action == "create" and (event_date or event_time):
            date.fromisoformat(event_date or "")
            ensure(re.fullmatch(r"[0-9]{2}:[0-9]{2}", event_time or ""), "시작 시간은 HH:MM으로 입력하세요.")
            time.fromisoformat(event_time)
            ZoneInfo(time_zone)
    except (ValueError, TypeError, ZoneInfoNotFoundError) as error:
        return {"status": "blocked", "explanation": str(error)}
    return {
        "request": request, "provider": provider, "operation": str(config["configurable"]["thread_id"]),
        "status": "working", "study_minutes": study_minutes, "video_budget_seconds": video_budget,
        "token_budget": token_budget, "model_tokens": 0, "tool_audit": [], "time_zone": time_zone,
        "curriculum_approved": False, "content_approved": False, "revision_approved": False,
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
        start = datetime.combine(start_date + timedelta(days=i), start_time)
        end = start + timedelta(minutes=state["study_minutes"])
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


def make_graph(services, checkpointer=None, *, studio=False):
    def define_goal(state, agent_graph=None):
        if services.repo.call("read_course", course_id=state["course_id"])["course"]:
            return {"status": "blocked", "explanation": "이미 존재하는 과정입니다. 수정 명령을 사용하세요."}
        goal, updates = decision(services, state, "define_learning_goal", {"request": state["request"]},
                                 agent_graph=agent_graph)
        if goal is None:
            return updates
        return {
            **updates, "goal": goal, "search_query": goal["search_query"], "searches": [],
            "analysis_log": [], "video_seconds": 0, "video_tokens": 0, "corpus": [],
        }

    def discover(state, agent_graph=None):
        ensure(state["curriculum_approved"], "조사 전에 커리큘럼 승인이 필요합니다.")
        query = state["search_query"]
        seen = {entry["video_id"] for entry in state["analysis_log"]}
        left = state["video_budget_seconds"] - state["video_seconds"]
        videos = {
            item["video_id"]: item for item in services.youtube.search(query)
            if item["video_id"] not in seen and 0 < item["duration"] <= left
        }
        searches = [*state["searches"], query]
        updates = {"searches": searches}
        if not videos:
            return updates

        def validate(candidate):
            ids = candidate["video_ids"]
            ensure(len(ids) == len(set(ids)) and set(ids) <= videos.keys(), "검색 결과에 없는 영상입니다.")

        ranked, result = decision(services, state, "filter_video_titles", {
            "goal": state["goal"], "query": query,
            "candidates": [{key: item[key] for key in ("video_id", "title", "channel")} for item in videos.values()],
        }, validate, agent_graph=agent_graph)
        updates.update(result)
        if ranked is None:
            return updates

        # At most two from the initial shortlist, then one per targeted follow-up.
        maximum = 2 if len(searches) == 1 else 1
        corpus, log = list(state["corpus"]), list(state["analysis_log"])
        seconds, tokens = state["video_seconds"], state["video_tokens"]
        model_tokens = updates["model_tokens"]
        analyzed = 0
        for identifier in ranked["video_ids"]:
            video = videos[identifier]
            if analyzed >= maximum or len(log) >= MAX_ANALYSES or model_tokens >= state["token_budget"]:
                break
            if seconds + video["duration"] > state["video_budget_seconds"]:
                continue
            seconds += video["duration"]
            analyzed += 1
            segments, entry, model_tokens = review_candidate(
                services.safety, video, used=model_tokens, limit=state["token_budget"],
            )
            tokens += entry["tokens"]
            corpus.extend(segments)
            log.append(entry)
        return {**updates, "corpus": corpus, "analysis_log": log, "video_seconds": seconds,
                "video_tokens": tokens, "model_tokens": model_tokens}

    def assess(state, agent_graph=None):
        assessment, updates = decision(services, state, "assess_coverage", {
            "goal": state["goal"], "previous_queries": state["searches"],
            "evidence": [{"concept": item["concept"], "summary": item["summary"]} for item in state["corpus"]],
            "remaining_analysis_seconds": state["video_budget_seconds"] - state["video_seconds"],
        }, agent_graph=agent_graph)
        if assessment is None:
            return updates
        missing = assessment["missing_topics"] or ([] if state["corpus"] else state["goal"]["topics"])
        query = assessment["next_query"].strip() if missing else ""
        can_search = (
            query and query.casefold() not in {item.casefold() for item in state["searches"]}
            and len(state["searches"]) < MAX_SEARCHES and len(state["analysis_log"]) < MAX_ANALYSES
            and state["video_seconds"] < state["video_budget_seconds"]
        )
        if can_search:
            updates.update(search_query=query)
        elif not state["corpus"]:
            updates.update(status="insufficient_evidence", explanation="분석 한도 안에서 수업으로 쓸 영상 구간을 찾지 못했습니다.")
        else:
            updates.update(search_query="")
        return {**updates, "missing_topics": missing}

    def outline(state, agent_graph=None):
        start = date.fromisoformat(state["start_date"]) if state.get("start_date") else None

        def validate(candidate):
            outline_lessons(state["goal"], candidate["lessons"], study_minutes=state["study_minutes"], start_date=start)

        candidate, updates = decision(services, state, "draft_outline", {
            "request": state["request"], "goal": state["goal"], "lesson_count": lesson_count(state["goal"]),
            "study_minutes": state["study_minutes"],
        }, validate, agent_graph=agent_graph)
        if candidate is None:
            return updates
        return {**updates, "lessons": outline_lessons(
            state["goal"], candidate["lessons"], study_minutes=state["study_minutes"], start_date=start,
        )}

    def draft(state, agent_graph=None):
        source_by_id = {item["id"]: item for item in state["corpus"]}

        def validate(candidate):
            lessons = candidate["lessons"]
            ensure(len(lessons) == len(state["lessons"]), "승인한 회차마다 영상 구간을 지정하세요.")
            for lesson in lessons:
                ids = lesson["segment_ids"]
                ensure(len(ids) == len(set(ids)) and set(ids) <= source_by_id.keys(), "분석 근거에 없는 구간입니다.")
                seconds = sum(source_by_id[key]["end"] - source_by_id[key]["start"] for key in ids)
                ensure(seconds <= state["study_minutes"] * 60, "하루 학습 시간을 초과했습니다.")

        curriculum, updates = decision(services, state, "draft_curriculum", {
            "request": state["request"], "goal": state["goal"], "segments": state["corpus"], "outline": state["lessons"],
            "missing_topics": state["missing_topics"], "study_minutes": state["study_minutes"],
        }, validate, agent_graph=agent_graph)
        if curriculum is None:
            return updates
        lessons = [{**card, "segment_ids": lesson["segment_ids"], "sources": cited_sources(lesson, source_by_id)}
                   for card, lesson in zip(state["lessons"], curriculum["lessons"], strict=True)]
        return {**updates, "lessons": lessons}

    def approve_curriculum(state):
        approval = interrupt({
            "stage": "curriculum", "course_id": state["course_id"], "goal": state["goal"], "lessons": state["lessons"],
        })
        if approval is True:
            return {"curriculum_approved": True}
        return {"status": "rejected", "explanation": "커리큘럼 승인이 거절됐습니다."}

    def write_content(state, agent_graph=None):
        ensure(state["curriculum_approved"], "커리큘럼 승인이 필요합니다.")
        by_id = {item["id"]: item for item in state["corpus"]}
        required = {lesson["lesson_id"] for lesson in state["lessons"]}
        used = sorted({key for lesson in state["lessons"] for key in lesson["segment_ids"]})

        def validate(candidate):
            ids = [lesson["lesson_id"] for lesson in candidate["lessons"]]
            ensure(len(ids) == len(required) and set(ids) == required, "승인한 수업에만 내용을 작성할 수 있습니다.")

        content, updates = decision(services, state, "write_lesson_content", {
            "goal": state["goal"], "lessons": state["lessons"], "source_segments": [by_id[key] for key in used],
        }, validate, agent_graph=agent_graph)
        if content is None:
            return updates
        additions = {lesson["lesson_id"]: lesson for lesson in content["lessons"]}
        return {**updates, "lessons": [{**lesson, **additions[lesson["lesson_id"]]} for lesson in state["lessons"]]}

    def propose_schedule(state):
        if state.get("start_date"):
            specification = state
        else:
            specification = interrupt({
                "stage": "schedule", "course_id": state["course_id"], "time_zone": state["time_zone"],
                "study_minutes": state["study_minutes"], "days_with_lessons": len(state["lessons"]),
            })
        if specification is False:
            return {"status": "rejected", "explanation": "일정 입력이 취소됐습니다."}
        return {"events": make_events(state, specification, services.calendar.calendar_id)}

    def approve_content(state):
        approval = interrupt({
            "stage": "content_and_calendar", "course_id": state["course_id"],
            "calendar_id": state["events"][0]["calendar_id"],
            "lessons": state["lessons"], "events": state["events"],
        })
        if approval is True:
            return {"content_approved": True}
        return {"status": "rejected", "explanation": "콘텐츠 또는 일정 승인이 거절됐습니다."}

    def save_creation(state):
        ensure(state["curriculum_approved"] and state["content_approved"], "두 단계의 승인이 필요합니다.")
        index, _ = vector_index(services.embeddings, state["corpus"])
        course = {
            "title": state["goal"]["title"], "goal": state["goal"], "lessons": state["lessons"],
            "completed": [], "index": index, "corpus": state["corpus"], "events": state["events"],
            "study_minutes": state["study_minutes"], "missing_topics": state["missing_topics"],
        }
        result = services.repo.call("save_course", course_id=state["course_id"], expected_version=0,
                                    operation=state["operation"], course=course)
        if result["status"] != "saved":
            return {"status": "conflict", "explanation": "같은 ID의 과정이 이미 저장됐습니다. 일정을 등록하지 않았습니다."}
        return {"course_version": result["version"]}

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
        result = services.repo.call("read_course", course_id=state["course_id"])
        course = result["course"]
        if not course:
            return {"status": "insufficient_evidence", "explanation": "저장된 과정을 찾지 못했습니다."}
        if all(lesson["lesson_id"] in course["completed"] for lesson in course["lessons"]):
            return {"status": "insufficient_evidence", "explanation": "수정할 미완료 수업이 없습니다."}
        approved = [segment for segment in course["corpus"] if reviewed_segment(segment)]
        if not approved:
            return {"status": "insufficient_evidence", "explanation": "안전 판정을 통과한 기존 영상 근거가 없습니다."}
        existing_index = course["index"] if len(approved) == len(course["corpus"]) else {}
        index, retrieved = vector_index(services.embeddings, approved, existing_index, state["request"])
        if not retrieved:
            return {"status": "insufficient_evidence", "explanation": "이 과정에 수집한 영상에서 변경 요청의 근거를 찾지 못했습니다."}
        return {"current_course": course, "retrieved": retrieved, "index": index, "corpus": approved}

    def draft_revision(state, agent_graph=None):
        course = state["current_course"]
        source_by_id = {item["id"]: item for item in state["retrieved"]}
        future = {item["lesson_id"] for item in course["lessons"]} - set(course["completed"])

        def validate(candidate):
            lessons = candidate["replacements"]
            lesson_ids = [item["lesson_id"] for item in lessons]
            ensure(len(lesson_ids) == len(set(lesson_ids)) and set(lesson_ids) <= future, "미완료 수업만 수정할 수 있습니다.")
            for lesson in lessons:
                ids = lesson["segment_ids"]
                ensure(len(ids) == len(set(ids)) and set(ids) <= source_by_id.keys(), "회수한 근거만 사용할 수 있습니다.")
                seconds = sum(source_by_id[key]["end"] - source_by_id[key]["start"] for key in ids)
                ensure(seconds <= course["study_minutes"] * 60, "하루 학습 시간을 초과했습니다.")

        revision, updates = decision(services, state, "draft_revision", {
            "request": state["request"], "goal": course["goal"], "completed": course["completed"],
            "existing_lessons": course["lessons"], "retrieved": state["retrieved"],
        }, validate, agent_graph=agent_graph)
        if revision is None:
            return updates
        if not revision["replacements"]:
            return {**updates, "status": "insufficient_evidence", "explanation": revision["reason"]}
        replacements = {lesson["lesson_id"]: {**lesson, "sources": cited_sources(lesson, source_by_id)}
                        for lesson in revision["replacements"]}
        lessons = [replacements.get(lesson["lesson_id"], lesson) for lesson in course["lessons"]]
        return {**updates, "lessons": lessons, "explanation": revision["reason"]}

    def approve_revision(state):
        current = state["current_course"]
        old_lessons = {item["lesson_id"]: item for item in current["lessons"]}
        approval = interrupt({
            "stage": "revision", "course_id": state["course_id"], "completed": current["completed"],
            "changes": [lesson for lesson in state["lessons"] if lesson != old_lessons[lesson["lesson_id"]]],
            "explanation": state["explanation"],
        })
        if approval is True:
            return {"revision_approved": True}
        return {"status": "rejected", "explanation": "수정안 승인이 거절됐습니다."}

    def save_revision(state):
        ensure(state["revision_approved"], "수정안 승인이 필요합니다.")
        course = {**state["current_course"], "lessons": state["lessons"], "index": state["index"], "corpus": state["corpus"]}
        expected_version = course.pop("version")
        result = services.repo.call("save_course", course_id=state["course_id"], expected_version=expected_version,
                                    operation=state["operation"], course=course)
        if result["status"] == "conflict":
            return {"status": "conflict", "explanation": "승인 대기 중 과정이나 진도가 바뀌었습니다. 새 수정 요청을 시작하세요."}
        return {"status": "saved", "course_version": result["version"]}

    graph = StateGraph(RunState, input_schema=Request)
    nodes = {
        "validate_request": parse_request, "define_goal": define_goal, "draft_outline": outline,
        "discover": discover, "assess": assess,
        "draft_curriculum": draft, "approve_curriculum": approve_curriculum, "write_content": write_content,
        "propose_schedule": propose_schedule, "approve_content": approve_content, "save_creation": save_creation,
        "publish_calendar": publish_calendar, "retrieve": retrieve, "draft_revision": draft_revision,
        "approve_revision": approve_revision, "save_revision": save_revision,
    }

    decision_stages = {
        "define_goal": "define_learning_goal", "draft_outline": "draft_outline", "discover": "filter_video_titles",
        "assess": "assess_coverage", "draft_curriculum": "draft_curriculum",
        "write_content": "write_lesson_content", "draft_revision": "draft_revision",
    }

    def with_agent(node, agent_graph):
        def run(state):
            return node(state, agent_graph)

        return run

    for name, node in nodes.items():
        if name in decision_stages and isinstance(services.agent, LearningAgent):
            node = with_agent(node, services.agent.build_graph(decision_stages[name]))
        graph.add_node(name, node)
    graph.add_edge(START, "validate_request")

    def route_start(state):
        if state["status"] != "working":
            return END
        return "define_goal" if state["action"] == "create" else "retrieve"

    def route_assessment(state):
        if state["status"] != "working":
            return END
        return "discover" if state["search_query"] else "draft_curriculum"

    graph.add_conditional_edges("validate_request", route_start, ["define_goal", "retrieve", END])
    graph.add_conditional_edges("assess", route_assessment, ["discover", "draft_curriculum", END])
    transitions = {
        "define_goal": "draft_outline", "draft_outline": "approve_curriculum",
        "approve_curriculum": "discover", "discover": "assess", "draft_curriculum": "write_content",
        "write_content": "propose_schedule",
        "propose_schedule": "approve_content", "approve_content": "save_creation", "save_creation": "publish_calendar",
        "retrieve": "draft_revision", "draft_revision": "approve_revision", "approve_revision": "save_revision",
    }
    for source, target in transitions.items():
        def route(state, target=target):
            return target if state["status"] == "working" else END

        graph.add_conditional_edges(source, route, [target, END])
    graph.add_edge("publish_calendar", END)
    graph.add_edge("save_revision", END)
    saver = None if studio else checkpointer if checkpointer is not None else InMemorySaver()
    return graph.compile(checkpointer=saver)
