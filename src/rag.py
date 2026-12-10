"""Tiny RAG: chunk the topic's sources, embed with Ollama, return the closest chunks with citable ids."""
import json
import math
import re

from langchain_ollama import OllamaEmbeddings

from .config import data_dir, env, topics_dir
from .models import DEFAULT_OLLAMA


def video_chunks(video_id):
    file = data_dir() / "sources" / f"{video_id}.json"
    if not file.is_file():
        return []
    notes = json.loads(file.read_text(encoding="utf-8"))
    chunks = [{"id": f"{video_id}@summary", "text": notes["summary"]}]
    chunks += [{"id": f"{video_id}@{p['seconds']}s", "text": p["point"]} for p in notes["key_points"]]
    return chunks


def doc_chunks(topic):
    chunks = []
    for file in sorted((topics_dir() / topic / "docs").glob("*.md")):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", file.read_text(encoding="utf-8")) if p.strip()]
        merged, buffer = [], ""
        for paragraph in paragraphs:  # glue headings and short lines to the paragraph that follows
            buffer = f"{buffer}\n{paragraph}".strip()
            if len(buffer) >= 80:
                merged.append(buffer)
                buffer = ""
        merged += [buffer] if buffer else []
        chunks += [{"id": f"{file.name}#{n}", "text": text} for n, text in enumerate(merged, 1)]
    return chunks


def embedder():
    return OllamaEmbeddings(model=env("LEFA_EMBED_MODEL") or env("LEFA_OLLAMA_MODEL", DEFAULT_OLLAMA),
                            base_url=env("LEFA_OLLAMA_URL", "http://127.0.0.1:11434"))


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b)) / ((math.hypot(*a) * math.hypot(*b)) or 1)


def retrieve(query, chunks, k=4):
    if not chunks:
        return []
    model = embedder()
    vectors = model.embed_documents([c["text"] for c in chunks])
    target = model.embed_query(query)
    ranked = sorted(zip(chunks, vectors), key=lambda pair: cosine(target, pair[1]), reverse=True)
    return [chunk for chunk, _ in ranked[:k]]
