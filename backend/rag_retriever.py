"""Runbook ingestion, semantic chunking, and Hybrid RAG retrieval.

Supports ChromaDB + `BAAI/bge-small-en-v1.5` locally (with subprocess safety
probing plus an offline lexical-hash embedding and NumPy JSON vector store
fallback when native DLLs or Rust/hnswlib bindings fail on older CPUs), and
Databricks AI Vector Search in production.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import numpy as np

from backend.config import Settings, get_settings

logger = logging.getLogger(__name__)

ERROR_CODE_RE = re.compile(r"\b(?:ERR|DQ)_[A-Z0-9_]+\b")
TOKEN_RE = re.compile(r"[a-z0-9_]+")
COLLECTION_NAME = "iot_runbooks"

_RUNTIME_PROBE_CACHE: Dict[str, Tuple[bool, bool]] = {}


class OfflineHashEmbeddingFunction:
    """Deterministic lightweight embedding fallback when PyTorch/HF is unavailable."""

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def __call__(self, input: List[str]) -> List[List[float]]:
        embeddings: List[List[float]] = []
        for text in input:
            vec = [0.0] * self.dim
            lowered = text.lower()
            tokens = TOKEN_RE.findall(lowered)
            # Weight exact error/DQ codes heavily so runbook lookup stays accurate offline
            codes = ERROR_CODE_RE.findall(text)
            weighted_terms = tokens + [c.lower() for c in codes for _ in range(4)]

            for term in weighted_terms:
                digest = hashlib.blake2b(term.encode("utf-8"), digest_size=8).digest()
                idx = int.from_bytes(digest[:4], "little") % self.dim
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                vec[idx] += sign

            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            embeddings.append([v / norm for v in vec])
        return embeddings


def _probe_native_runtime(embedding_model: str) -> Tuple[bool, bool]:
    """Subprocess-probe sentence_transformers and chromadb to avoid in-process crashes."""
    if embedding_model in _RUNTIME_PROBE_CACHE:
        return _RUNTIME_PROBE_CACHE[embedding_model]

    st_code = (
        "import sys; "
        "from sentence_transformers import SentenceTransformer; "
        f"m = SentenceTransformer({embedding_model!r}); "
        "v = m.encode(['health check']); "
        "assert len(v) == 1"
    )
    st_ok = False
    try:
        res_st = subprocess.run(
            [sys.executable, "-c", st_code],
            capture_output=True,
            text=True,
            timeout=60,
        )
        st_ok = res_st.returncode == 0
        if not st_ok:
            logger.warning(
                "SentenceTransformer probe failed (rc=%s); using offline hash embeddings.",
                res_st.returncode,
            )
    except Exception as exc:
        logger.warning("SentenceTransformer probe errored (%s); using offline hash embeddings.", exc)

    chroma_ok = False
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            chroma_code = (
                "import chromadb; "
                f"c = chromadb.PersistentClient(path={tmpdir!r}); "
                "col = c.get_or_create_collection('probe_col'); "
                "col.upsert(ids=['1'], documents=['thermal runaway probe'], embeddings=[[0.1]*8]); "
                "q = col.query(query_embeddings=[[0.1]*8], n_results=1); "
                "assert q['ids'][0] == ['1']"
            )
            res_ch = subprocess.run(
                [sys.executable, "-c", chroma_code],
                capture_output=True,
                text=True,
                timeout=30,
            )
            chroma_ok = res_ch.returncode == 0
            if not chroma_ok:
                logger.warning(
                    "ChromaDB native probe failed (rc=%s); using LocalPersistentVectorStore.",
                    res_ch.returncode,
                )
    except Exception as exc:
        logger.warning("ChromaDB native probe errored (%s); using LocalPersistentVectorStore.", exc)

    _RUNTIME_PROBE_CACHE[embedding_model] = (st_ok, chroma_ok)
    return st_ok, chroma_ok


class LocalPersistentVectorStore:
    """Pure-Python + NumPy persisted vector store fallback when Chroma crashes."""

    def __init__(self, persist_dir: Path, embedding_fn: Any) -> None:
        self.persist_dir = persist_dir
        self.embedding_fn = embedding_fn
        self.store_path = persist_dir / "runbooks_vectors.json"
        self._records: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if self.store_path.exists():
            try:
                data = json.loads(self.store_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._records = data
            except Exception as exc:
                logger.warning("Could not read vector store JSON (%s); resetting.", exc)
                self._records = []

    def _save(self) -> None:
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text(
            json.dumps(self._records, indent=2), encoding="utf-8"
        )

    def count(self) -> int:
        return len(self._records)

    def clear(self) -> None:
        self._records = []
        self._save()

    def upsert(self, chunks: List[Dict[str, Any]]) -> None:
        docs = [c["content"] for c in chunks]
        vectors = self.embedding_fn(docs)
        by_id = {rec["id"]: rec for rec in self._records}
        for chunk, vec in zip(chunks, vectors):
            arr = np.asarray(vec, dtype=np.float32)
            norm = float(np.linalg.norm(arr)) or 1.0
            normed = (arr / norm).tolist()
            by_id[chunk["id"]] = {
                "id": chunk["id"],
                "title": chunk["title"],
                "source": chunk["source"],
                "error_codes": chunk["error_codes"],
                "content": chunk["content"],
                "embedding": normed,
            }
        self._records = list(by_id.values())
        self._save()

    def query(self, query_text: str, top_k: int = 3) -> List[Dict[str, Any]]:
        if not self._records:
            return []
        q_vec = np.asarray(self.embedding_fn([query_text])[0], dtype=np.float32)
        q_norm = float(np.linalg.norm(q_vec)) or 1.0
        q_unit = q_vec / q_norm

        matrix = np.asarray([rec["embedding"] for rec in self._records], dtype=np.float32)
        scores = matrix @ q_unit
        top_indices = np.argsort(-scores)[: min(top_k, len(self._records))]

        results: List[Dict[str, Any]] = []
        for idx in top_indices:
            rec = self._records[int(idx)]
            results.append(
                {
                    "id": rec["id"],
                    "title": rec["title"],
                    "source": rec["source"],
                    "error_codes": list(rec.get("error_codes") or []),
                    "content": rec["content"],
                    "score": round(float(max(0.0, scores[int(idx)])), 4),
                }
            )
        return results


class RunbookRetriever:
    """Ingests markdown runbooks and retrieves relevant remediation sections."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self._client: Any = None
        self._embedding_fn: Any = None
        self._fallback_store: Optional[LocalPersistentVectorStore] = None
        self._chroma_available: Optional[bool] = None

    def _ensure_runtime(self) -> None:
        """Probe native libraries once and initialize embedding & store strategy."""
        if self._chroma_available is not None and self._embedding_fn is not None:
            return

        st_ok, chroma_ok = _probe_native_runtime(self.settings.embedding_model)
        self._chroma_available = chroma_ok

        if st_ok:
            try:
                from chromadb.utils.embedding_functions import (
                    SentenceTransformerEmbeddingFunction,
                )

                self._embedding_fn = SentenceTransformerEmbeddingFunction(
                    model_name=self.settings.embedding_model
                )
            except Exception as exc:
                logger.warning("SentenceTransformer init failed (%s); using offline hash.", exc)
                self._embedding_fn = OfflineHashEmbeddingFunction(dim=384)
        else:
            self._embedding_fn = OfflineHashEmbeddingFunction(dim=384)

    def _get_fallback_store(self) -> LocalPersistentVectorStore:
        self._ensure_runtime()
        if self._fallback_store is None:
            self._fallback_store = LocalPersistentVectorStore(
                persist_dir=self.settings.chroma_persist_dir,
                embedding_fn=self._embedding_fn,
            )
        return self._fallback_store

    def _get_chroma_collection(self):
        """Return or create the persistent ChromaDB runbooks collection."""
        self._ensure_runtime()
        import chromadb

        if self._client is None:
            self.settings.chroma_persist_dir.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(
                path=str(self.settings.chroma_persist_dir)
            )
        return self._client.get_or_create_collection(
            name=COLLECTION_NAME,
            embedding_function=self._embedding_fn,
            metadata={"hnsw:space": "cosine"},
        )

    @staticmethod
    def chunk_markdown(file_path: Path) -> List[Dict[str, Any]]:
        """Split a markdown runbook into semantic chunks along ## and ### headings."""
        raw_text = file_path.read_text(encoding="utf-8")
        lines = raw_text.splitlines()

        chunks: List[Dict[str, Any]] = []
        h1_title = file_path.stem
        h2_title = ""
        h3_title = ""
        buffer: List[str] = []

        def flush_chunk() -> None:
            body = "\n".join(buffer).strip()
            if not body or len(body) < 25:
                return
            title_parts = [p for p in (h2_title, h3_title) if p]
            title = " > ".join(title_parts) if title_parts else h1_title
            full_text = f"{title}\n\n{body}" if title else body
            codes = sorted(set(ERROR_CODE_RE.findall(full_text)))
            chunk_id = f"{file_path.stem}::{len(chunks)}"
            chunks.append(
                {
                    "id": chunk_id,
                    "title": title,
                    "source": file_path.name,
                    "error_codes": codes,
                    "content": full_text,
                }
            )

        for line in lines:
            stripped = line.strip()
            if stripped.startswith("# ") and not stripped.startswith("## "):
                h1_title = stripped[2:].strip()
            elif stripped.startswith("## "):
                flush_chunk()
                buffer = []
                h2_title = stripped[3:].strip()
                h3_title = ""
            elif stripped.startswith("### "):
                flush_chunk()
                buffer = []
                h3_title = stripped[4:].strip()
            else:
                buffer.append(line)

        flush_chunk()
        return chunks

    def ingest_runbooks(self, force: bool = False) -> int:
        """Index all markdown runbooks under `runbooks_dir` locally."""
        if not self.settings.is_local:
            logger.info("Skipping local ingestion in DATABRICKS mode.")
            return 0

        runbooks_dir = self.settings.runbooks_dir
        if not runbooks_dir.exists():
            logger.warning("Runbooks directory '%s' does not exist.", runbooks_dir)
            return 0

        all_chunks: List[Dict[str, Any]] = []
        for md_file in sorted(runbooks_dir.glob("*.md")):
            all_chunks.extend(self.chunk_markdown(md_file))

        if not all_chunks:
            return 0

        self._ensure_runtime()
        if not self._chroma_available:
            store = self._get_fallback_store()
            if not force and store.count() == len(all_chunks):
                return store.count()
            if force:
                store.clear()
            store.upsert(all_chunks)
            logger.info(
                "Ingested %d runbook chunks into LocalPersistentVectorStore.",
                len(all_chunks),
            )
            return len(all_chunks)

        if force and self._client is not None:
            try:
                self._client.delete_collection(COLLECTION_NAME)
            except Exception:
                pass

        collection = self._get_chroma_collection()
        if not force and collection.count() == len(all_chunks):
            return collection.count()

        if force and collection.count() > 0:
            existing_ids = collection.get().get("ids", [])
            if existing_ids:
                collection.delete(ids=existing_ids)

        collection.upsert(
            ids=[c["id"] for c in all_chunks],
            documents=[c["content"] for c in all_chunks],
            metadatas=[
                {
                    "title": c["title"],
                    "source": c["source"],
                    "error_codes": ",".join(c["error_codes"]),
                }
                for c in all_chunks
            ],
        )
        logger.info("Ingested %d runbook chunks into ChromaDB.", len(all_chunks))
        return len(all_chunks)

    def retrieve(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """Retrieve the top-k most relevant runbook sections for a query."""
        if not query or not query.strip():
            return []

        if self.settings.is_local:
            return self._retrieve_local(query, top_k=top_k)
        return self._retrieve_databricks(query, top_k=top_k)

    def _retrieve_local(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """Semantic search over ChromaDB or LocalPersistentVectorStore."""
        self._ensure_runtime()
        if not self._chroma_available:
            store = self._get_fallback_store()
            if store.count() == 0:
                self.ingest_runbooks(force=True)
            return store.query(query, top_k=top_k)

        collection = self._get_chroma_collection()
        if collection.count() == 0:
            self.ingest_runbooks(force=True)

        total = collection.count()
        if total == 0:
            return []

        n_results = min(top_k, total)
        raw = collection.query(
            query_texts=[query],
            n_results=n_results,
            include=["documents", "metadatas", "distances"],
        )

        ids = (raw.get("ids") or [[]])[0]
        docs = (raw.get("documents") or [[]])[0]
        metas = (raw.get("metadatas") or [[]])[0]
        distances = (raw.get("distances") or [[]])[0]

        results: List[Dict[str, Any]] = []
        for chunk_id, doc, meta, dist in zip(ids, docs, metas, distances):
            codes_str = (meta or {}).get("error_codes", "")
            codes = [c.strip() for c in codes_str.split(",") if c.strip()]
            score = round(max(0.0, 1.0 - float(dist)), 4) if dist is not None else 0.0
            results.append(
                {
                    "id": chunk_id,
                    "title": (meta or {}).get("title", chunk_id),
                    "source": (meta or {}).get("source", "iot_errors.md"),
                    "error_codes": codes,
                    "content": doc,
                    "score": score,
                }
            )
        return results

    def _retrieve_databricks(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """Query Databricks Mosaic AI Vector Search REST API."""
        host = self.settings.databricks_host.rstrip("/")
        token = self.settings.databricks_token
        index_name = self.settings.databricks_vector_search_index

        if not host or not token or not index_name:
            raise ValueError(
                "DATABRICKS_HOST, DATABRICKS_TOKEN, and DATABRICKS_VECTOR_SEARCH_INDEX "
                "must be configured when MODE=DATABRICKS."
            )

        url = f"{host}/api/2.0/vector-search/indexes/{index_name}/query"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        payload = {
            "query_text": query,
            "columns": ["id", "title", "source", "error_codes", "content"],
            "num_results": top_k,
        }

        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

        col_names = [
            col["name"] for col in data.get("manifest", {}).get("columns", [])
        ]
        rows = data.get("result", {}).get("data_array", []) or []

        results: List[Dict[str, Any]] = []
        for row in rows:
            record = dict(zip(col_names, row))
            raw_codes = record.get("error_codes", "")
            if isinstance(raw_codes, str):
                codes = [c.strip() for c in raw_codes.split(",") if c.strip()]
            else:
                codes = list(raw_codes or [])
            results.append(
                {
                    "id": record.get("id", ""),
                    "title": record.get("title", "Runbook Section"),
                    "source": record.get("source", "databricks_vector_search"),
                    "error_codes": codes,
                    "content": record.get("content", ""),
                    "score": round(float(record.get("score", 0.0)), 4),
                }
            )
        return results

    def get_chunk_count(self) -> int:
        """Return number of indexed runbook chunks (LOCAL mode)."""
        if not self.settings.is_local:
            return 0
        self._ensure_runtime()
        if not self._chroma_available:
            return self._get_fallback_store().count()
        collection = self._get_chroma_collection()
        return collection.count()
