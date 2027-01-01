# PATH: apps/ai/rag/search.py
"""
Finds document sections for a question. The access level is part of the database query, so a section the person may
not read is never loaded, ranked or shown to a model.
"""
import logging
import re
from dataclasses import dataclass

from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db import connection

from .. import authz
from ..models import KnowledgeChunk
from ..multi_agent import router
from . import embeddings, index

logger = logging.getLogger("ai.rag")

MIN_SIMILARITY = 0.62          # cosine; below this a section is about something else

# Roman Urdu / Urdu words in policy questions -> words used in the documents
_WORDS = (
    (r"wapas\w*|wapis\w*|واپس\w*", "return"), (r"paisa|paise|raqam|رقم|پیسے", "refund payment"),
    (r"tabdeel|badal\w*|تبدیل", "exchange return"), (r"pohanch\w*|pahunch\w*|(?<!cash on )\bdeliver\w*|پہنچ\w*|ڈیلیوری", "shipping delivery"),
    (r"kitn[ei]\s+din|kab\s+tak|کتنے\s+دن", "days"), (r"shikayat|شکایت", "complaint"), (r"rabta|raabta|رابطہ", "contact support"),
    (r"qeemat|قیمت", "price"), (r"adaigi|adayegi|ادائیگی", "payment"), (r"mansookh|کینسل|منسوخ", "cancel cancellation"),
    (r"\bcod\b", "cash on delivery"), (r"\bship\w*", "shipping delivery"), (r"khat[ae]|اکاؤنٹ", "account"),
    (r"shehr\w*|شہر", "city cities"), (r"\bjazz\s*cash|\beasy\s*paisa", "easypaisa jazzcash QR payment"),
    (r"mehfooz|safe|secure", "security"), (r"تصدیق", "verification"), (r"\bpay\b|\bpaying\b", "payment"),
    (r"پالیسی", "policy"), (r"\bfees?\b|\bcharges?\b|kharch\w*", "charges"),
)
_STOP = set("""a an the is are am was were be do does did can could will would should may i you we they he she it my your our
their me us of to in on at for from by with and or if as this that these those what which who whom how when where why much many
long there here any some please tell about have has had get got give want need know store shop policy hai hain ho hota hoti hote
ka ki ke ko mein mai me se par pe kya kia kaise kese kab kahan kyun kitna kitni kitne aur ya agar main mera meri mere aap ap
tum hum ye yeh wo woh kar karo karna karte karta karti sakta sakte sakti hun hoon hu batao bata btao dein chahiye tak din jata jati raha milega milegi
your's not no yes also just""".split())


@dataclass
class Hit:
    id: int
    title: str
    section: str
    text: str
    access_level: str
    updated: str
    coverage: float = 0.0
    similarity: float = 0.0


def terms(question):
    text = str(question or "").lower()
    extra = [english for pattern, english in _WORDS if re.search(pattern, text)]
    words = re.findall(r"[a-z][a-z0-9-]{1,}", text + " " + " ".join(extra))
    return list(dict.fromkeys(w for w in words if w not in _STOP))[:16]


def _stem(word):
    """Good enough to compare 'returned' with 'returns'. The database does the real stemming."""
    for end in ("ations", "ation", "ing", "ies", "es", "ed", "s", "y"):
        if word.endswith(end) and len(word) - len(end) >= 3:
            word = word[:-len(end)]
            break
    return word[:-1] if len(word) > 4 and word[-1] == word[-2] else word      # cancell(ation) = cancel


def _allowed_rows(user):
    return KnowledgeChunk.objects.filter(
        access_level__in=authz.document_levels(user), document__access_level__in=authz.document_levels(user),
        document__is_active=True, document__is_indexed=True)


def _by_words(rows, words, limit):
    query = None
    for word in words:
        part = SearchQuery(word, config="english")
        query = part if query is None else query | part
    vector = SearchVector("section", weight="A", config="english") + SearchVector("text", weight="B", config="english")
    found = rows.annotate(_doc=vector).filter(_doc=query).annotate(_rank=SearchRank(vector, query, normalization=1))
    return list(found.order_by("-_rank", "id").values_list("id", flat=True)[:limit])


def _by_meaning(rows, question, limit):
    """{chunk id: similarity}, best first."""
    vector = embeddings.embed([question], query=True, timeout=6)[0]
    if index.vector_column():
        ids = list(rows.filter(embedding_model=embeddings.MODEL).values_list("id", flat=True))
        if not ids:
            return {}
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, 1 - (embedding_vec <=> %s::vector) FROM knowledge_chunks "
                           "WHERE id = ANY(%s) AND embedding_vec IS NOT NULL ORDER BY embedding_vec <=> %s::vector LIMIT %s",
                           [str(vector), ids, str(vector), limit])
            return {row[0]: float(row[1]) for row in cursor.fetchall()}
    import numpy
    pairs = list(rows.filter(embedding_model=embeddings.MODEL).exclude(embedding=None).values_list("id", "embedding"))
    if not pairs:
        return {}
    scores = numpy.array([p[1] for p in pairs], dtype="float32") @ numpy.array(vector, dtype="float32")
    best = numpy.argsort(-scores)[:limit]
    return {pairs[i][0]: float(scores[i]) for i in best}


def search(question, user, limit=5):
    """Best sections this person may read. [] = the documents do not cover the question."""
    rows, words = _allowed_rows(user), terms(question)
    by_words = _by_words(rows, words, 20) if words else []
    similar = {}
    with router.public_text(str(question)):      # only the question itself leaves, and only without personal data in it
        if embeddings.allowed_for_question():
            try:
                similar = {k: v for k, v in _by_meaning(rows, str(question)[:1000], 20).items() if v >= MIN_SIMILARITY}
            except Exception as exc:
                logger.warning("[rag] meaning search skipped: %s", type(exc).__name__)
    # reciprocal rank: a section found by both searches comes first
    score = {}
    for ranked in (by_words, list(similar)):
        for place, chunk_id in enumerate(ranked):
            score[chunk_id] = score.get(chunk_id, 0) + 1 / (60 + place)
    chunks = {c.id: c for c in rows.filter(id__in=score).select_related("document").defer("embedding")}
    stems, hits = {_stem(w) for w in words}, []
    for chunk_id in score:
        chunk = chunks.get(chunk_id)
        if chunk is None:
            continue
        said = {_stem(w) for w in re.findall(r"[a-z][a-z0-9-]+", f"{chunk.document.title} {chunk.section} {chunk.text}".lower())}
        named = {_stem(w) for w in re.findall(r"[a-z][a-z0-9-]+", chunk.section.lower()) if w not in _STOP}
        coverage = len(stems & said) / len(stems) if stems else 0.0
        hits.append((score[chunk_id] + 0.02 * coverage + 0.02 * (len(stems & named) / len(named) if named else 0), Hit(
            chunk.id, chunk.document.title, chunk.section, chunk.text, chunk.access_level,
            f"{(chunk.document.indexed_at or chunk.document.uploaded_at):%Y-%m-%d}", coverage, similar.get(chunk_id, 0.0))))
    hits.sort(key=lambda pair: -pair[0])
    # one shared word is not an answer: half of the question's words, or a close meaning
    return [hit for _, hit in hits if hit.coverage >= 0.5 or hit.similarity >= MIN_SIMILARITY][:limit]
