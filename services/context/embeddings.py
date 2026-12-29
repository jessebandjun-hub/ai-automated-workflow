"""向量检索：Qdrant 集合设计、按内容哈希缓存与 LiteLLM 向量化（docs/04 第 6 节）。

集合设计：全平台共用一个集合，按 payload 过滤项目与片段类型；点 ID 由
「项目 + 片段内容哈希」派生，已存在的片段不重复向量化，天然形成缓存。
未配置向量模型时使用 NullVectorStore，检索自动降级为关键词 + 符号。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from packages.common.errors import UpstreamError
from services.context.chunker import Chunk

DEFAULT_COLLECTION = "eda_project_chunks"
_RETRIEVE_BATCH = 256


@dataclass(frozen=True)
class VectorHit:
    path: str
    line_start: int
    line_end: int
    text: str
    chunk_hash: str
    kind: str
    symbol: str | None
    heading: str | None
    score: float


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class VectorStore(Protocol):
    async def upsert(self, *, project_id: uuid.UUID, chunks: Sequence[Chunk]) -> int:
        """写入片段，返回本次实际向量化的片段数。"""
        ...

    async def delete_paths(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None: ...

    async def delete_project(self, *, project_id: uuid.UUID) -> None:
        """清空项目全部向量（仅全量重建索引时使用）。"""
        ...

    async def search(
        self,
        *,
        project_id: uuid.UUID,
        query: str,
        kinds: Sequence[str],
        limit: int,
    ) -> list[VectorHit]: ...


class NullVectorStore:
    """未启用向量检索时的降级实现。"""

    async def upsert(self, *, project_id: uuid.UUID, chunks: Sequence[Chunk]) -> int:
        return 0

    async def delete_paths(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None:
        return None

    async def delete_project(self, *, project_id: uuid.UUID) -> None:
        return None

    async def search(
        self,
        *,
        project_id: uuid.UUID,
        query: str,
        kinds: Sequence[str],
        limit: int,
    ) -> list[VectorHit]:
        return []


class LiteLLMEmbedder:
    """通过 LiteLLM 调用 embedding 模型，本地与云端模型接口一致。"""

    def __init__(self, *, model: str) -> None:
        self._model = model

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        import litellm

        try:
            response = await litellm.aembedding(model=self._model, input=list(texts))
        except Exception as exc:
            raise UpstreamError(
                "向量化调用失败", details={"model": self._model, "error": type(exc).__name__}
            ) from exc

        vectors: list[list[float]] = []
        for item in response.data:
            embedding = item["embedding"] if isinstance(item, dict) else item.embedding
            vectors.append([float(value) for value in embedding])
        return vectors


def _batched(values: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _point_id(project_id: uuid.UUID, chunk_hash: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"eda:{project_id}:{chunk_hash}")


class QdrantVectorStore:
    def __init__(
        self,
        *,
        url: str,
        api_key: str,
        embedder: Embedder,
        vector_size: int,
        batch_size: int = 32,
        collection: str = DEFAULT_COLLECTION,
    ) -> None:
        self._url = url
        self._api_key = api_key or None
        self._embedder = embedder
        self._vector_size = vector_size
        self._batch_size = batch_size
        self._collection = collection
        self._client: Any | None = None
        self._collection_ready = False

    async def _get_client(self) -> Any:
        if self._client is None:
            from qdrant_client import AsyncQdrantClient

            self._client = AsyncQdrantClient(url=self._url, api_key=self._api_key)
        return self._client

    async def _ensure_collection(self) -> Any:
        from qdrant_client import models

        client = await self._get_client()
        if self._collection_ready:
            return client
        try:
            if not await client.collection_exists(self._collection):
                await client.create_collection(
                    collection_name=self._collection,
                    vectors_config=models.VectorParams(
                        size=self._vector_size, distance=models.Distance.COSINE
                    ),
                )
                for field in ("project_id", "kind", "path"):
                    await client.create_payload_index(
                        collection_name=self._collection,
                        field_name=field,
                        field_schema=models.PayloadSchemaType.KEYWORD,
                    )
        except Exception as exc:
            raise UpstreamError(
                "向量库不可用",
                details={"collection": self._collection, "error": type(exc).__name__},
            ) from exc
        self._collection_ready = True
        return client

    async def upsert(self, *, project_id: uuid.UUID, chunks: Sequence[Chunk]) -> int:
        if not chunks:
            return 0
        from qdrant_client import models

        client = await self._ensure_collection()
        point_ids = [_point_id(project_id, chunk.chunk_hash) for chunk in chunks]

        existing: set[Any] = set()
        for batch in _batched(point_ids, _RETRIEVE_BATCH):
            records = await client.retrieve(
                collection_name=self._collection,
                ids=list(batch),
                with_payload=False,
                with_vectors=False,
            )
            existing.update(record.id for record in records)

        pending = [
            (chunk, point_id)
            for chunk, point_id in zip(chunks, point_ids, strict=True)
            if point_id not in existing
        ]

        embedded = 0
        for batch in _batched(pending, self._batch_size):
            items = list(batch)
            vectors = await self._embedder.embed([chunk.text for chunk, _ in items])
            points = [
                models.PointStruct(
                    id=point_id,
                    vector=vector,
                    payload={
                        "project_id": str(project_id),
                        "path": chunk.path,
                        "kind": chunk.kind,
                        "line_start": chunk.line_start,
                        "line_end": chunk.line_end,
                        "chunk_hash": chunk.chunk_hash,
                        "blob_hash": chunk.blob_hash,
                        "symbol": chunk.symbol,
                        "heading": chunk.heading,
                        "text": chunk.text,
                    },
                )
                for (chunk, point_id), vector in zip(items, vectors, strict=True)
            ]
            await client.upsert(collection_name=self._collection, points=points)
            embedded += len(points)
        return embedded

    async def delete_paths(self, *, project_id: uuid.UUID, paths: Sequence[str]) -> None:
        if not paths:
            return
        from qdrant_client import models

        client = await self._ensure_collection()
        await client.delete(
            collection_name=self._collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="project_id", match=models.MatchValue(value=str(project_id))
                        ),
                        models.FieldCondition(key="path", match=models.MatchAny(any=list(paths))),
                    ]
                )
            ),
        )

    async def delete_project(self, *, project_id: uuid.UUID) -> None:
        from qdrant_client import models

        client = await self._ensure_collection()
        await client.delete(
            collection_name=self._collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="project_id", match=models.MatchValue(value=str(project_id))
                        )
                    ]
                )
            ),
        )

    async def search(
        self,
        *,
        project_id: uuid.UUID,
        query: str,
        kinds: Sequence[str],
        limit: int,
    ) -> list[VectorHit]:
        if not query.strip() or limit <= 0:
            return []
        from qdrant_client import models

        client = await self._ensure_collection()
        vector = (await self._embedder.embed([query]))[0]
        conditions: list[Any] = [
            models.FieldCondition(key="project_id", match=models.MatchValue(value=str(project_id)))
        ]
        if kinds:
            conditions.append(
                models.FieldCondition(key="kind", match=models.MatchAny(any=list(kinds)))
            )

        response = await client.query_points(
            collection_name=self._collection,
            query=vector,
            query_filter=models.Filter(must=conditions),
            limit=limit,
            with_payload=True,
        )
        hits: list[VectorHit] = []
        for point in response.points:
            payload = point.payload or {}
            hits.append(
                VectorHit(
                    path=str(payload.get("path", "")),
                    line_start=int(payload.get("line_start", 1)),
                    line_end=int(payload.get("line_end", 1)),
                    text=str(payload.get("text", "")),
                    chunk_hash=str(payload.get("chunk_hash", "")),
                    kind=str(payload.get("kind", "code")),
                    symbol=payload.get("symbol"),
                    heading=payload.get("heading"),
                    score=float(point.score),
                )
            )
        return hits

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
            self._collection_ready = False


def build_vector_store(
    *,
    qdrant_url: str,
    qdrant_api_key: str,
    embedding_model: str,
    embedding_dim: int,
    batch_size: int,
) -> VectorStore:
    """按配置构造向量存储：未配置 embedding 模型时返回降级实现。"""
    if not embedding_model.strip():
        return NullVectorStore()
    return QdrantVectorStore(
        url=qdrant_url,
        api_key=qdrant_api_key,
        embedder=LiteLLMEmbedder(model=embedding_model),
        vector_size=embedding_dim,
        batch_size=batch_size,
    )
