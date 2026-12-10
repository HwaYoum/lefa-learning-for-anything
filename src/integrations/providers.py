"""YouTube Data API v3 and Gemini video extraction. Both are paid, so extractions are cached on disk."""
import json
import math
import re
import time
from html import unescape

import httpx
from pydantic import BaseModel, Field

from ..config import data_dir, env

GOOGLE_API = "https://generativelanguage.googleapis.com/v1beta"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
WINDOW_SECONDS = 600  # one analysed window is at most 10 minutes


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


CHAPTER_LINE = re.compile(r"^\W*((?:\d{1,2}:)?\d{1,2}:\d{2})\s*[-–—:)\]]*\s*(.+?)\s*$", re.M)


def parse_chapters(description, duration):
    """YouTube chapters live in the description as `0:00 title` lines (the first must be 0:00, at least three)."""
    found = []
    for stamp, title in CHAPTER_LINE.findall(description or ""):
        parts = [int(x) for x in stamp.split(":")]
        found.append((parts[-1] + 60 * parts[-2] + (3600 * parts[0] if len(parts) == 3 else 0), title.lstrip("|-–—:·• ")[:80]))
    if len(found) < 3 or found[0][0] != 0 or found[-1][0] >= duration or any(b[0] <= a[0] for a, b in zip(found, found[1:])):
        return []
    ends = [start for start, _ in found[1:]] + [duration]
    return [{"index": n, "start": start, "end": end, "title": title} for n, ((start, title), end) in enumerate(zip(found, ends))]


def search_youtube(query):
    key = env("YOUTUBE_API_KEY")
    if not key:
        raise ProviderError("YouTube", ".env에 YOUTUBE_API_KEY를 입력하세요.")
    base = "https://www.googleapis.com/youtube/v3"
    found = request_json("YouTube search.list", "GET", f"{base}/search", params={
        "key": key, "q": query, "part": "snippet", "type": "video", "maxResults": 8,
        "fields": "items(id/videoId,snippet/title,snippet/channelTitle)",
        "safeSearch": "strict", "videoEmbeddable": "true",
    })
    items = {i["id"]["videoId"]: i["snippet"] for i in found.get("items", [])
             if VIDEO_ID.fullmatch(i.get("id", {}).get("videoId", ""))}
    if not items:
        return []
    details = request_json("YouTube videos.list", "GET", f"{base}/videos", params={  # the description holds the chapters
        "key": key, "id": ",".join(items), "part": "contentDetails,snippet",
        "fields": "items(id,contentDetails/duration,snippet/description)",
    })
    videos = []
    for d in details.get("items", []):
        duration = parse_duration(d["contentDetails"]["duration"])
        if duration and d["id"] in items:
            videos.append({"video_id": d["id"], "title": unescape(items[d["id"]]["title"]),
                           "channel": unescape(items[d["id"]].get("channelTitle", "")), "duration": duration,
                           "chapters": parse_chapters(d.get("snippet", {}).get("description", ""), duration)})
    return sorted(videos, key=lambda v: not v["chapters"])  # videos with chapters first


class KeyPoint(BaseModel):
    offset: int = Field(ge=0, description="이 구간이 시작한 지점부터 센 초")
    point: str = Field(description="그 시점에 설명되는 내용 한 문장(60자 안팎)")


class WindowNotes(BaseModel):
    index: int = Field(ge=1, description="구간 번호")
    summary: str = Field(description="이 구간의 요약 2문장 이내")
    key_points: list[KeyPoint]


class VideoNotes(BaseModel):
    windows: list[WindowNotes]


def cache_file(video_id):
    return data_dir() / "sources" / f"{video_id}.json"


def load_cache(video_id):
    file = cache_file(video_id)
    cache = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}
    return {"video_id": video_id, "title": "", "chapters": [], **cache, "windows": cache.get("windows", {})}


def chapter_at(chapters, seconds):
    return next((c["title"] for c in reversed(chapters) if c["start"] <= seconds), "")


def extract_windows(video_id, title, chapters, windows, focus):
    """Gemini watches the given (start, end) windows in ONE request. Windows seen before come from the disk cache."""
    cache = load_cache(video_id)
    cache.update(title=title, chapters=chapters)
    missing = [w for w in windows if f"{w[0]}-{w[1]}" not in cache["windows"]]
    tokens = 0
    if missing:
        key = env("GEMINI_API_KEY")
        if not key:
            raise ProviderError("Gemini 영상", ".env에 GEMINI_API_KEY를 입력하세요.")
        model = env("GEMINI_VIDEO_MODEL") or env("GEMINI_MODEL", "gemini-3.5-flash-lite")
        parts = [{"text": f"학습 주제 '{focus}'에 필요한 내용 중심으로 한국어로 정리하세요. 아래 각 구간마다 summary와 key_points를 만들고, "
                          "key_points는 시간 순서대로 아주 세세하게 쓰세요: 설명하는 대상, 화제, 동작, 예시가 하나라도 바뀌면 곧바로 새 항목으로 나눕니다. "
                          "개수 제한은 없습니다. 한 항목에는 한 가지 내용만 담습니다. 영상에서 실제로 들리거나 보이는 내용만 쓰고, 한 항목은 한 문장으로 짧게 씁니다. "
                          "offset은 해당 구간이 시작한 지점부터 센 초입니다."}]
        for n, (start, end) in enumerate(missing, 1):
            label = chapter_at(chapters, start)
            need = max(3, math.ceil((end - start) / 15))  # an explicit floor works far better than a vague "be detailed"
            parts.append({"text": f"[구간 {n}] 영상의 {start}초~{end}초" + (f" (챕터: {label})" if label else "")
                                  + f" — key_points는 최소 {need}개, 내용이 바뀔 때마다 더"})
            parts.append({"fileData": {"fileUri": f"https://www.youtube.com/watch?v={video_id}", "mimeType": "video/mp4"},
                          "videoMetadata": {"startOffset": f"{start}s", "endOffset": f"{end}s"}})
        schema = {k: v for k, v in VideoNotes.model_json_schema().items() if k != "title"}
        response = request_json("Gemini 영상", "POST", f"{GOOGLE_API}/models/{model}:generateContent",
            headers={"x-goog-api-key": key}, timeout=300, json={
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema,
                                     "mediaResolution": env("LEFA_VIDEO_RESOLUTION", "MEDIA_RESOLUTION_LOW"),
                                     "maxOutputTokens": min(60000, 2000 + sum(e - s for s, e in missing) * 7)}  # ~420 tokens a minute of video, with headroom so the JSON is never cut off,
            })
        try:
            body = response["candidates"][0]["content"]["parts"]
            notes = VideoNotes.model_validate_json("".join(p.get("text", "") for p in body if not p.get("thought")))
            by_index = {w.index: w for w in notes.windows}
            if set(by_index) != set(range(1, len(missing) + 1)):
                raise ValueError
        except (KeyError, IndexError, ValueError):
            raise ProviderError("Gemini 영상", "구간별 분석 응답을 받지 못했습니다.") from None
        for n, (start, end) in enumerate(missing, 1):
            w = by_index[n]
            cache["windows"][f"{start}-{end}"] = {
                "start": start, "end": end, "summary": w.summary,
                "key_points": [{"seconds": start + min(p.offset, end - start), "point": p.point} for p in w.key_points]}
        tokens = int(response.get("usageMetadata", {}).get("totalTokenCount", 0))
        cache_file(video_id).parent.mkdir(parents=True, exist_ok=True)
        cache_file(video_id).write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"video_id": video_id, "title": title, "windows": [cache["windows"][f"{s}-{e}"] for s, e in windows],
            "new_seconds": sum(e - s for s, e in missing), "tokens": tokens}
