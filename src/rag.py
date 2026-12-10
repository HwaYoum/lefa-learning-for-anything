"""Tiny RAG: chunk the topic's sources, embed through the HAI gateway, return the closest chunks with citable ids."""
import math
import re

from .config import env, topics_dir
from .integrations.providers import ProviderError, chapter_at, load_cache, request_json
from .models import HAI_API


def point_text(point):
    if "detail" not in point:  # a note saved by an older version
        return point["point"]
    quote = f' (영상 속 말: "{point["quote"]}")' if point.get("quote") else ""
    return f"{point['label']}: {point['detail']}{quote}"


def video_chunks(video_id, window_keys=None):
    """One chunk per window summary and per key point; ids carry the second so a citation can link to that moment."""
    cache = load_cache(video_id)

    def chunk(seconds, text):
        chapter = chapter_at(cache["chapters"], seconds)
        return {"id": f"{video_id}@{seconds}s", "text": f"({chapter}) {text}" if chapter else text}

    chunks = {}
    for key, window in cache["windows"].items():
        if window_keys is not None and key not in window_keys:
            continue
        for part in [chunk(window["start"], window["summary"])] + [chunk(p["seconds"], point_text(p)) for p in window["key_points"]]:
            # a summary and a key point can share a second: merge them so every citable id is unique
            old = chunks.get(part["id"])
            chunks[part["id"]] = {**part, "text": f"{old['text']} {part['text']}"} if old else part
    return list(chunks.values())


def video_title(video_id):
    return load_cache(video_id)["title"] or video_id


def doc_chunks(topic):
    """One chunk per paragraph, prefixed with its nearest heading so the heading's subject travels with it."""
    chunks = []
    for file in sorted((topics_dir() / topic / "docs").glob("*.md")):
        heading, n = "", 0
        for paragraph in re.split(r"\n\s*\n", file.read_text(encoding="utf-8")):
            paragraph = paragraph.strip()
            if paragraph.startswith("#"):
                heading = paragraph.lstrip("# ").strip()
            elif paragraph:
                n += 1
                chunks.append({"id": f"{file.name}#{n}", "text": f"({heading}) {paragraph}" if heading else paragraph})
    return chunks


def embed(texts):
    key = env("HAI_GPT_API_KEY")
    if not key:
        raise ProviderError("HAI 임베딩", ".env에 HAI_GPT_API_KEY를 입력하세요.")
    response = request_json("HAI 임베딩", "POST", f"{HAI_API}/embeddings/", headers={"Authorization": f"Bearer {key}"},
                            json={"model": env("LEFA_EMBED_MODEL", "text-embedding-3-small"), "input": texts})
    rows = sorted(response["data"], key=lambda row: row["index"])
    if len(rows) != len(texts):
        raise ProviderError("HAI 임베딩", "응답 개수가 입력과 일치하지 않습니다.")
    return [row["embedding"] for row in rows]


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b)) / ((math.hypot(*a) * math.hypot(*b)) or 1)


def retrieve(query, chunks, k=12):
    if not chunks:
        return []
    *vectors, target = embed([c["text"] for c in chunks] + [query])
    ranked = sorted(zip(chunks, vectors), key=lambda pair: cosine(target, pair[1]), reverse=True)
    return [chunk for chunk, _ in ranked[:k]]
