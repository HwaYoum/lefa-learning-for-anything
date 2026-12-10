"""Deterministic SQL fixtures for exercising the graph without external accounts."""
from typing import Any

from langchain.messages import AIMessage
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.outputs import ChatGeneration, ChatResult

from ..integrations.connections import SQLiteMCP
from .models import VideoAnalysis
from .research import eligible_videos, research_actions
from .video_safety import VIDEO_SAFETY_POLICY_VERSION
from .workflow import Services

VIDEOS = {
    "SQLdemo0001": {"video_id": "SQLdemo0001", "title": "[데모] SQL SELECT와 GROUP BY", "channel": "Lefa", "duration": 660},
    "SQLdemo0002": {"video_id": "SQLdemo0002", "title": "[데모] SQL JOIN", "channel": "Lefa", "duration": 540},
}
SELECT = "SQLdemo0001:30-180"
GROUP = "SQLdemo0001:250-420"
JOIN = "SQLdemo0002:50-215"


class DemoYouTube:
    def search(self, query):
        return [VIDEOS["SQLdemo0002" if "JOIN" in query else "SQLdemo0001"]]


class DemoVideo:
    def __init__(self):
        self.calls = []

    def analyze(self, video, goal):
        self.calls.append(video["video_id"])

        def segment(concept, start, end, summary, observation):
            return {
                "start": start, "end": end, "concept": concept, "summary": summary,
                "observed_evidence": observation, "keywords": [concept], "evidence_type": "both", "confidence": "high",
            }

        if "0001" in video["video_id"]:
            segments = [
                segment("SELECT", 30, 180, "SELECT는 결과에 포함할 열을 지정하고 FROM은 테이블을 지정한다.",
                        "화면에서 SELECT name FROM students를 실행해 이름 열을 조회한다."),
                segment("GROUP BY", 250, 420, "GROUP BY로 행을 그룹으로 모으고 COUNT로 그룹별 행을 센다.",
                        "화면에서 전공별로 학생 수를 세는 집계 쿼리를 작성한다."),
            ]
        else:
            segments = [
                segment("JOIN", 50, 215, "JOIN에서 공통 키를 지정해 서로 다른 테이블의 행을 연결한다.",
                        "학생과 전공 테이블을 major_id 키로 연결하는 예제를 실행한다."),
            ]
        payload = {"suitable": True, "reason": "학습 개념을 코드로 재현하는 풀이가 있습니다.", "segments": segments}
        return VideoAnalysis.model_validate(payload).model_dump(), 1000


class DemoEmbeddings:
    def available(self):
        return ["demo"]

    def space(self, provider):
        return "demo:sql:v1"

    def embed(self, provider, inputs):
        result = []
        for text in inputs:
            key = text.upper()
            if "JOIN" in key:
                result.append([0.0, 0.0, 1.0, 0.0])
            elif "GROUP BY" in (key.split("| TEXT:", 1)[-1]):
                result.append([0.0, 1.0, 0.0, 0.0])
            elif "SELECT" in key:
                result.append([1.0, 0.0, 0.0, 0.0])
            else:
                result.append([0.0, 0.0, 0.0, 1.0])
        return result


class DemoSafety:
    def __init__(self, video):
        self.video = video

    def check(self, video, *, used, limit):
        analysis, tokens = self.video.analyze(video, {})
        observations = [
            {"start": row["start"], "end": row["end"], "concept": row["concept"],
             "audio": row["summary"], "visual": row["observed_evidence"],
             "audio_confirmed": True, "visual_confirmed": True}
            for row in analysis["segments"]
        ]
        return {"verdict": "ALLOW", "policy_version": VIDEO_SAFETY_POLICY_VERSION,
                "reason": "정해 둔 데모 영상 관찰입니다.", "observations": observations}, used + tokens


class DemoCalendar:
    calendar_id = "demo"

    def __init__(self):
        self.events = []

    def check(self):
        return ["create_event"]

    def create(self, event):
        saved = {"id": f"demo-{len(self.events) + 1}", **event}
        self.events.append(saved)
        return saved

    def find(self, event):
        return next((saved for saved in self.events if saved["marker"] == event["marker"]), None)


class DemoModel(BaseChatModel):
    choose: Any
    state: dict

    @property
    def _llm_type(self):
        return "lefa-demo"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        name, arguments = self.choose(self.state)
        message = AIMessage(
            content="",
            tool_calls=[{"name": name, "args": arguments, "id": f"demo-{self.state.get('model_calls', 0)}"}],
            usage_metadata={"input_tokens": 70, "output_tokens": 5, "total_tokens": 75},
        )
        return ChatResult(generations=[ChatGeneration(message=message)])


class DemoAgent:
    def model_for(self, state):
        return DemoModel(choose=self.choose, state=state)

    def choose(self, state):
        def fixture(name, **evidence):
            return self.decide(name, evidence, provider="demo", used=0, limit=100, validate=lambda value: None)[0]

        missing = {"reason": "검증된 영상이 없습니다.", "missing_topics": ["SQL 영상"]}
        if state["action"] == "auto":
            intent = fixture("interpret_request", request=state["request"], clarification=state["clarification"],
                             selected_course_id=state["course_id"], courses=state["available_courses"])
            if intent["action"] == "revise" and not intent["course_id"]:
                if not any(entry["tool"] == "list_courses" for entry in state["tool_audit"]):
                    return "list_courses", {}
                if not state["clarification_count"]:
                    return "ask_user", {"question": "어떤 과정을 수정할까요? 기존 과정의 이름을 알려 주세요."}
            return "interpret_request", intent
        if state["action"] == "create":
            if (state["recommend_dates"] or state["publish_calendar"]) and (
                not state.get("start_date") or (state["publish_calendar"] and not state.get("start_time"))
            ):
                return "request_schedule", {}
            if not state["curriculum_approved"]:
                goal = fixture("define_learning_goal")
                return "propose_curriculum", {**fixture("draft_outline", study_minutes=state["study_minutes"]), "goal": goal}
        else:
            if not state.get("current_course"):
                return "retrieve_course", {}
            if not state.get("revision_plan"):
                course = state["current_course"]
                return "propose_revision", fixture(
                    "plan_revision", request=state["request"], lessons=course["lessons"],
                    completed=course["completed"], evidence=state["retrieved"],
                )
            if not state["revision_plan"]["requires_research"]:
                return "submit_revision", fixture("draft_revision", retrieved=state["retrieved"],
                                                  targets=state["revision_plan"]["lessons"])

        choice = fixture("research", previous_queries=state["searches"], allowed_actions=research_actions(state),
                         candidates=list(eligible_videos(state).values()), evidence=state["corpus"])
        tool = choice.pop("action")
        if tool != "finish_research":
            return tool, choice
        if state["action"] == "revise":
            if not state["index"]:
                return "retrieve_course", {}
            if not state["retrieved"]:
                return "report_missing", missing
            return "submit_revision", fixture("draft_revision", retrieved=state["retrieved"],
                                              targets=state["revision_plan"]["lessons"])
        assignments = fixture("attach_lesson_sources", outline=state["lessons"], segments=state["corpus"])["lessons"]
        if any(not row["segment_ids"] for row in assignments):
            return "report_missing", missing
        contents = fixture("write_lesson_content", lessons=state["lessons"])["lessons"]
        return "submit_course", {"lessons": [{**body, **source} for body, source in zip(contents, assignments, strict=True)]}

    def decide(self, name, evidence, *, provider, used, limit, validate):
        if used + 75 > limit:
            return None, used, [], "모델 토큰 예산을 소진했습니다."

        def content(lesson_id):
            return {
                "lesson_id": lesson_id, "notes": ["예제에서 열과 조건을 확인합니다."],
                "practice": "작은 테이블을 만들고 영상의 예제를 실행해 보세요.",
                "recap_question": "이 연산의 결과를 바꾸는 조건은 무엇일까요?",
                "reading_minutes": 2, "practice_minutes": 5,
                "next_step": "다음에 새 쿼리를 만들 때 같은 조건을 적용해 보세요.",
            }

        tool_name = name
        if name == "interpret_request":
            action = "revise" if any(word in evidence["request"] for word in ("수정", "바꿔", "대신", "변경")) else "create"
            text = (evidence["request"] + " " + evidence["clarification"]).casefold()
            target = evidence["selected_course_id"] or next((
                item["course_id"] for item in evidence["courses"]
                if item["title"].casefold() in text or item["course_id"].casefold() in text
            ), "")
            result = {"action": action, "course_id": target or None, "question": "", "study_minutes": None,
                      "recommend_dates": "수강일" in text, "publish_calendar": "캘린더 등록" in text,
                      "start_date": None, "start_time": None}
        elif name == "define_learning_goal":
            result = {"title": "SQL 입문", "level": "입문", "days": 2, "lesson_count": 2,
                      "topics": ["SELECT", "집계", "JOIN"], "search_query": "SQL SELECT 입문"}
        elif name == "draft_outline":
            result = {"lessons": [
                {"title": title, "objective": objective, "summary": objective,
                 "estimated_minutes": min(15, evidence["study_minutes"])}
                for title, objective in (("SELECT 입문", "필요한 열을 조회한다."),
                                         ("그룹별 집계", "그룹마다 행 개수를 센다."))
            ]}
        elif name == "research":
            queries = [query for query in ("SQL SELECT 입문", "SQL JOIN 기초") if query not in evidence["previous_queries"]]
            actions = evidence["allowed_actions"]
            if "analyze_video" in actions:
                result = {"action": "analyze_video", "video_id": evidence["candidates"][0]["video_id"]}
            elif queries and "search_videos" in actions:
                result = {"action": "search_videos", "query": queries[0]}
            elif "finish_research" in actions:
                result = {"action": "finish_research", "reason": "검색한 SQL 자료를 검토했습니다."}
            else:
                result = {"action": "report_missing", "missing_topics": ["SQL 영상"], "reason": "검증된 영상이 없습니다."}
            tool_name = result["action"]
        elif name == "attach_lesson_sources":
            ids = {row["id"] for row in evidence["segments"]}
            result = {"lessons": [
                {"lesson_id": row["lesson_id"], "segment_ids": [key] if key in ids else []}
                for row, key in zip(evidence["outline"], (SELECT, GROUP), strict=True)
            ]}
        elif name == "write_lesson_content":
            result = {"lessons": [content(item["lesson_id"]) for item in evidence["lessons"]]}
        elif name == "plan_revision":
            future = [item for item in evidence["lessons"] if item["lesson_id"] not in evidence["completed"]]
            target = {"lesson_id": future[-1]["lesson_id"], "title": "JOIN으로 표 연결", "objective": "공통 키로 두 표를 연결한다."}
            research = "추가 조사" in evidence["request"]
            result = {"reason": "다음 수업을 JOIN 예제로 변경합니다.", "requires_research": research,
                      "lessons": [target] if evidence["evidence"] or research else []}
        elif name == "draft_revision":
            replacements = []
            if evidence["retrieved"]:
                target = evidence["targets"][0]
                replacements.append({
                    **target, **content(target["lesson_id"]), "segment_ids": [evidence["retrieved"][0]["id"]],
                })
            result = {"reason": "다음 수업을 JOIN 예제로 변경합니다.", "replacements": replacements}
        else:
            raise ValueError(f"지원하지 않는 데모 단계입니다. {name}")

        validate(result)
        return result, used + 75, [{"tool": tool_name, "executed": True, "args": result}], ""


def demo_services(path):
    video = DemoVideo()
    return Services(SQLiteMCP(path / "courses.sqlite3"), DemoYouTube(), video, DemoEmbeddings(),
                    DemoCalendar(), DemoAgent(), DemoSafety(video))
