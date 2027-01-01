# PATH: apps/ai/management/commands/enable_pgvector.py
"""python manage.py enable_pgvector   (only needed when pgvector was installed after migration 0008 had run)"""
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction

from apps.ai.models import KnowledgeDocument
from apps.ai.pgvector_setup import create_column
from apps.ai.rag import index


class Command(BaseCommand):
    help = "Switches the document search to the pgvector extension."

    def handle(self, *args, **options):
        try:
            with transaction.atomic():
                create_column()
        except DatabaseError as exc:
            raise CommandError(f"pgvector is not available on this database: {str(exc).splitlines()[0]}\n"
                               "The search keeps working without it.")
        cache.delete("ai:pgvector")
        for row in KnowledgeDocument.objects.all():
            index._fill_vectors(row)
        self.stdout.write("pgvector is on.")
