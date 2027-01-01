# PATH: core/resilience.py
"""
Redis can be down, slow, or refuse commands ("max requests limit exceeded" on a hosted plan). That must never stop the
shop: before this file one refused command turned chat start, dashboard and live updates into errors.

SafeRedisCache        Django cache. When Redis fails, this process keeps its own copy in memory until Redis is back.
SafeChannelLayer      Channels layer on Redis pub/sub. When Redis fails, messages are still delivered inside this process.
                      Pub/sub also needs far fewer commands: the previous layer asked Redis for news every few seconds,
                      also with nobody online.
With one server process nothing is lost during an outage. With several, they do not see each other's messages until
Redis is back.
"""
import asyncio
import logging
import time

import redis
from channels_redis.pubsub import RedisPubSubChannelLayer, RedisPubSubLoopLayer
from django.core.cache.backends.locmem import LocMemCache
from django.core.cache.backends.redis import RedisCache

logger = logging.getLogger("core.resilience")

PAUSE_SECONDS = 30          # after a failure Redis is left alone this long
ERRORS = (redis.exceptions.RedisError, OSError, asyncio.TimeoutError)


class _Breaker:
    """Remembers that Redis just failed, so that not every request waits for the same error. Logs once per pause."""

    def __init__(self, name):
        self.name, self.until, self.failing = name, 0.0, False

    def open(self):
        return time.monotonic() < self.until

    def failed(self, exc):
        if not self.open():
            logger.error("Redis is not usable for the %s (%s: %s). Working from memory, next try in %s seconds.",
                         self.name, type(exc).__name__, str(exc)[:160], PAUSE_SECONDS)
        self.failing, self.until = True, time.monotonic() + PAUSE_SECONDS

    def worked(self):
        if self.failing:
            self.failing = False
            logger.warning("Redis works again for the %s.", self.name)


cache_breaker, layer_breaker = _Breaker("cache"), _Breaker("live messages")


def _guarded(name):
    def method(self, *args, **kwargs):
        if not cache_breaker.open():
            try:
                result = getattr(RedisCache, name)(self, *args, **kwargs)
                cache_breaker.worked()
                return result
            except ERRORS as exc:
                cache_breaker.failed(exc)
        return getattr(self._memory, name)(*args, **kwargs)
    method.__name__ = name
    return method


class SafeRedisCache(RedisCache):
    def __init__(self, server, params):
        super().__init__(server, params)
        self._memory = LocMemCache("redis-outage", {})

    # get_many / incr / delete_many of the parent talk to Redis directly, so each one is guarded.
    # ValueError (incr on a missing key) is an answer, not a failure, and passes through.
    add, get, set, touch, delete = (_guarded(n) for n in ("add", "get", "set", "touch", "delete"))
    get_many, set_many, delete_many = (_guarded(n) for n in ("get_many", "set_many", "delete_many"))
    has_key, incr, clear = (_guarded(n) for n in ("has_key", "incr", "clear"))


class _SafeLoopLayer(RedisPubSubLoopLayer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for shard in self._shards:
            shard.missing = set()          # subscriptions Redis refused, tried again later
            shard.retry = None

    async def _try(self, shard, work):
        if layer_breaker.open():
            return False
        try:
            await work()
            layer_breaker.worked()
            return True
        except ERRORS as exc:
            layer_breaker.failed(exc)
            return False

    async def _subscribe(self, name):
        shard = self._get_shard(name)
        if not await self._try(shard, lambda: shard.subscribe(name)):
            shard.missing.add(name)
            if shard.retry is None or shard.retry.done():
                shard.retry = asyncio.ensure_future(self._resubscribe(shard))

    async def _resubscribe(self, shard):
        while shard.missing:
            await asyncio.sleep(PAUSE_SECONDS + 1)
            for name in list(shard.missing):
                if name not in self.channels and name not in self.groups:
                    shard.missing.discard(name)
                elif await self._try(shard, lambda name=name: shard.subscribe(name)):
                    shard.missing.discard(name)
                else:
                    break

    async def _unsubscribe(self, name):
        shard = self._get_shard(name)
        shard.missing.discard(name)
        if not await self._try(shard, lambda: shard.unsubscribe(name)):
            shard._subscribed_to.discard(name)

    async def _publish(self, name, message):
        data = self.channel_layer.serialize(message)
        shard = self._get_shard(name)
        if not await self._try(shard, lambda: shard.publish(name, data)):
            self.channel_layer.deliver_here(name, data)

    # ---- the public methods, same behaviour as the parent, only through the guarded calls above
    async def _subscribe_to_channel(self, channel):
        self.channels[channel] = asyncio.Queue()
        await self._subscribe(channel)

    async def send(self, channel, message):
        await self._publish(channel, message)

    async def group_send(self, group, message):
        await self._publish(self._get_group_channel_name(group), message)

    async def receive(self, channel):
        if channel not in self.channels:
            await self._subscribe_to_channel(channel)
        try:
            message = await self.channels[channel].get()
        except (asyncio.CancelledError, asyncio.TimeoutError, GeneratorExit):
            if self.channels.pop(channel, None) is not None:
                await self._unsubscribe(channel)
            raise
        return self.channel_layer.deserialize(message)

    async def group_add(self, group, channel):
        if channel not in self.channels:
            raise RuntimeError("group_add() works only for channels of this process.")
        name = self._get_group_channel_name(group)
        self.groups.setdefault(name, set()).add(channel)
        await self._subscribe(name)

    async def group_discard(self, group, channel):
        name = self._get_group_channel_name(group)
        members = self.groups.get(name, set())
        members.discard(channel)
        if name in self.groups and not members:
            del self.groups[name]
            await self._unsubscribe(name)


class SafeChannelLayer(RedisPubSubChannelLayer):
    def _get_layer(self):
        loop = asyncio.get_running_loop()
        if loop not in self._layers:
            from channels_redis.utils import _wrap_close
            self._layers[loop] = _SafeLoopLayer(*self._args, **self._kwargs, channel_layer=self)
            _wrap_close(self, loop)
        return self._layers[loop]

    def deliver_here(self, name, data):
        """Redis did not take the message: hand it to the sockets of this process (they may live in another loop)."""
        for loop, layer in list(self._layers.items()):
            if not loop.is_closed() and (name in layer.channels or name in layer.groups):
                loop.call_soon_threadsafe(layer._shards[0]._receive_message, {"channel": name, "data": data})
