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


CLIP_SECONDS = 120  # a requested window is watched as clips this long, so the model's own clock stays accurate


class KeyPoint(BaseModel):
    at: int = Field(ge=0, description="영상 전체 기준 초(클립 라벨에 적힌 시작초 이상, 끝초 미만)")
    label: str = Field(description="이 항목의 소제목(20자 안팎)")
    detail: str = Field(description="이 시점에 영상이 말하거나 보여주는 구체적 내용 2~3문장: 동작의 순서, 용어, 수치, 강조한 이유를 포함")
    quote: str = Field(description="이 시점에 들린 핵심 말을 짧게 그대로. 말이 없으면 화면에 보이는 것")


class ClipNotes(BaseModel):
    index: int = Field(ge=1, description="클립 번호")
    summary: str = Field(description="이 클립의 요약 2문장 이내")
    key_points: list[KeyPoint]


class VideoNotes(BaseModel):
    clips: list[ClipNotes]


def split_clips(start, end):
    clips, at = [], start
    while at < end:
        stop = min(at + CLIP_SECONDS, end)
        stop = end if end - stop < 30 else stop  # never leave a tiny tail clip
        clips.append((at, stop))
        at = stop
    return clips


def cache_file(video_id):
    return data_dir() / "sources" / f"{video_id}.json"


def load_cache(video_id):
    file = cache_file(video_id)
    cache = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}
    return {"video_id": video_id, "title": "", "chapters": [], **cache, "windows": cache.get("windows", {})}


def chapter_at(chapters, seconds):
    return next((c["title"] for c in reversed(chapters) if c["start"] <= seconds), "")


def extract_windows(video_id, title, chapters, windows, focus):
    """Gemini watches the missing windows in ONE request, each cut into short clips. Seen windows come from the disk cache."""
    cache = load_cache(video_id)
    cache.update(title=title, chapters=chapters)
    missing = [w for w in windows if f"{w[0]}-{w[1]}" not in cache["windows"]]
    tokens = 0
    if missing:
        key = env("GEMINI_API_KEY")
        if not key:
            raise ProviderError("Gemini 영상", ".env에 GEMINI_API_KEY를 입력하세요.")
        model = env("GEMINI_VIDEO_MODEL") or env("GEMINI_MODEL", "gemini-3.5-flash-lite")
        clips = [(w, c) for w in missing for c in split_clips(*w)]
        parts = [{"text": f"학습 주제 '{focus}'에 필요한 내용 중심으로 한국어로 정리하세요. 아래는 영상을 짧은 클립으로 나눈 것입니다. "
                          "각 클립마다 summary와 key_points를 만드세요.\n"
                          "- key_points는 시간 순서대로, 말하는 내용·설명 대상·동작·예시·시범 장면이 하나라도 바뀌면 새 항목으로 나눕니다. 개수 제한은 없습니다. "
                          "설명이 이어지는 일반적인 클립이라면 8~12개 정도로 잘게 나누고, 인사·구독 요청처럼 학습 내용이 없는 부분은 한 항목으로 묶거나 생략하세요. "
                          "항목 수를 채우려고 같은 내용을 반복하거나 영상에 없는 내용을 지어내지는 마세요. 실제로 들리고 보이는 것만 씁니다.\n"
                          "- at은 영상 전체 기준 초입니다. 클립 라벨의 시작~끝 초 범위 안의 값만 쓰세요.\n"
                          "- detail은 2~3문장으로 구체적으로(동작의 순서, 용어, 수치, 강조한 이유), quote는 실제로 들린 핵심 말을 짧게 그대로 적으세요."}]
        for n, (_, (start, end)) in enumerate(clips, 1):
            label = chapter_at(chapters, start)
            parts.append({"text": f"[클립 {n}] 영상의 {start}초~{end}초 (길이 {end - start}초)" + (f" (챕터: {label})" if label else "")})
            parts.append({"fileData": {"fileUri": f"https://www.youtube.com/watch?v={video_id}", "mimeType": "video/mp4"},
                          "videoMetadata": {"startOffset": f"{start}s", "endOffset": f"{end}s"}})
        schema = {k: v for k, v in VideoNotes.model_json_schema().items() if k != "title"}
        response = request_json("Gemini 영상", "POST", f"{GOOGLE_API}/models/{model}:generateContent",
            headers={"x-goog-api-key": key}, timeout=300, json={
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {
                    "responseMimeType": "application/json", "responseJsonSchema": schema,
                    "mediaResolution": env("LEFA_VIDEO_RESOLUTION", "MEDIA_RESOLUTION_LOW"),
                    # ~720 output tokens a minute of video, with headroom so the JSON is never cut off
                    "maxOutputTokens": min(60000, 2000 + sum(e - s for s, e in missing) * 12)},
            })
        try:
            body = response["candidates"][0]["content"]["parts"]
            notes = VideoNotes.model_validate_json("".join(p.get("text", "") for p in body if not p.get("thought")))
            by_index = {c.index: c for c in notes.clips}
            if set(by_index) != set(range(1, len(clips) + 1)):
                raise ValueError
        except (KeyError, IndexError, ValueError):
            raise ProviderError("Gemini 영상", "클립별 분석 응답을 받지 못했습니다.") from None
        built = {w: {"start": w[0], "end": w[1], "summary": [], "key_points": [], "dropped": 0, "dropped_why": []} for w in missing}
        for n, (window, (start, end)) in enumerate(clips, 1):
            clip, seen = by_index[n], set()
            built[window]["summary"].append(clip.summary)
            for p in clip.key_points:
                # the model sometimes counts from the clip start instead: a value before the clip that fits its length can only mean that
                if p.at < start and p.at < end - start:
                    p.at += start
                # any other time outside the clip, or a repeated sentence, is made up: drop it, never clamp it
                reason = ("범위 밖" if not start <= p.at < end else "반복" if p.detail.strip() in seen else "빈 설명" if not p.detail.strip() else "")
                if reason:
                    built[window]["dropped"] += 1
                    built[window]["dropped_why"].append(f"클립 {start}-{end}: {p.at}초 {reason}")
                    continue
                seen.add(p.detail.strip())
                built[window]["key_points"].append({"seconds": p.at, "label": p.label.strip(),
                                                    "detail": p.detail.strip(), "quote": p.quote.strip()})
        for window, entry in built.items():
            cache["windows"][f"{window[0]}-{window[1]}"] = {**entry, "summary": " ".join(entry["summary"])}
        tokens = int(response.get("usageMetadata", {}).get("totalTokenCount", 0))
        cache_file(video_id).parent.mkdir(parents=True, exist_ok=True)
        cache_file(video_id).write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"video_id": video_id, "title": title, "windows": [cache["windows"][f"{s}-{e}"] for s, e in windows],
            "new_seconds": sum(e - s for s, e in missing), "tokens": tokens}
