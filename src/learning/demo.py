"""Deterministic SQL fixtures for exercising the graph without external accounts."""
from ..integrations.connections import SQLiteMCP
from .models import VideoAnalysis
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


class DemoAgent:
    def decide(self, name, evidence, *, provider, used, limit, validate):
        if used + 75 > limit:
            return None, used, [], "모델 토큰 예산을 소진했습니다."

        def planned(title, identifier, objective):
            return {"title": title, "segment_ids": [identifier], "objective": objective}

        def content(lesson_id):
            return {
                "lesson_id": lesson_id, "notes": ["예제에서 열과 조건을 확인합니다."],
                "practice": "작은 테이블을 만들고 영상의 예제를 실행해 보세요.",
                "recap_question": "이 연산의 결과를 바꾸는 조건은 무엇일까요?",
            }

        if name == "define_learning_goal":
            result = {"title": "SQL 입문", "level": "입문", "days": 2,
                      "topics": ["SELECT", "집계", "JOIN"], "search_query": "SQL SELECT 입문"}
        elif name == "draft_outline":
            result = {"lessons": [
                {"title": title, "objective": objective, "summary": objective,
                 "estimated_minutes": min(15, evidence["study_minutes"])}
                for title, objective in (("SELECT 입문", "필요한 열을 조회한다."),
                                         ("그룹별 집계", "그룹마다 행 개수를 센다."))
            ]}
        elif name == "filter_video_titles":
            result = {"video_ids": [item["video_id"] for item in evidence["candidates"]]}
        elif name == "assess_coverage":
            known = {item["concept"] for item in evidence["evidence"]}
            missing = [
                topic for topic, term in (("SELECT", "SELECT"), ("집계", "GROUP BY"), ("JOIN", "JOIN")) if term not in known
            ]
            result = {"missing_topics": missing, "next_query": ("SQL JOIN 기초" if "JOIN" in missing else ""),
                      "reason": "수집한 영상의 설명과 목표를 비교했습니다."}
        elif name == "draft_curriculum":
            result = {"lessons": [planned("SELECT 입문", SELECT, "필요한 열을 조회한다."),
                                  planned("그룹별 집계", GROUP, "그룹마다 행 개수를 센다.")]}
        elif name == "write_lesson_content":
            result = {"lessons": [content(item["lesson_id"]) for item in evidence["lessons"]]}
        else:
            identifier = evidence["retrieved"][0]["id"]
            future = [item for item in evidence["existing_lessons"] if item["lesson_id"] not in evidence["completed"]]
            result = {"reason": "다음 수업을 JOIN 예제로 변경합니다.", "replacements": [
                {**planned("JOIN으로 표 연결", identifier, "공통 키로 두 표를 연결한다."),
                 **content(future[-1]["lesson_id"])}
            ]}

        validate(result)
        return result, used + 75, [{"tool": name, "executed": True, "args": result}], ""


def demo_services(path):
    video = DemoVideo()
    return Services(SQLiteMCP(path / "courses.sqlite3"), DemoYouTube(), video, DemoEmbeddings(),
                    DemoCalendar(), DemoAgent(), DemoSafety(video))
