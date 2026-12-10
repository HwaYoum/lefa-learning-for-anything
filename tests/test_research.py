import pytest

from src.learning.research import research_actions, validate_research


def test_research_tools_require_approval_budget_and_a_real_candidate():
    state = {
        "curriculum_approved": False, "model_tokens": 0, "token_budget": 10,
        "analysis_log": [], "searches": [], "candidates": {}, "corpus": [],
        "video_seconds": 0, "video_budget_seconds": 500,
    }
    assert research_actions(state) == set()
    state["curriculum_approved"] = True
    assert research_actions(state) == {"search_videos", "report_missing"}
    state["candidates"]["sample"] = {"duration": 100}
    assert "analyze_video" in research_actions(state)
    with pytest.raises(ValueError, match="영상 ID"):
        validate_research(state, {"action": "analyze_video", "video_id": "outside"})
    validate_research(state, {"action": "analyze_video", "video_id": "sample"})
    state["token_budget"] = 0
    assert research_actions(state) == set()
