"""Tiny RAG: chunk the topic's sources, embed through the HAI gateway, return the closest chunks with citable ids."""
import json
import math
import re

from .config import data_dir, env, topics_dir
from .integrations.providers import ProviderError, request_json
from .models import HAI_API


def video_chunks(video_id):
    file = data_dir() / "sources" / f"{video_id}.json"
    if not file.is_file():
        return []
    notes = json.loads(file.read_text(encoding="utf-8"))
    chunks = [{"id": f"{video_id}@summary", "text": notes["summary"]}]
    chunks += [{"id": f"{video_id}@{p['seconds']}s", "text": p["point"]} for p in notes["key_points"]]
    return chunks


def video_title(video_id):
    file = data_dir() / "sources" / f"{video_id}.json"
    return (json.loads(file.read_text(encoding="utf-8")).get("title") if file.is_file() else "") or video_id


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


def retrieve(query, chunks, k=5):
    if not chunks:
        return []
    *vectors, target = embed([c["text"] for c in chunks] + [query])
    ranked = sorted(zip(chunks, vectors), key=lambda pair: cosine(target, pair[1]), reverse=True)
    return [chunk for chunk, _ in ranked[:k]]
