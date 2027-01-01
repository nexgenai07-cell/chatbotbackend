# PATH: apps/ai/rag/index.py
"""
Text -> sections -> database.

Indexing again only touches sections whose text changed. The old sections stay searchable until the new ones are
saved in one transaction, so there is no moment with half a document.
"""
import hashlib
import logging
import re

from django.core.cache import cache
from django.db import connection, transaction
from django.utils import timezone

from ..models import KnowledgeChunk, KnowledgeDocument
from . import embeddings

logger = logging.getLogger("ai.rag")

MAX_CHARS = 1200
MAX_SECTIONS = 3000
VERSION_KEY = "ai:knowledge_version"
# instructions to an AI model must never become searchable "knowledge"
_NEVER_INDEX = re.compile(r"system\s+prompts?|agent\s+prompts?|api\s+keys?|credentials", re.I)


def split(text, title=""):
    """[(section name, text)]. One heading = one section; long sections are cut between paragraphs."""
    sections, path, lines, skip = [], {}, [], None

    def close():
        body = "\n".join(lines).strip()
        lines.clear()
        if body and skip is None:
            name = " > ".join(path[k] for k in sorted(path) if path[k].lower() != title.lower())
            sections.extend((name, part) for part in _parts(body))

    for line in text.split("\n"):
        found = re.match(r"^(#{1,6})\s+(.+?)\s*#*$", line)
        if not found:
            lines.append(line)
            continue
        close()
        level = len(found.group(1))
        if skip is not None and level <= skip:
            skip = None
        if skip is None and _NEVER_INDEX.search(found.group(2)):
            skip = level
        path = {k: v for k, v in path.items() if k < level}
        path[level] = found.group(2)
    close()
    return sections


def _parts(body):
    blocks, out, current = [], [], ""
    for block in re.split(r"\n\s*\n", body):
        while len(block) > MAX_CHARS:          # one very long paragraph: cut at a sentence or line end
            cut = max(block.rfind(". ", 0, MAX_CHARS), block.rfind("\n", 0, MAX_CHARS), 0) + 1
            cut = cut if cut > MAX_CHARS // 3 else MAX_CHARS
            blocks.append(block[:cut])
            block = block[cut:]
        blocks.append(block)
    for block in (b.strip() for b in blocks):
        if current and len(current) + len(block) > MAX_CHARS:
            out.append(current)
            # the last lines go along, so an answer that spans the cut is not lost
            tail = current[-160:]
            current = tail[tail.find(" ") + 1:] + "\n\n" + block
        else:
            current = f"{current}\n\n{block}" if current else block
    return out + ([current] if current.strip() else [])


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def vector_column():
    """True when the pgvector column exists (see migration 0008 and `manage.py enable_pgvector`)."""
    known = cache.get("ai:pgvector")
    if known is None:
        known = False
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                               "AND table_name = 'knowledge_chunks' AND column_name = 'embedding_vec'")
                known = cursor.fetchone() is not None
        cache.set("ai:pgvector", known, 300)
    return known


def _fill_vectors(document):
    if not vector_column():
        return
    with connection.cursor() as cursor:
        cursor.execute("UPDATE knowledge_chunks SET embedding_vec = CASE WHEN embedding IS NULL OR "
                       "jsonb_typeof(embedding) <> 'array' THEN NULL ELSE (embedding::text)::vector END "
                       "WHERE document_id = %s", [document.pk])


def changed():
    """Cached answers from documents stop being used (reply_cache puts this number in its key)."""
    try:
        cache.incr(VERSION_KEY)
    except ValueError:
        cache.set(VERSION_KEY, int(timezone.now().timestamp()), None)


def version():
    return cache.get(VERSION_KEY) or 0


def index_document(document, force=False):
    """Returns "unchanged", "indexed" or raises. Safe to repeat."""
    text_hash = digest(f"{document.title}\n{document.content}")
    if not force and document.is_indexed and document.content_hash == text_hash:
        moved = document.chunks.exclude(access_level=document.access_level).update(access_level=document.access_level)
        if moved:
            _embed(document)
            changed()
        return "unchanged"
    sections = split(document.content, document.title)
    if not sections:
        raise ValueError("The document has no text to search.")
    if len(sections) > MAX_SECTIONS:
        raise ValueError("The document is too long. Split it into smaller documents.")
    old = {c.text_hash: c for c in document.chunks.all()}
    rows = []
    for position, (section, text) in enumerate(sections):
        row_hash = digest(f"{section}\n{text}")
        kept = None if force else old.get(row_hash)
        rows.append(KnowledgeChunk(document=document, position=position, section=section[:255], text=text,
                                   text_hash=row_hash, access_level=document.access_level,
                                   embedding=kept.embedding if kept else None,
                                   embedding_model=kept.embedding_model if kept else ""))
    with transaction.atomic():
        document.chunks.all().delete()
        KnowledgeChunk.objects.bulk_create(rows, batch_size=200)
        document.version = document.version + 1 if document.content_hash else 1
        document.content_hash, document.chunk_count = text_hash, len(rows)
        document.is_indexed, document.indexed_at, document.index_error = True, timezone.now(), ""
        document.save()
    _embed(document)
    changed()
    return "indexed"


def _embed(document):
    """Vectors are an extra: without them the word search still works."""
    if not embeddings.allowed(document.access_level):
        # a document that became private must not keep vectors nobody may compare against
        return _fill_vectors(document)
    rows = list(document.chunks.exclude(embedding_model=embeddings.MODEL))
    if rows:
        try:
            vectors = embeddings.embed([f"{document.title}. {r.section}\n{r.text}" for r in rows], query=False)
        except Exception as exc:
            logger.warning("[rag] no vectors for document %s: %s", document.pk, type(exc).__name__)
            KnowledgeDocument.objects.filter(pk=document.pk).update(
                index_error="Saved with word search only: the embedding service did not answer. Re-index later.")
            return
        for row, vector in zip(rows, vectors):
            row.embedding, row.embedding_model = vector, embeddings.MODEL
        KnowledgeChunk.objects.bulk_update(rows, ["embedding", "embedding_model"], batch_size=100)
    _fill_vectors(document)


def save_text(title, text, access_level, source_name="", user=None):
    """New document, or a new version of the document with the same title. Returns (document, result)."""
    document = KnowledgeDocument.objects.filter(title__iexact=title).first() or KnowledgeDocument(title=title)
    document.content, document.access_level, document.source_name = text, access_level, source_name[:255]
    document.uploaded_by = user or document.uploaded_by
    document.save()
    return document, index_document(document)
