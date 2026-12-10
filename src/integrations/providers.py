import math
import re
from html import unescape

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ..config import PROMPTS, env_value
from ..learning.models import ClipAnalysis

GOOGLE_API = "https://generativelanguage.googleapis.com/v1beta"
HAI_API = "https://factchat-cloud.mindlogic.ai/v1/gateway"
EMBEDDING_MODEL = "gemini-embedding-2"
EMBEDDING_DIMENSIONS = 768
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


class ProviderError(RuntimeError):
    def __init__(self, service, message, status=None, reason=None, *, spent_tokens=None):
        self.status = status
        self.reason = reason
        self.spent_tokens = spent_tokens
        super().__init__(f"{service} · {message}")


def google_error_reason(payload):
    if not isinstance(payload, dict):
        return None
    error = payload.get("error", {})
    if not isinstance(error, dict):
        return None
    for item in error.get("details", []):
        if isinstance(item, dict) and item.get("reason") in {"API_KEY_INVALID", "API_KEY_EXPIRED", "SERVICE_DISABLED"}:
            return item["reason"]
    return None


def secret(name):
    return (env_value(name) or "").strip()


def request_json(service, method, url, **kwargs):
    try:
        response = httpx.request(method, url, timeout=kwargs.pop("timeout", 60), **kwargs)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as error:
        # HTTP error URLs and response bodies may contain API keys or source text.
        reason = google_error_reason(error.response.json()) if "application/json" in error.response.headers.get("Content-Type", "") else None
        raise ProviderError(service, f"HTTP {error.response.status_code}" + (f" · {reason}" if reason else ""),
                            error.response.status_code, reason) from None
    except (httpx.RequestError, ValueError) as error:
        raise ProviderError(service, type(error).__name__) from None


def watch_url(video_id, start=None):
    if not VIDEO_ID.fullmatch(video_id):
        raise ValueError("유효하지 않은 YouTube 영상 ID입니다.")
    link = f"https://www.youtube.com/watch?v={video_id}"
    return f"{link}&t={start}s" if start is not None else link


def parse_duration(value):
    match = re.fullmatch(r"P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value)
    if not match:
        return 0
    days, hours, minutes, seconds = [int(part or 0) for part in match.groups()]
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


class YouTube:
    def search(self, query):
        key = secret("YOUTUBE_API_KEY")
        if not key:
            raise ProviderError("YouTube", ".env에 YOUTUBE_API_KEY를 입력하세요.")
        base = "https://www.googleapis.com/youtube/v3"
        results = request_json("YouTube search.list", "GET", f"{base}/search", params={
            "key": key, "q": query, "part": "snippet", "type": "video",
            "fields": "items(id/videoId,snippet/title,snippet/channelTitle,snippet/liveBroadcastContent)",
            "maxResults": 10, "safeSearch": "strict", "videoEmbeddable": "true",
        })
        titles = {
            item["id"]["videoId"]: item["snippet"]
            for item in results.get("items", [])
            if VIDEO_ID.fullmatch(item.get("id", {}).get("videoId", ""))
            and item.get("snippet", {}).get("liveBroadcastContent") == "none"
        }
        if not titles:
            return []
        details = request_json("YouTube videos.list", "GET", f"{base}/videos", params={
            "key": key, "id": ",".join(titles), "part": "contentDetails,status",
            "fields": "items(id,contentDetails/duration,status/privacyStatus,status/embeddable)",
        })
        durations = {
            item["id"]: parse_duration(item.get("contentDetails", {}).get("duration", ""))
            for item in details.get("items", [])
            if item.get("status", {}).get("privacyStatus") == "public"
            and item["status"].get("embeddable", True) is True
        }
        return [
            {"video_id": identifier, "title": unescape(info["title"]),
             "channel": unescape(info.get("channelTitle", "")), "duration": durations[identifier]}
            for identifier, info in titles.items() if durations.get(identifier, 0) > 0
        ]


VIDEO_PROMPTS = PROMPTS["gemini_video"]
ANALYSIS_PROMPT = "\n" + "\n".join(VIDEO_PROMPTS["instructions"]) + "\n"


class ClipObservation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)

    clip: int = Field(ge=1)
    audio: str = Field(min_length=1, max_length=700)
    visual: str = Field(min_length=1, max_length=700)
    concept: str = Field(max_length=140)
    audio_confirmed: bool
    visual_confirmed: bool


class SafetyObservations(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observations: list[ClipObservation] = Field(min_length=1, max_length=8)


def video_windows(duration):
    clip_limit = 60 if duration <= 300 else 120
    count = math.ceil(duration / clip_limit)
    return [(i * duration // count, (i + 1) * duration // count) for i in range(count)]


def video_response_schema(value):
    # Gemini's constrained decoder can reject nested length limits. Pydantic checks those locally.
    omitted = {"title", "minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength"}
    if isinstance(value, dict):
        return {key: video_response_schema(item) for key, item in value.items() if key not in omitted}
    if isinstance(value, list):
        return [video_response_schema(item) for item in value]
    return value


class GeminiVideo:
    def analyze(self, video, goal):
        key = secret("GEMINI_API_KEY")
        if not key:
            raise ProviderError("Gemini 영상", ".env에 GEMINI_API_KEY를 입력하세요.")
        model = secret("GEMINI_VIDEO_MODEL") or secret("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        duration = video["duration"]
        if duration < 15:
            return {"suitable": False, "reason": "학습 구간의 최소 길이보다 짧습니다.", "segments": []}, 0
        windows = video_windows(duration)
        count = len(windows)
        segments, reasons, total_tokens = [], [], 0
        for first in range(0, count, 8):
            analysis, tokens = self._analyze_clips(video, goal, key, model, windows[first:first + 8])
            total_tokens += tokens
            reasons.append(analysis.reason)
            used = set()
            for match in analysis.matches:
                if match.clip in used or not 1 <= match.clip <= min(8, count - first):
                    continue
                used.add(match.clip)
                start, end = windows[first + match.clip - 1]
                segments.append({**match.model_dump(exclude={"clip"}), "start": start, "end": end})
        return {"suitable": bool(segments), "reason": " / ".join(reasons)[:500], "segments": segments}, total_tokens

    def _analyze_clips(self, video, goal, key, model, windows):
        context = VIDEO_PROMPTS["context"].format(
            title=goal["title"], level=goal["level"], topics=", ".join(goal["topics"]), video_title=video["title"],
        )
        response = self._generate_clips(video, key, model, windows, ClipAnalysis, text=f"{ANALYSIS_PROMPT}\n{context}")
        return self._parse_clips(response, ClipAnalysis), int(response.get("usageMetadata", {}).get("totalTokenCount", 0))

    def observe(self, video, *, used, limit):
        service = "Gemini 영상 안전 관찰"
        key = secret("GEMINI_API_KEY")
        if not key:
            raise ProviderError(service, ".env에 GEMINI_API_KEY를 입력하세요.", spent_tokens=used)
        model = secret("GEMINI_VIDEO_MODEL") or secret("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        duration = video.get("duration")
        if type(duration) is not int or duration <= 0:
            raise ProviderError(service, "영상 길이를 확인할 수 없습니다.", spent_tokens=used)
        windows = video_windows(duration)
        instruction = "\n".join(VIDEO_PROMPTS["safety_instructions"])
        observations = []
        for first in range(0, len(windows), 8):
            if used >= limit:
                raise ProviderError(service, "모델 토큰 예산을 소진했습니다.", spent_tokens=used)
            batch = windows[first:first + 8]
            try:
                response = self._generate_clips(video, key, model, batch, SafetyObservations, system=instruction)
                usage = response.get("usageMetadata", {}).get("totalTokenCount")
                if type(usage) is not int or usage <= 0:
                    raise ProviderError(service, "영상 관찰 토큰을 확인할 수 없습니다.")
                used += usage
                if used > limit:
                    raise ProviderError(service, "영상 관찰이 모델 토큰 예산을 초과했습니다.")
                rows = sorted(self._parse_clips(response, SafetyObservations, require_video=True).observations,
                              key=lambda row: row.clip)
                if [row.clip for row in rows] != list(range(1, len(batch) + 1)):
                    raise ProviderError(service, "영상 전체 구간의 관찰 결과를 확인할 수 없습니다.")
                if any(not row.audio_confirmed or not row.visual_confirmed for row in rows):
                    raise ProviderError(service, "일부 구간의 음성 또는 화면을 확인할 수 없습니다.")
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise ProviderError(service, "영상 관찰 응답을 확인할 수 없습니다.", spent_tokens=used) from error
            except ProviderError as error:
                error.spent_tokens = used
                raise
            observations.extend(
                {"start": start, "end": end, "audio": row.audio, "visual": row.visual, "concept": row.concept}
                for row, (start, end) in zip(rows, batch)
            )
        return observations, used

    def _generate_clips(self, video, key, model, windows, schema, *, text=None, system=None):
        url = watch_url(video["video_id"])
        parts = [{"text": text}] if text else []
        for index, (start, end) in enumerate(windows, 1):
            parts.append({"text": VIDEO_PROMPTS["clip_label"].format(index=index, start=start, end=end)})
            parts.append({"fileData": {"fileUri": url, "mimeType": "video/mp4"},
                          "videoMetadata": {"startOffset": f"{start}s", "endOffset": f"{end}s"}})
        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json",
                                 "responseJsonSchema": video_response_schema(schema.model_json_schema()),
                                 "maxOutputTokens": 8192},
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        return request_json("Gemini 영상", "POST", f"{GOOGLE_API}/models/{model}:generateContent",
                            headers={"x-goog-api-key": key}, timeout=240, json=payload)

    @staticmethod
    def _parse_clips(response, schema, *, require_video=False):
        try:
            candidate = response["candidates"][0]
            if candidate.get("finishReason") != "STOP":
                raise ProviderError("Gemini 영상", "분석이 정상 종료되지 않았습니다.")
            text = "".join(p.get("text", "") for p in candidate["content"]["parts"] if not p.get("thought"))
            analysis = schema.model_validate_json(text)
            details = response.get("usageMetadata", {}).get("promptTokensDetails", [])
            if (require_video or details) and not any(
                item.get("modality") == "VIDEO" and item.get("tokenCount", 0) > 0 for item in details
            ):
                raise ProviderError("Gemini 영상", "영상 입력 토큰이 확인되지 않았습니다.")
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise ProviderError("Gemini 영상", "구조화된 영상 분석 응답이 비어 있거나 잘못됐습니다.") from None
        return analysis


def normalize_segments(video, analysis):
    segments = []
    if not analysis["suitable"]:
        return segments
    end_of_previous = 0
    for segment in sorted(analysis["segments"], key=lambda item: (item["start"], item["end"])):
        start, end = segment["start"], segment["end"]
        if (segment["confidence"] == "low" or not 15 <= end - start <= 480
                or start < end_of_previous or end > video["duration"]):
            continue
        end_of_previous = end
        identifier = f"{video['video_id']}:{start}-{end}"
        segments.append({
            **segment, "id": identifier, "video_id": video["video_id"], "title": video["title"],
            "channel": video["channel"], "url": watch_url(video["video_id"], start),
        })
    return segments


def embedding_document(segment):
    return (
        f"title: {segment['title']} | text: {segment['concept']}\n"
        f"{segment['summary']}\n{segment['observed_evidence']}\n{', '.join(segment['keywords'])}"
    )


def unit_vector(values):
    if len(values) != EMBEDDING_DIMENSIONS or any(not math.isfinite(value) for value in values):
        raise ProviderError("임베딩", "벡터 차원 또는 값이 잘못됐습니다.")
    length = math.sqrt(sum(value * value for value in values))
    if not length:
        raise ProviderError("임베딩", "빈 벡터를 받았습니다.")
    return [value / length for value in values]


class Embeddings:
    def available(self):
        mode = secret("LEFA_EMBEDDINGS") or "auto"
        if mode not in {"auto", "gemini", "hai"}:
            raise ValueError("LEFA_EMBEDDINGS는 auto, gemini, hai 중 하나여야 합니다.")
        providers = [("gemini", secret("GEMINI_API_KEY")), ("hai", secret("HAI_GPT_API_KEY"))]
        return [provider for provider, key in providers if key and mode in {"auto", provider}]

    @staticmethod
    def space(provider):
        return f"{provider}:{EMBEDDING_MODEL}:{EMBEDDING_DIMENSIONS}:v1"

    def embed(self, provider, inputs):
        if not inputs:
            return []
        vectors = []
        for offset in range(0, len(inputs), 20):
            batch = inputs[offset:offset + 20]
            if provider == "gemini":
                model = f"models/{EMBEDDING_MODEL}"
                response = request_json("Gemini 임베딩", "POST", f"{GOOGLE_API}/{model}:batchEmbedContents",
                    headers={"x-goog-api-key": secret("GEMINI_API_KEY")}, json={
                        "requests": [{"model": model, "content": {"parts": [{"text": item}]},
                                      "outputDimensionality": EMBEDDING_DIMENSIONS} for item in batch]
                    })
                rows = [row["values"] for row in response.get("embeddings", [])]
            else:
                response = request_json("HAI 임베딩", "POST", f"{HAI_API}/embeddings/",
                    headers={"Authorization": f"Bearer {secret('HAI_GPT_API_KEY')}"}, json={
                        "model": EMBEDDING_MODEL, "input": batch, "dimensions": EMBEDDING_DIMENSIONS,
                    })
                ordered = sorted(response.get("data", []), key=lambda item: item["index"])
                if [item["index"] for item in ordered] != list(range(len(batch))):
                    raise ProviderError("HAI 임베딩", "벡터 번호가 입력과 일치하지 않습니다.")
                rows = [row["embedding"] for row in ordered]
            if len(rows) != len(batch):
                raise ProviderError("임베딩", "응답 개수가 입력과 일치하지 않습니다.")
            vectors.extend(unit_vector(row) for row in rows)
        return vectors
