from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from openai import OpenAI
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import DocumentChunk


HEADING_PATTERN = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)
LATIN_TOKEN_PATTERN = re.compile(r"[a-z][a-z0-9_.-]*|\d+(?:\.\d+)?", re.IGNORECASE)
HAN_PATTERN = re.compile(r"[\u4e00-\u9fff]+")


def tokenize(text: str) -> list[str]:
    normalized = text.lower()
    tokens = LATIN_TOKEN_PATTERN.findall(normalized)
    for sequence in HAN_PATTERN.findall(normalized):
        tokens.extend(sequence)
        tokens.extend(sequence[index : index + 2] for index in range(len(sequence) - 1))
    return tokens


def chunk_markdown(path: Path) -> list[dict[str, str]]:
    text = path.read_text(encoding="utf-8").strip()
    matches = list(HEADING_PATTERN.finditer(text))
    if not matches:
        return [{"source": path.name, "heading": path.stem, "content": text}]

    chunks: list[dict[str, str]] = []
    document_title = path.stem
    for index, match in enumerate(matches):
        heading = match.group(2).strip()
        if match.group(1) == "#":
            document_title = heading
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        if body:
            chunks.append(
                {
                    "source": path.name,
                    "heading": f"{document_title} / {heading}",
                    "content": body,
                }
            )
    return chunks


class RAGService:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self._client = (
            OpenAI(api_key=self.settings.openai_api_key)
            if self.settings.openai_api_key.strip()
            else None
        )

    def index_documents(self, db: Session, use_embeddings: bool | None = None) -> dict[str, Any]:
        use_embeddings = (
            self.settings.rag_provider.lower() == "openai"
            if use_embeddings is None
            else use_embeddings
        )
        chunks: list[dict[str, str]] = []
        for path in sorted(self.settings.manual_dir.glob("*.md")):
            chunks.extend(chunk_markdown(path))

        embeddings: list[list[float] | None] = [None] * len(chunks)
        provider = "lexical"
        if use_embeddings and self._client and chunks:
            response = self._client.embeddings.create(
                model=self.settings.openai_embedding_model,
                input=[chunk["content"] for chunk in chunks],
            )
            embeddings = [item.embedding for item in response.data]
            provider = "openai"

        db.execute(delete(DocumentChunk))
        for chunk, embedding in zip(chunks, embeddings):
            db.add(
                DocumentChunk(
                    source=chunk["source"],
                    heading=chunk["heading"],
                    content=chunk["content"],
                    token_text=" ".join(tokenize(f"{chunk['heading']} {chunk['content']}")),
                    embedding_json=embedding,
                )
            )
        db.commit()
        return {"indexed_chunks": len(chunks), "provider": provider}

    def ensure_index(self, db: Session) -> None:
        if db.scalar(select(DocumentChunk.id).limit(1)) is None:
            self.index_documents(db)

    def search(self, db: Session, query: str, top_k: int | None = None) -> list[dict[str, Any]]:
        self.ensure_index(db)
        limit = max(1, min(top_k or self.settings.rag_top_k, 10))
        rows = list(db.scalars(select(DocumentChunk)).all())
        if not rows:
            return []

        query_embedding = None
        if (
            self.settings.rag_provider.lower() == "openai"
            and self._client
            and any(row.embedding_json for row in rows)
        ):
            response = self._client.embeddings.create(
                model=self.settings.openai_embedding_model,
                input=query,
            )
            query_embedding = response.data[0].embedding

        query_tokens = tokenize(query)
        query_counts = Counter(query_tokens)
        scored: list[tuple[float, DocumentChunk]] = []
        for row in rows:
            if query_embedding is not None and row.embedding_json:
                score = cosine_similarity(query_embedding, row.embedding_json)
            else:
                document_counts = Counter(row.token_text.split())
                overlap = sum(
                    min(count, document_counts.get(token, 0)) for token, count in query_counts.items()
                )
                score = overlap / max(1.0, math.sqrt(len(query_tokens) * len(document_counts)))
                if query.lower() in row.content.lower():
                    score += 1.0
                for code in re.findall(r"\bE\d{3}\b", query.upper()):
                    if code in row.heading.upper() or code in row.content.upper():
                        score += 3.0
            if score > 0:
                scored.append((score, row))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {
                "chunk_id": row.id,
                "source": row.source,
                "heading": row.heading,
                "content": row.content,
                "score": round(score, 4),
            }
            for score, row in scored[:limit]
        ]


def cosine_similarity(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if not left_norm or not right_norm:
        return 0.0
    return dot / (left_norm * right_norm)
