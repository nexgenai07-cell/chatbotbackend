# PATH: apps/ai/consumers.py

import json
import logging  # NEW — server-side error logging ke liye
import time
import asyncio
import base64
import mimetypes
import re
from urllib.parse import parse_qs
from decimal import Decimal   # NEW — FIX: Decimal→JSON-safe conversion ke liye
from channels.generic.websocket import AsyncWebsocketConsumer
from asgiref.sync import sync_to_async
from django.core.cache import cache   # NEW — FIX: idle-nudge flag ko reconnects ke across persist karne ke liye

from apps.ai.multi_agent import old_agent, turn as chat_turn
from apps.ai.multi_agent.pipeline import respond
from apps.ai.multi_agent.chat_cart import guest_cart_key
from apps.ai import admin_auth, authz, client_ip
from apps.ai.models import ChatSession
from apps.ai.chat_turns import ChatTurnMixin, FRIENDLY_ERROR_MESSAGE
from apps.ai.ws_auth import extract_token_from_scope, get_user_from_token
from apps.ai.suggestions import get_initial_suggestions
from apps.stores.models import Store


def _json_safe(obj):
    """NEW — CRITICAL FIX: ChatMessage.metadata (Postgres JSONField) mein
    save karte waqt "Object of type Decimal is not JSON serializable"
    crash aata tha — kyunke Product model se seedha aane wali price/
    original_price jaisi fields Decimal type hoti hain, aur koi bhi tool
    (search/cart/trending/compare, ab ya future mein) inhe bina float()
    kiye wapis kar sakta hai. Ye poora crash silently pura AI response hi
    girva deta tha — customer ko sahi jawab ki jagah generic "kuch masla
    hua" error milta tha, chahe AI ne jawab sahi bana liya ho. Ab save
    karne se THEEK PEHLE, poore metadata dict/list ko recursively scan
    karke har Decimal ko float mein convert karte hain — chahe wo kisi
    bhi tool se, kisi bhi depth par kyun na aaya ho."""
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    return obj

IDLE_THRESHOLD_SECONDS = 30
IDLE_NUDGE_TTL_SECONDS = 60 * 60 * 6   # 6 ghante, ek poori chat session ke liye kaafi

logger = logging.getLogger(__name__)



def _idle_nudge_cache_key(session_key: str) -> str:   # NEW
    return f"chat_idle_nudge_sent:{session_key}"


class ChatConsumer(ChatTurnMixin, AsyncWebsocketConsumer):

    async def connect(self):
        self.session_key = self.scope['url_route']['kwargs']['session_key']

        self.token = extract_token_from_scope(self.scope)
        refused = await self.refusal_code()
        if refused:
            # accept() first: a socket refused during the handshake reaches the browser as 1006, without the reason
            await self.accept()
            await self.close(code=refused)
            return

        self.client_ip = client_ip.from_scope(self.scope)
        # guest ki cart ID: ws/...?cart_session=<X-Cart-Session>
        query = parse_qs(self.scope.get('query_string', b'').decode())
        value = (query.get('cart_session') or [''])[0]
        self.cart_session = value if re.fullmatch(r'[\w-]{8,128}', value) else ''

        self.room_group_name = f"chat_{self.session_key}"
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        self.init_turns()
        await self.accept()

        session_user = await self.get_session_user()
        initial_suggestions = await sync_to_async(get_initial_suggestions)(session_user)

        await self.send(text_data=json.dumps({
            "type": "connected",
            "message": "WebSocket connected successfully",
            "session_key": self.session_key,
            "suggestions": initial_suggestions,
        }, ensure_ascii=False))

        # NEW — Requirement 10: idle-detection state + background watcher.
        # last_activity resets har naye client message pe; idle_already_sent
        # bhi tab reset hota hai — taake "ek idle period mein sirf ek baar"
        # ka rule follow ho, lekin agli baar phir se idle hone par dobara fire ho sake.
        self.last_activity = time.monotonic()
        # NEW — FIX: pehle idle_already_sent sirf is CONNECTION ke andar
        # track hota tha (hamesha False se start) — is liye agar WebSocket
        # kisi bhi wajah se reconnect ho jaye (network blip, Railway proxy
        # timeout, frontend tab-switch/re-render), naya ChatConsumer
        # instance banta tha aur idle-nudge DOBARA fire ho jata tha — isi
        # se customer ko "kuch dhundne mein madad chahiye" wala msg
        # baar-baar milta tha. Ab Redis mein session_key ke against
        # persist karte hain — taake ye poori chat session mein SIRF EK
        # BAAR aaye, chahe WebSocket beech mein kitni bhi baar reconnect ho.
        self.idle_already_sent = bool(await sync_to_async(cache.get)(_idle_nudge_cache_key(self.session_key)))
        self.page_context = None  # frontend agar "page_context" bheje to yahan store hoga
        self.idle_task = asyncio.create_task(self._idle_watcher())

    async def disconnect(self, close_code):
        if hasattr(self, 'room_group_name'):
            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)
        # NEW — background task ko band karna zaroori hai, warna connection
        # band hone ke baad bhi ye chalta rahega
        if hasattr(self, 'idle_task'):
            self.idle_task.cancel()

    @sync_to_async
    def refusal_code(self):
        """None = allowed. 4404 deleted, 4401 login needed, 4403 someone else's chat."""
        session = ChatSession.objects.select_related('user').filter(session_key=self.session_key).first()
        if session is None:
            return None                # a new guest chat
        # an admin chat never opens on the customer socket
        if session.is_deleted or session.channel == "admin":
            return 4404
        result = admin_auth.check(session, get_user_from_token(self.token), "customer websocket")
        return {admin_auth.OK: None, admin_auth.LOGIN_REQUIRED: 4401}.get(result, 4403)

    @sync_to_async
    def get_session_user(self):
        session = ChatSession.objects.select_related('user').filter(session_key=self.session_key).first()
        return session.user if session else None

    async def _idle_watcher(self):
        """
        FIX: Ye sirf ek dafa chalta hai — connect hone ke baad agar customer
        30 second tak kuch na kahe to ek proactive message bhejta hai, phir
        khud ko hamesha ke liye band kar leta hai (return). Pehle ye har
        naye message ke baad dobara reset ho kar chalta rehta tha, isliye
        beech conversation mein bhi baar-baar ye nudge aa jata tha — ab
        customer ka pehla message aate hi receive() ise cancel kar deta hai,
        aur agar wo pehle hi fire ho chuka ho to loop khud return kar chuka hota hai.
        """
        try:
            while True:
                await asyncio.sleep(1)
                elapsed = time.monotonic() - self.last_activity
                if elapsed >= IDLE_THRESHOLD_SECONDS and not self.idle_already_sent:
                    await self._send_proactive_message()
                    self.idle_already_sent = True
                    return  # NEW — sirf ek baar bhejna hai, phir loop khatam
        except asyncio.CancelledError:
            pass

    async def _send_proactive_message(self):
        if self.page_context:
            message = f"Kuch aur dhoondna hai {self.page_context} ke ilawa?"
        else:
            message = "Kuch dhoondne mein madad chahiye?"

        # NEW — FIX: Redis mein hamesha ke liye (session ki TTL tak) mark
        # kar dete hain ke is session ke liye idle-nudge bheja ja chuka
        # hai — taake reconnect hone pe bhi dobara na chale (upar connect()
        # mein iska check dekhein).
        await sync_to_async(cache.set)(
            _idle_nudge_cache_key(self.session_key), True, timeout=IDLE_NUDGE_TTL_SECONDS
        )

        await self.send(text_data=json.dumps({
            "type": "message",
            "sender": "ai",
            "message": message,
            "proactive": True,
            "metadata": None,
            "suggestions": ["Find a product", "Talk to support"],
        }, ensure_ascii=False))

    async def receive(self, text_data):
        # customer ne kuch bhej diya: idle nudge dobara nahi
        if hasattr(self, 'idle_task') and not self.idle_task.done():
            self.idle_task.cancel()
        try:
            page_context = json.loads(text_data).get('page_context')
        except (json.JSONDecodeError, TypeError, AttributeError):
            page_context = None
        if page_context:
            self.page_context = page_context
        await self.handle_frame(text_data)   # message / edit / regenerate / stop (chat_turns.py)

    async def still_allowed(self):
        refused = await self.refusal_code()   # again on every message: logout, block or delete takes effect now
        if not refused:
            return True
        await self.close(code=refused)
        return False

    def streams(self, data):
        return True

    async def send_failure(self, mode, stream):
        await self.send_json({"type": "error", "message": FRIENDLY_ERROR_MESSAGE})

    def load_session(self):
        session, _ = ChatSession.objects.get_or_create(
            session_key=self.session_key,
            defaults={'store': Store.objects.first(), 'channel': 'customer'},
        )
        return session

    def generate(self, turn):
        """(text, metadata, suggestions). Message save chat_turns.py karta hai."""
        user = turn.session.user

        attachment_image = None
        if turn.file_id:
            from apps.ai.models import ChatUpload
            upload = ChatUpload.objects.filter(id=turn.file_id, uploaded_by_id=turn.session.user_id).first()
            if upload:
                # URL ke bajaye asal bytes agent ko dete hain (local disk ya S3 dono)
                try:
                    with upload.file.open('rb') as f:
                        image_bytes = f.read()
                    mime_type = mimetypes.guess_type(upload.file.name)[0] or 'image/jpeg'
                    attachment_image = {
                        'base64': base64.b64encode(image_bytes).decode('utf-8'),
                        'mime_type': mime_type,
                    }
                except Exception:
                    logger.exception("Failed to read chat attachment file_id=%s", turn.file_id)

        # guardrails -> cache -> naye agents -> purana agent (fallback), sab ka trace
        authz.channel.set("customer")   # an admin login gets no admin powers in the shop chat
        guest_cart_key.set(getattr(self, 'cart_session', ''))
        chat_turn.start(getattr(self, 'client_ip', ''))
        output, products, suggestions = respond(
            turn.text,
            fallback=lambda: old_agent.reply_without_old(turn.text, user, attachment_image, self.session_key),
            chat_history=turn.history,
            user=user,
            image=attachment_image,
            session_key=self.session_key,
            use_cache=turn.mode == "message",   # retry / edit par cached jawab nahi
        )

        if isinstance(output, list):
            output = " ".join(
                block.get("text", "") if isinstance(block, dict) else str(block)
                for block in output
            ).strip()

        products = _json_safe(products)   # Decimal -> float (JSONField)
        return output, chat_turn.metadata({"products": products} if products else None), suggestions