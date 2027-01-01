# PATH: apps/ai/management/commands/sync_knowledge.py
"""
python manage.py sync_knowledge                 # every file in backend/knowledge/{public,customer,admin}/
python manage.py sync_knowledge --file policy.pdf --title "Return policy" --access public [--pages 37-39]
python manage.py sync_knowledge --reindex       # build all sections again (after changing the embedding key or model)

The folder decides who may read a document. Unchanged documents are skipped. A document that was deleted on the admin page comes back while its file is still here.
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.ai.models import ACCESS_CHOICES, KnowledgeDocument
from apps.ai.rag import extract, index

LEVELS = [value for value, _ in ACCESS_CHOICES]


class Command(BaseCommand):
    help = "Loads the documents the assistant answers from."

    def add_arguments(self, parser):
        parser.add_argument("--file")
        parser.add_argument("--title")
        parser.add_argument("--access", choices=LEVELS, default="admin")
        parser.add_argument("--pages", help="PDF only, like 37-39")
        parser.add_argument("--reindex", action="store_true")

    def _load(self, path, title, level, pages=(None, None)):
        try:
            text = extract.text_of(path.name, path.read_bytes(), *pages)
            row, result = index.save_text(title, text, level, path.name)
        except ValueError as exc:
            raise CommandError(f"{path.name}: {exc}")
        self.stdout.write(f"{result:<10} {level:<9} {row.chunk_count:>4} sections  {title}")

    def handle(self, *args, **options):
        if options["reindex"]:
            for row in KnowledgeDocument.objects.all():
                index.index_document(row, force=True)
                row.refresh_from_db()
                self.stdout.write(f"re-indexed {row.chunk_count:>4} sections  {row.title}  {row.index_error}")
            return
        if options["file"]:
            path = Path(options["file"])
            if not path.is_file():
                raise CommandError("File not found.")
            pages = (None, None)
            if options["pages"]:
                try:
                    first, _, last = options["pages"].partition("-")
                    pages = (int(first), int(last or first))
                except ValueError:
                    raise CommandError("Write --pages like 37-39")
            self._load(path, options["title"] or path.stem.replace("-", " "), options["access"], pages)
            return
        folder = Path(settings.BASE_DIR) / "knowledge"
        for level in LEVELS:
            for path in sorted((folder / level).glob("*")):
                if path.suffix.lower().lstrip(".") in extract.TYPES:
                    title = path.stem.replace("-", " ").replace("_", " ")
                    if path.suffix == ".md":       # "# Title" on the first line wins
                        first = path.read_text(encoding="utf-8").lstrip().split("\n", 1)[0]
                        title = first.lstrip("# ").strip() if first.startswith("# ") else title
                    self._load(path, title, level)
