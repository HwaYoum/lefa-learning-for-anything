import argparse
import json
import re
import sys
from uuid import uuid4

from dotenv import load_dotenv
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from .config import data_dir
from .integrations.oauth import authorize_calendar
from .integrations.providers import ProviderError, VIDEO_ID, normalize_segments
from .learning.agent import LearningAgent
from .learning.demo import demo_services
from .learning.workflow import inspect_schedule, live_services, make_graph, needs_legacy_graph

THREAD_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


def as_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def timecode(seconds):
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def show_lessons(items):
    for lesson in items:
        print(f"\n{lesson['lesson_id']} · {lesson['title']}\n  {lesson['objective']}")
        previous_video = None
        for source in lesson.get("sources", []):
            source_id = source.get("id") or ""
            video = source_id.partition(":")[0] or source["url"].partition("&t=")[0]
            if video != previous_video:
                print(f"  영상 · {source['title']}")
                previous_video = video
            segment = f"{timecode(source['start'])}–{timecode(source['end'])}"
            if source.get("concept"):
                segment += f" · {source['concept']}"
            print(f"    {segment} · {source['url']}")
        for note in lesson.get("notes", []):
            print(f"  - {note}")
        if lesson.get("practice"):
            print(f"  연습 · {lesson['practice']}\n  확인 질문 · {lesson['recap_question']}")


def show_interrupt(value):
    stage = value["stage"]
    if stage == "curriculum":
        print(f"\n조사 전 커리큘럼 초안 · {value['goal']['title']}")
        show_lessons(value["lessons"])
    elif stage in {"schedule", "clarify"}:
        print("\n" + value["question"])
    elif stage in {"content", "content_and_calendar"}:
        print("\n수업 자료 및 일정 초안" if value["events"] else "\n수업 자료 초안")
        show_lessons(value["lessons"])
        for event in value["events"]:
            print(f"  {event['start']} – {event['end']} ({event['time_zone']}) · {event['summary']}")
    else:
        print("\n수정안 · " + value["explanation"])
        if value["completed"]:
            print("완료한 수업 · " + ", ".join(value["completed"]))
        show_lessons(value["changes"])


def ask(value):
    if value["stage"] == "clarify":
        return input("답변 > ").strip() or None
    if value["stage"] == "schedule":
        while True:
            day = input("시작일 YYYY-MM-DD, 취소 cancel > ").strip()
            if day.lower() == "cancel":
                return False
            if value.get("date_only"):
                return {"start_date": day}
            hour = input("시작 시간 HH:MM > ").strip()
            info = {"start_date": day, "start_time": hour, "time_zone": value["time_zone"]}
            try:
                inspect_schedule(info)
            except (TypeError, ValueError, KeyError):
                print("날짜와 시간 형식을 확인하세요.")
            else:
                return info
    while True:
        answer = input("승인 yes / 거절 no / 나중에 later > ").strip().lower()
        if answer in {"yes", "no", "later"}:
            return {"yes": True, "no": False, "later": None}[answer]


def run_flow(graph, thread, payload, *, pause=False, force_decision=None):
    if not THREAD_ID.fullmatch(thread):
        raise ValueError("스레드 ID는 영문자, 숫자, 밑줄, 하이픈 1~80자여야 합니다.")
    config = {"configurable": {"thread_id": thread}, "recursion_limit": 180}
    snapshot = graph.get_state(config)
    print(f"스레드 · {thread}", flush=True)
    if payload is not None:
        if snapshot.values:
            raise ValueError("이미 존재하는 스레드입니다. resume 또는 audit을 사용하세요.")
        result = graph.invoke(payload, config)
    elif not snapshot.values:
        raise ValueError("해당 스레드가 없습니다. --demo 설정과 스레드 ID를 확인하세요.")
    elif snapshot.interrupts:
        result = {"__interrupt__": snapshot.interrupts}
    elif snapshot.next:
        result = graph.invoke(None, config)
    else:
        result = snapshot.values

    while pending := result.get("__interrupt__", ()):
        review = pending[0].value
        show_interrupt(review)
        if force_decision is not None and review["stage"] not in {"schedule", "clarify"}:
            answer, force_decision = force_decision, None
        elif pause:
            answer = None
        else:
            try:
                answer = ask(review)
            except (EOFError, KeyboardInterrupt):
                answer = None
        if answer is None:
            print(f"승인 대기 · resume {thread}")
            return 0
        result = graph.invoke(Command(resume=answer), config)

    output = {key: result[key] for key in ("status", "course_id", "course_version", "explanation", "searches",
                                            "video_seconds", "video_tokens", "model_tokens", "missing_topics",
                                            "calendar_results") if key in result}
    as_json(output)
    return 0 if result.get("status") in {"saved", "rejected"} else 2


def cli_parser():
    parser = argparse.ArgumentParser(description="Lefa 커리큘럼 백엔드")
    parser.add_argument("--demo", action="store_true", help="외부 계정 없이 고정 SQL 데이터 사용")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "revise"):
        command = sub.add_parser(name)
        command.add_argument("request")
        command.add_argument("--course", required=True)
        command.add_argument("--thread")
        command.add_argument("--provider", choices=("gemini", "hai", "ollama"))
        command.add_argument("--token-budget", type=int, default=140_000)
        command.add_argument("--pause", action="store_true")
        if name == "create":
            command.add_argument("--calendar", action="store_true", help="승인한 수업 일정을 Google Calendar에 등록")
            command.add_argument("--start-date")
            command.add_argument("--start-time")
            command.add_argument("--time-zone", default="Asia/Seoul")
            command.add_argument("--study-minutes", type=int, default=120)
            command.add_argument("--video-budget-minutes", type=int, default=120)
    resume = sub.add_parser("resume")
    resume.add_argument("thread")
    resume.add_argument("--decision", choices=("yes", "no"))
    resume.add_argument("--pause", action="store_true")
    audit = sub.add_parser("audit")
    audit.add_argument("thread")
    sub.add_parser("list")
    show = sub.add_parser("show")
    show.add_argument("course")
    complete = sub.add_parser("complete")
    complete.add_argument("course")
    complete.add_argument("lesson")
    sub.add_parser("calendar-auth")
    sub.add_parser("calendar-check")
    probe = sub.add_parser("probe")
    probe.add_argument("service", choices=("agent", "embeddings", "youtube", "video"))
    probe.add_argument("--provider", choices=("gemini", "hai", "ollama"))
    probe.add_argument("--query", default="SQL SELECT 입문")
    probe.add_argument("--video-id")
    probe.add_argument("--duration", type=int)
    return parser


def probe_service(services, args):
    if args.service == "youtube":
        as_json(services.youtube.search(args.query))
    elif args.service == "embeddings":
        providers = [args.provider] if args.provider else services.embeddings.available()[:1]
        if not providers or providers[0] not in services.embeddings.available():
            raise ValueError("사용 가능한 임베딩 공급자 또는 키를 확인하세요.")
        provider = providers[0]
        vectors = services.embeddings.embed(provider, ["title: SQL | text: SELECT는 결과 열을 선택한다."])
        as_json({"space": services.embeddings.space(provider), "dimensions": len(vectors[0])})
    elif args.service == "video":
        if not args.video_id or not VIDEO_ID.fullmatch(args.video_id) or not 0 < (args.duration or 0) <= 7200:
            raise ValueError("YouTube 영상 ID와 7200초 이하 길이(초)를 입력하세요.")
        video = {"video_id": args.video_id, "title": "검증용 영상", "channel": "", "duration": args.duration}
        analysis, tokens = services.video.analyze(video, {"title": args.query, "level": "입문", "topics": [args.query]})
        as_json({"suitable": analysis["suitable"], "reason": analysis["reason"], "tokens": tokens,
                 "segments": normalize_segments(video, analysis)[:3]})
    else:
        provider = args.provider or "gemini"
        result, tokens, audit, blocked = LearningAgent().decide(
            "define_learning_goal", {"request": "SQL SELECT를 하루에 배우고 싶어"},
            provider=provider, used=0, limit=10_000, validate=lambda result: None,
        )
        as_json({"provider": provider, "model_tokens": tokens, "tool_audit": audit, "blocked": blocked})
        return 0 if result else 2
    return 0


def main():
    load_dotenv(override=True)
    parser = cli_parser()
    args = parser.parse_args()
    root = data_dir()
    data = root / "demo" if args.demo else root
    data.mkdir(parents=True, exist_ok=True)
    services = demo_services(data) if args.demo else live_services(data)
    command = args.command
    if args.demo and command in {"calendar-auth", "calendar-check", "probe"}:
        parser.error("외부 연동 명령은 --demo 없이 실행하세요.")
    try:
        if command == "probe":
            return probe_service(services, args)
        if command == "calendar-auth":
            authorize_calendar(services.calendar)
            print("OAuth 토큰을 저장했습니다. calendar-check로 도구 연결을 확인하세요.")
            return 0
        if command == "calendar-check":
            tools = services.calendar.check()
            as_json({"calendar_mcp_tools": tools})
            return 0 if "create_event" in tools else 2
        if command == "list":
            as_json(services.repo.call("list_courses"))
            return 0
        if command == "show":
            course = services.repo.call("read_course", course_id=args.course)["course"]
            if course is None:
                raise ValueError("저장된 과정을 찾지 못했습니다.")
            show_lessons(course["lessons"])
            print(f"\n완료 · {', '.join(course['completed']) or '아직 없음'}")
            return 0
        if command == "complete":
            as_json(services.repo.call("complete_lesson", course_id=args.course, lesson_id=args.lesson))
            return 0

        with SqliteSaver.from_conn_string(str(data / "checkpoints.sqlite3")) as saver:
            config = {"configurable": {"thread_id": args.thread}} if command in {"audit", "resume"} else None
            graph = make_graph(services, saver, legacy=config is not None and needs_legacy_graph(saver, config))
            if command == "audit":
                snapshot = graph.get_state({"configurable": {"thread_id": args.thread}})
                keys = ("status", "model_tokens", "video_tokens", "video_seconds", "tool_audit", "analysis_log",
                        "searches", "calendar_results", "course_version")
                as_json({**{key: snapshot.values[key] for key in keys if key in snapshot.values},
                         "next": snapshot.next, "interrupts": [item.value["stage"] for item in snapshot.interrupts]})
                return 0 if snapshot.values else 2
            if command == "resume":
                force = {"yes": True, "no": False, None: None}[args.decision]
                return run_flow(graph, args.thread, None, pause=args.pause, force_decision=force)
            payload = {"request": args.request, "action": command, "course_id": args.course,
                       "provider": args.provider, "token_budget": args.token_budget}
            if command == "create":
                payload.update(study_minutes=args.study_minutes, video_budget_seconds=args.video_budget_minutes * 60,
                               time_zone=args.time_zone, publish_calendar=args.calendar)
                if args.start_date:
                    payload["start_date"] = args.start_date
                if args.start_time:
                    payload["start_time"] = args.start_time
            return run_flow(graph, args.thread or uuid4().hex, payload, pause=args.pause)
    except (ProviderError, ValueError, RuntimeError) as error:
        print(f"오류 · {error}", file=sys.stderr)
        return 2
    except Exception as error:
        status = getattr(error, "status_code", "")
        print(f"연동 오류 · {type(error).__name__} {status}".rstrip(), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
