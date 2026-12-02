import json

from pium.integrations.providers import GeminiVideo, normalize_segments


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

    monkeypatch.setattr("pium.integrations.providers.request_json", reply)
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
