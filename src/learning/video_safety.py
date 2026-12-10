import json
from typing import Literal

from langchain.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..config import PROMPTS
from ..integrations.providers import GeminiVideo, ProviderError, normalize_segments, secret
from .agent import GUARD, get_model
from .models import RawSegment

VIDEO_SAFETY_POLICY_VERSION = "video-safety-v1"


class VideoSafetyDecision(BaseModel):
    """Record the safety verdict for the entire video."""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)

    verdict: Literal["ALLOW", "BLOCK", "UNCERTAIN"]
    reason: str = Field(min_length=1, max_length=500)


def _result(verdict, reason, used):
    return {"verdict": verdict, "reason": reason, "policy_version": VIDEO_SAFETY_POLICY_VERSION}, used


def observed_segments(video, observations):
    """Build lesson evidence from observations cleared by the video safety decision."""
    segments = []
    for observation in observations:
        if not isinstance(observation, dict):
            continue
        audio, visual = observation.get("audio"), observation.get("visual")
        if not isinstance(audio, str) or not isinstance(visual, str) or not audio.strip() or not visual.strip():
            continue
        audio, visual = audio.strip(), visual.strip()
        concept = observation.get("concept", audio)
        if not isinstance(concept, str) or not concept.strip():
            continue
        concept = concept.strip()[:140]
        try:
            segment = RawSegment.model_validate({
                "start": observation.get("start"), "end": observation.get("end"), "concept": concept,
                "summary": f"{audio[:449]}\n{visual[:449]}",
                "observed_evidence": f"음성 · {audio[:240]}\n화면 · {visual[:240]}",
                "keywords": [concept], "evidence_type": "both", "confidence": "medium",
            }, strict=True)
        except ValidationError:
            continue
        segments.append(segment.model_dump())
    return normalize_segments(video, {"suitable": bool(segments), "segments": segments})


class VideoSafety:
    def __init__(self, observer=None, *, decision_provider=None, model=None):
        self.observer = GeminiVideo() if observer is None else observer
        self.decision_provider = decision_provider
        self.model = model

    def check(self, video, *, used, limit):
        if used >= limit:
            return _result("UNCERTAIN", "모델 토큰 예산을 소진했습니다.", used)
        try:
            observations, used = self.observer.observe(video, used=used, limit=limit)
        except ProviderError as error:
            spent = error.spent_tokens if error.spent_tokens is not None else used
            return _result("UNCERTAIN", "영상 전체의 안전 관찰을 확인할 수 없습니다.", spent)
        if not observations or used >= limit:
            return _result("UNCERTAIN", "영상 안전 결정을 실행할 근거 또는 예산이 부족합니다.", used)

        provider = self.decision_provider or secret("LEFA_VIDEO_SAFETY_PROVIDER")
        if not provider:
            provider = "hai" if secret("HAI_GPT_API_KEY") else "ollama"
        if provider not in {"hai", "ollama"}:
            return _result("UNCERTAIN", "별도 영상 안전 결정 모델을 사용할 수 없습니다.", used)

        try:
            system = "\n".join(PROMPTS["video_safety"]["system"])
            evidence = json.dumps({"observations": observations}, ensure_ascii=False)
            model = get_model(provider) if self.model is None else self.model
            response = model.bind_tools([VideoSafetyDecision]).invoke([
                SystemMessage(system), HumanMessage(evidence),
            ])
            usage = (response.usage_metadata or {}).get("total_tokens")
            if type(usage) is not int or usage <= 0:
                usage = len(system) + len(evidence) + len(str(response.content)) + len(str(response.tool_calls))
            used += usage
            if used > limit:
                return _result("UNCERTAIN", "영상 안전 결정이 모델 토큰 예산을 초과했습니다.", used)
            metadata = response.response_metadata
            if (response.invalid_tool_calls or metadata.get("finish_reason") not in {None, "stop", "tool_calls"}
                    or metadata.get("done_reason") not in {None, "stop"}):
                raise ValueError("Incomplete decision response")
            call, = response.tool_calls
            if call["name"] != VideoSafetyDecision.__name__ or GUARD.search(str(response.content)):
                raise ValueError("Invalid decision response")
            decision = VideoSafetyDecision.model_validate(call["args"])
            if GUARD.search(decision.reason):
                raise ValueError("Invalid decision reason")
        except Exception:
            # Model clients use different exception types. A failed decision cannot approve evidence.
            return _result("UNCERTAIN", "영상 안전 결정을 확인할 수 없습니다.", used)
        outcome, used = _result(decision.verdict, decision.reason, used)
        if decision.verdict == "ALLOW":
            outcome["observations"] = observations
        return outcome, used
