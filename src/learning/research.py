"""Validate research choices before any provider call."""

from .video_safety import VIDEO_SAFETY_POLICY_VERSION, observed_segments

MAX_SEARCHES = 5
MAX_ANALYSES = 12


def eligible_videos(state):
    remaining = state["video_budget_seconds"] - state["video_seconds"]
    analyzed = {entry["video_id"] for entry in state["analysis_log"]}
    if len(analyzed) >= MAX_ANALYSES:
        return {}
    return {
        key: video for key, video in state["candidates"].items()
        if key not in analyzed and 0 < video["duration"] <= remaining
    }


def research_actions(state):
    if not state["curriculum_approved"] or state["model_tokens"] >= state["token_budget"]:
        return set()
    actions = {"report_missing"}
    if state["corpus"]:
        actions.add("finish_research")
    if (len(state["searches"]) < MAX_SEARCHES and len(state["analysis_log"]) < MAX_ANALYSES
            and state["video_seconds"] < state["video_budget_seconds"]):
        actions.add("search_videos")
    if eligible_videos(state):
        actions.add("analyze_video")
    return actions


def validate_research(state, choice):
    action = choice["action"]
    if action not in research_actions(state):
        raise ValueError("현재 승인 또는 예산 상태에서 실행할 수 없는 조사 도구입니다.")
    if action == "search_videos":
        query = choice["query"].strip()
        if not query or query.casefold() in {value.casefold() for value in state["searches"]}:
            raise ValueError("새 검색어가 필요합니다.")
    if action == "analyze_video" and choice["video_id"] not in eligible_videos(state):
        raise ValueError("분석 가능한 검색 결과의 영상 ID를 사용하세요.")


def reviewed_segment(segment):
    safety = segment.get("safety", {})
    return safety.get("verdict") == "ALLOW" and safety.get("policy_version") == VIDEO_SAFETY_POLICY_VERSION


def review_candidate(safety, video, *, used, limit):
    decision, spent = safety.check(video, used=used, limit=limit)
    metadata = {key: decision[key] for key in ("verdict", "policy_version")}
    segments = []
    if reviewed_segment({"safety": metadata}) and spent <= limit:
        segments = [{**segment, "safety": metadata} for segment in observed_segments(video, decision.get("observations", []))]
    entry = {
        "video_id": video["video_id"], "outcome": metadata["verdict"], "policy_version": metadata["policy_version"],
        "segments": len(segments), "tokens": spent - used,
    }
    return segments, entry, spent
