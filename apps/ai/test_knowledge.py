# PATH: apps/ai/test_knowledge.py
import io
import os
import zipfile
from unittest import mock

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.ai.models import KnowledgeChunk, KnowledgeDocument
from apps.ai.multi_agent import reply_cache
from apps.ai.rag import embeddings, extract, index
from apps.ai.rag.search import search
from apps.ai.testing import AssistantTestCase, client_for

URL = "/api/v1/chat/admin/knowledge/"


def _upload(user, name, content, **data):
    return client_for(user).post(URL, {"file": SimpleUploadedFile(name, content), **data}, format="multipart")


class KnowledgeTests(AssistantTestCase):
    def test_each_role_finds_only_its_documents(self):
        f = self.f
        secret, member = "refund limits finance lead", "early access winter collection"
        self.assertFalse([h for u in (None, f.alice, f.limited, f.moderator) for h in search(secret, u) if h.access_level == "admin"])
        self.assertTrue([h for h in search(secret, f.admin) if h.access_level == "admin"])
        self.assertFalse([h for h in search(member, None) if h.access_level != "public"])
        self.assertTrue([h for h in search(member, f.alice) if h.access_level == "customer"])

    def test_search_endpoint_uses_the_login(self):
        url = "/api/v1/chat/knowledge/search/?q=refund limits finance lead&access_level=admin&role=admin"
        self.assertNotIn("BLUE-HERON", client_for().get(url).content.decode())
        self.assertNotIn("BLUE-HERON", client_for(self.f.alice).get(url).content.decode())
        self.assertIn("BLUE-HERON", client_for(self.f.admin).get(url).content.decode())

    def test_only_admins_with_the_store_scope_manage_documents(self):
        for user, code in ((None, 401), (self.f.alice, 403), (self.f.limited, 403)):
            self.assertEqual(client_for(user).get(URL).status_code, code)
            self.assertEqual(_upload(user, "x.txt", b"text").status_code, code)

    def test_upload_new_version_and_delete(self):
        first = _upload(self.f.admin, "gift.txt", b"Gift wrapping costs Rs 150 per order.", title="Gift wrapping")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.data["access_level"], "admin", "without a choice a document stays internal")
        pk = first.data["id"]
        self.assertFalse(search("gift wrapping", None))
        client_for(self.f.admin).patch(f"{URL}{pk}/", {"access_level": "public"}, format="json")
        self.assertIn("150", search("gift wrapping", None)[0].text)
        again = _upload(self.f.admin, "gift2.txt", b"Gift wrapping costs Rs 200 per order.", title="gift wrapping")
        self.assertEqual((again.data["id"], again.data["version"], again.data["access_level"]), (pk, 2, "public"))
        found = search("gift wrapping", None)
        self.assertTrue(found and all("150" not in h.text for h in found))
        client_for(self.f.admin).patch(f"{URL}{pk}/", {"is_active": False}, format="json")
        self.assertFalse(search("gift wrapping", None))
        self.assertEqual(client_for(self.f.admin).delete(f"{URL}{pk}/").status_code, 204)
        self.assertFalse(KnowledgeChunk.objects.filter(document_id=pk).exists())

    def test_unreadable_files(self):
        for name, content in (("a.exe", b"MZ"), ("a.pdf", b"not a pdf"), ("a.docx", b"not a zip"), ("empty.txt", b"  ")):
            with self.subTest(name=name):
                self.assertEqual(_upload(self.f.admin, name, content).status_code, 400)
        self.assertEqual(client_for(self.f.admin).post(URL, {"title": "x"}).status_code, 400)

    def test_docx(self):
        w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        xml = (f'<w:document {w}><w:body><w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Care</w:t></w:r></w:p>'
               '<w:p><w:r><w:t>Wash in cold water with similar colours.</w:t></w:r></w:p></w:body></w:document>')
        file = io.BytesIO()
        with zipfile.ZipFile(file, "w") as archive:
            archive.writestr("word/document.xml", xml)
        self.assertIn(("Care", "Wash in cold water with similar colours."), index.split(extract.text_of("care.docx", file.getvalue())))

    def test_prompts_and_credentials_are_never_indexed(self):
        sections = index.split("# Guide\nintro\n# 6. System prompts\nYou are X\n## sub\nsecret\n# 7. Tools\nfine")
        self.assertEqual([t for _, t in sections], ["intro", "fine"])

    def test_nothing_changed_means_no_work(self):
        text = "# A\none\n# B\ntwo"
        row, result = index.save_text("Same", text, "public")
        self.assertEqual((result, index.save_text("Same", text, "public")[1]), ("indexed", "unchanged"))
        self.assertEqual(KnowledgeDocument.objects.get(title="Same").version, 1)


def _fake_embed(texts, query, timeout=20):
    """The word "umbrella" and its description point the same way."""
    out = []
    for text in texts:
        vector = [0.0] * embeddings.SIZE
        vector[0 if any(w in text.lower() for w in ("umbrella", "rain protection")) else 1] = 1.0
        out.append(vector)
    return out


class MeaningSearchTests(AssistantTestCase):
    def setUp(self):
        super().setUp()
        for patch in (mock.patch.dict(os.environ, {"GEMINI_API_KEYS": "x"}),
                      mock.patch.object(embeddings, "embed", side_effect=_fake_embed)):
            self.embed = patch.start()
            self.addCleanup(patch.stop)
        index.save_text("Weather gear", "# Umbrella\nAn umbrella keeps you dry.", "public")

    def test_with_pgvector(self):
        if not index.vector_column():
            self.skipTest("pgvector is not installed on this server")
        self.assertEqual(search("rain protection", None)[0].section, "Umbrella")

    def test_without_pgvector(self):
        cache.set("ai:pgvector", False)
        self.assertEqual(search("rain protection", None)[0].section, "Umbrella")

    def test_internal_text_is_not_sent_to_the_embedding_service(self):
        self.embed.reset_mock()
        row, _ = index.save_text("Internal gear", "# Umbrella budget\nThe umbrella budget is 5.", "admin")
        self.embed.assert_not_called()
        self.assertFalse(row.chunks.exclude(embedding=None).exists())

    def test_service_down(self):
        self.embed.side_effect = RuntimeError("down")
        self.assertEqual(search("umbrella", None)[0].section, "Umbrella")


class PolicyCacheTests(AssistantTestCase):
    def test_a_changed_document_changes_the_answer(self):
        question = "What is your return policy?"
        chat = self.chat("guest")
        self.assertIn("7 days", chat.say(question))
        calls = len(self.simulated.calls)
        self.assertIn("7 days", self.chat("guest").say(question))
        self.assertEqual(len(self.simulated.calls), calls, "second answer must come from the cache")
        row = KnowledgeDocument.objects.get(title="Store Policies and FAQ")
        index.save_text(row.title, row.content.replace("within 7 days", "within 14 days"), "public")
        self.assertIn("14 days", self.chat("guest").say(question))

    def test_roles_do_not_share_entries(self):
        question = "early access winter collection policy"
        self.assertIn("two days", self.chat("alice").say(question))
        self.assertNotIn("two days", self.chat("guest").say(question))

    def test_what_is_never_cached(self):
        for text in ("where is my order", "return policy for ORD-2026-90001", "refund to 03011111111", "is it returnable"):
            self.assertFalse(reply_cache.usable(text), text)
        self.assertTrue(reply_cache.usable("What are the delivery charges?"))

    def test_prices_are_read_live(self):
        from apps.products.models import Product
        self.assertIn("2400", self.chat("guest").say("do you have Rose Mist"))
        Product.objects.filter(pk=self.f.rose.pk).update(price=2999)
        self.assertIn("2999", self.chat("guest").say("do you have Rose Mist"))
