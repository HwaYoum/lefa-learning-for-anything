import json

import pytest
from langchain.messages import AIMessage

from src.integrations.providers import GeminiVideo, YouTube, normalize_segments


def test_video_uses_requested_clips_to_generate_source_times(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    requests = []

    def reply(service, method, url, **kwargs):
        requests.append(kwargs["json"])
        evidence = {
            "concept": "변수", "summary": "변수에 값을 대입하여 선언합니다.",
            "observed_evidence": "코드 편집기에 변수를 선언하는 코드가 보입니다.",
            "keywords": ["변수"], "evidence_type": "both", "confidence": "high",
        }
        analysis = {"reason": "변수 선언이 보입니다.", "matches": [
            {**evidence, "clip": 2}, {**evidence, "clip": 2}, {**evidence, "clip": 99},
        ]}
        return {
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(analysis)}]}}],
            "usageMetadata": {"totalTokenCount": 1500, "promptTokensDetails": [{"modality": "VIDEO", "tokenCount": 1300}]},
        }

    monkeypatch.setattr("src.integrations.providers.request_json", reply)
    video = {"video_id": "x7X9w_GIm1s", "duration": 143, "title": "Python in 100 Seconds", "channel": "Fireship"}
    analysis, tokens = GeminiVideo().analyze(video, {"title": "입문", "topics": ["변수"], "level": "입문"})
    parts = requests[0]["contents"][0]["parts"]
    offsets = [part["videoMetadata"] for part in parts if "videoMetadata" in part]
    assert offsets == [
        {"startOffset": "0s", "endOffset": "47s"},
        {"startOffset": "47s", "endOffset": "95s"},
        {"startOffset": "95s", "endOffset": "143s"},
    ]
    segments = normalize_segments(video, analysis)
    assert tokens == 1500 and len(segments) == 1
    assert segments[0]["start"] == 47 and segments[0]["end"] == 95
    assert segments[0]["url"].endswith("&t=47s")


def test_youtube_search_requires_strict_filter_and_skips_unembeddable_videos(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "fixture")
    ids = ["allowVideo1", "blockVideo2", "checkVideo3"]

    def reply(service, method, url, *, params):
        if url.endswith("/search"):
            assert params["safeSearch"] == "strict"
            assert params["videoEmbeddable"] == "true"
            return {"items": [{"id": {"videoId": identifier}, "snippet": {
                "title": identifier, "channelTitle": "교육", "liveBroadcastContent": "none",
            }} for identifier in ids]}
        assert "status/embeddable" in params["fields"]
        return {"items": [
            {"id": identifier, "contentDetails": {"duration": "PT1M"}, "status": status}
            for identifier, status in zip(ids, [
                {"privacyStatus": "public", "embeddable": True},
                {"privacyStatus": "public", "embeddable": False},
                {"privacyStatus": "public"},
            ])
        ]}

    monkeypatch.setattr("src.integrations.providers.request_json", reply)

    candidates = YouTube().search("파이썬")

    assert [candidate["video_id"] for candidate in candidates] == ["allowVideo1", "checkVideo3"]


class SafetyDecisionModel:
    def __init__(self, verdict):
        self.verdict = verdict
        self.evidence = []

    def bind_tools(self, tools):
        self.tool = tools[0].__name__
        return self

    def invoke(self, messages):
        self.evidence.append(json.loads(messages[-1].content))
        if self.verdict is None:
            return AIMessage(content="ALLOW", usage_metadata={
                "input_tokens": 30, "output_tokens": 10, "total_tokens": 40,
            })
        return AIMessage(
            content="", tool_calls=[{
                "name": self.tool, "args": {"verdict": self.verdict, "reason": "검토 결과"}, "id": "safety",
            }], usage_metadata={"input_tokens": 30, "output_tokens": 10, "total_tokens": 40},
        )


@pytest.mark.parametrize(("fault", "decision", "limit", "expected", "spent", "reviewed"), [
    (None, "ALLOW", 400, "ALLOW", 290, True),
    (None, "BLOCK", 400, "BLOCK", 290, True),
    (None, "UNCERTAIN", 400, "UNCERTAIN", 290, True),
    (None, "SAFE", 400, "UNCERTAIN", 290, True),
    (None, None, 400, "UNCERTAIN", 290, True),
    (None, "ALLOW", 280, "UNCERTAIN", 290, True),
    ("missing", "ALLOW", 400, "UNCERTAIN", 250, False),
    ("unconfirmed", "ALLOW", 400, "UNCERTAIN", 250, False),
    ("stopped", "ALLOW", 400, "UNCERTAIN", 250, False),
    ("second_batch_missing", "ALLOW", 600, "UNCERTAIN", 450, False),
])
def test_video_safety_requires_full_observation_and_independent_decision(
    monkeypatch, fault, decision, limit, expected, spent, reviewed,
):
    from src.learning.video_safety import VideoSafety

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    offsets = []

    def reply(service, method, url, **kwargs):
        parts = kwargs["json"]["contents"][0]["parts"]
        windows = [part["videoMetadata"] for part in parts if "videoMetadata" in part]
        offsets.append(windows)
        observations = [{
            "clip": clip, "audio": "안내", "visual": "광고 화면" if clip == 2 else "글자가 보임",
            "concept": "" if clip == 2 else "변수",
            "audio_confirmed": True, "visual_confirmed": fault != "unconfirmed" or clip != 2,
        } for clip in range(1, len(windows) + 1)]
        if fault == "missing" or (fault == "second_batch_missing" and len(offsets) == 2):
            observations.pop()
        return {
            "candidates": [{"finishReason": "MAX_TOKENS" if fault == "stopped" else "STOP",
                            "content": {"parts": [{"text": json.dumps({"observations": observations})}]}}],
            "usageMetadata": {"totalTokenCount": 200, "promptTokensDetails": [
                {"modality": "VIDEO", "tokenCount": 150}, {"modality": "AUDIO", "tokenCount": 20},
            ]},
        }

    monkeypatch.setattr("src.integrations.providers.request_json", reply)
    duration = 1000 if fault == "second_batch_missing" else 143
    video = {"video_id": "x7X9w_GIm1s", "duration": duration, "title": "Python", "channel": "교육"}
    model = SafetyDecisionModel(decision)

    verdict, tokens = VideoSafety(decision_provider="ollama", model=model).check(video, used=50, limit=limit)

    assert (verdict["verdict"], tokens) == (expected, spent)
    assert verdict["policy_version"] == "video-safety-v1"
    assert verdict["reason"].strip()
    if expected == "ALLOW":
        assert verdict["observations"] == model.evidence[0]["observations"]
    else:
        assert "observations" not in verdict
    if duration == 1000:
        assert [len(batch) for batch in offsets] == [8, 1]
        assert offsets[1] == [{"startOffset": "888s", "endOffset": "1000s"}]
    else:
        assert offsets == [[
            {"startOffset": "0s", "endOffset": "47s"},
            {"startOffset": "47s", "endOffset": "95s"},
            {"startOffset": "95s", "endOffset": "143s"},
        ]]
    assert bool(model.evidence) == reviewed
    if reviewed:
        assert [(row["start"], row["end"]) for row in model.evidence[0]["observations"]] == [
            (0, 47), (47, 95), (95, 143),
        ]
        assert model.evidence[0]["observations"][1]["visual"] == "광고 화면"


def test_cleared_observations_keep_media_evidence_and_canonical_timestamps():
    from src.learning.video_safety import observed_segments

    video = {"video_id": "x7X9w_GIm1s", "duration": 143, "title": "Python", "channel": "교육"}
    observations = [
        {"start": 0, "end": 47, "concept": "", "audio": "후원 안내", "visual": "광고 화면"},
        {"start": 47, "end": 95, "concept": "변수", "audio": "값을 할당한다고 설명함", "visual": "x = 2 코드"},
        {"start": 95, "end": 150, "concept": "다른 주제", "audio": "설명 일부", "visual": "설명 자료"},
    ]

    segment, = observed_segments(video, observations)

    assert segment["id"] == "x7X9w_GIm1s:47-95"
    assert (segment["start"], segment["end"]) == (47, 95)
    assert segment["url"] == "https://www.youtube.com/watch?v=x7X9w_GIm1s&t=47s"
    assert segment["concept"] == "변수"
    assert segment["keywords"] == ["변수"]
    assert segment["evidence_type"] == "both"
    assert "값을 할당" in segment["observed_evidence"] and "x = 2" in segment["observed_evidence"]
