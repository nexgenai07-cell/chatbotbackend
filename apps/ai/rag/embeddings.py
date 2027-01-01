# PATH: apps/ai/rag/embeddings.py
"""
Text -> numbers for the meaning search (Gemini embeddings, the service this project already uses).

Text of non-public documents and questions that hold private data are only sent when "gemini" is listed in
AI_PRIVATE_PROVIDERS. Otherwise those use the word search, which stays inside the database.
"""
import math
import os

import requests

from ..multi_agent import router
from ..multi_agent.ai_client import _is_bad, api_keys

MODEL = os.getenv("AI_EMBEDDING_MODEL", "gemini-embedding-001")
SIZE = 768
_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:batchEmbedContents"


def allowed(access_level="public"):
    return bool(api_keys("gemini")) and (access_level == "public" or "gemini" in router.private_providers())


def allowed_for_question():
    return bool(api_keys("gemini")) and router.provider_allowed("gemini")


def _normal(vector):
    length = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [round(x / length, 6) for x in vector]


def embed(texts, query, timeout=20):
    """One vector per text. Raises when no key works."""
    out, error = [], None
    for start in range(0, len(texts), 50):
        body = {"requests": [{"model": f"models/{MODEL}", "content": {"parts": [{"text": t[:6000]}]},
                              "taskType": "RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT",
                              "outputDimensionality": SIZE} for t in texts[start:start + 50]]}
        for key in [k for k in api_keys("gemini") if not _is_bad("gemini", k)]:
            try:
                # the key goes in a header, so it never shows up in a logged URL
                answer = requests.post(_URL.format(MODEL), json=body, headers={"x-goog-api-key": key}, timeout=timeout)
                answer.raise_for_status()
                vectors = [_normal(e["values"]) for e in answer.json()["embeddings"]]
                if len(vectors) != len(body["requests"]) or any(len(v) != SIZE for v in vectors):
                    raise ValueError("unexpected embedding size")
                out.extend(vectors)
                break
            except (requests.RequestException, KeyError, ValueError) as exc:
                error = exc
        else:
            raise RuntimeError(f"embedding failed: {type(error).__name__}")
    return out
