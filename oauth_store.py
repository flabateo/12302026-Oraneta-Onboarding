import json
from redis.asyncio import Redis
from config import REDIS_URL

redis_client = Redis.from_url(
    REDIS_URL,
    decode_responses=True,
    socket_connect_timeout=5,
    socket_timeout=5
)

STATE_TTL = 900
KEY_PREFIX = "oraneta:v2:oauth:"


async def save_context(state, context):
    return bool(
        await redis_client.set(
            KEY_PREFIX + state,
            json.dumps(context),
            nx=True,
            ex=STATE_TTL
        )
    )


async def consume_state_context(state):
    key = KEY_PREFIX + state

    async with redis_client.pipeline(transaction=True) as pipe:
        pipe.get(key)
        pipe.delete(key)
        raw, _ = await pipe.execute()

    return json.loads(raw) if raw else None