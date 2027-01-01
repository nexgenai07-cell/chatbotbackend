# PATH: apps/ai/pgvector_setup.py
from django.db import connection


def create_column():
    """Raises DatabaseError when the extension can not be installed."""
    with connection.cursor() as cursor:
        cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cursor.execute("ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding_vec vector(768)")
        cursor.execute("CREATE INDEX IF NOT EXISTS knowledge_chunks_vec_idx ON knowledge_chunks "
                       "USING hnsw (embedding_vec vector_cosine_ops)")
