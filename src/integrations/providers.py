"""YouTube Data API v3 and Gemini video extraction. Both are paid, so extractions are cached on disk."""
import json
import re
import time
from html import unescape

import httpx
from pydantic import BaseModel, Field

from ..config import data_dir, env

GOOGLE_API = "https://generativelanguage.googleapis.com/v1beta"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
MAX_EXTRACT_SECONDS = 300  # ponytail: only the first 5 minutes (~27k Gemini tokens) are analysed to cap cost


class ProviderError(RuntimeError):
    def __init__(self, service, message):
        super().__init__(f"{service} · {message}")


RETRYABLE = {429, 500, 502, 503, 504}


def request_json(service, method, url, **kwargs):
    timeout = kwargs.pop("timeout", 60)
    for attempt in range(3):  # a 503/429 is a momentary overload on the provider side, so wait and retry
        try:
            response = httpx.request(method, url, timeout=timeout, **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as error:  # the URL may contain an API key, so never echo it
            if error.response.status_code in RETRYABLE and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise ProviderError(service, f"HTTP {error.response.status_code}") from None
        except (httpx.RequestError, ValueError) as error:
            raise ProviderError(service, type(error).__name__) from None


def parse_duration(value):
    match = re.fullmatch(r"P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value)
    if not match:
        return 0
    days, hours, minutes, seconds = [int(part or 0) for part in match.groups()]
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def search_youtube(query):
    key = env("YOUTUBE_API_KEY")
    if not key:
        raise ProviderError("YouTube", ".env에 YOUTUBE_API_KEY를 입력하세요.")
    base = "https://www.googleapis.com/youtube/v3"
    found = request_json("YouTube search.list", "GET", f"{base}/search", params={
        "key": key, "q": query, "part": "snippet", "type": "video", "maxResults": 5,
        "fields": "items(id/videoId,snippet/title,snippet/channelTitle)",
        "safeSearch": "strict", "videoEmbeddable": "true",
    })
    items = {i["id"]["videoId"]: i["snippet"] for i in found.get("items", [])
             if VIDEO_ID.fullmatch(i.get("id", {}).get("videoId", ""))}
    if not items:
        return []
    details = request_json("YouTube videos.list", "GET", f"{base}/videos", params={
        "key": key, "id": ",".join(items), "part": "contentDetails",
        "fields": "items(id,contentDetails/duration)",
    })
    durations = {d["id"]: parse_duration(d["contentDetails"]["duration"]) for d in details.get("items", [])}
    return [{"video_id": vid, "title": unescape(s["title"]), "channel": unescape(s.get("channelTitle", "")),
             "duration": durations.get(vid, 0)} for vid, s in items.items() if durations.get(vid)]


class KeyPoint(BaseModel):
    seconds: int = Field(ge=0, description="핵심 내용이 나오는 시각(초)")
    point: str = Field(description="그 시각에 설명되는 핵심 내용 한두 문장")


class VideoNotes(BaseModel):
    summary: str = Field(description="영상 전체 요약 3문장 이내")
    level: str = Field(description="난이도: 입문/초급/중급/고급")
    key_points: list[KeyPoint] = Field(max_length=12)


def extract_video(video_id, duration, focus, title=""):
    """Gemini watches the video and returns notes. Cached under <data>/sources so a rerun costs nothing."""
    cache = data_dir() / "sources" / f"{video_id}.json"
    if cache.is_file():
        return {**json.loads(cache.read_text(encoding="utf-8")), "cached": True}
    key = env("GEMINI_API_KEY")
    if not key:
        raise ProviderError("Gemini 영상", ".env에 GEMINI_API_KEY를 입력하세요.")
    model = env("GEMINI_VIDEO_MODEL") or env("GEMINI_MODEL", "gemini-3.5-flash-lite")
    schema = VideoNotes.model_json_schema()
    schema = {k: v for k, v in schema.items() if k != "title"}
    response = request_json("Gemini 영상", "POST", f"{GOOGLE_API}/models/{model}:generateContent",
        headers={"x-goog-api-key": key}, timeout=240, json={
            "contents": [{"role": "user", "parts": [
                {"text": f"학습 주제 '{focus}'에 필요한 내용 중심으로 한국어로 정리하세요. 영상에서 실제로 들리거나 보이는 내용만 쓰세요."},
                {"fileData": {"fileUri": f"https://www.youtube.com/watch?v={video_id}", "mimeType": "video/mp4"},
                 "videoMetadata": {"startOffset": "0s", "endOffset": f"{min(duration, MAX_EXTRACT_SECONDS)}s"}},
            ]}],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema,
                                 "maxOutputTokens": 4096},
        })
    try:
        parts = response["candidates"][0]["content"]["parts"]
        notes = VideoNotes.model_validate_json("".join(p.get("text", "") for p in parts if not p.get("thought")))
    except (KeyError, IndexError, ValueError):
        raise ProviderError("Gemini 영상", "구조화된 분석 응답을 받지 못했습니다.") from None
    result = {"video_id": video_id, "title": title, **notes.model_dump(),
              "tokens": int(response.get("usageMetadata", {}).get("totalTokenCount", 0))}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return {**result, "cached": False}
