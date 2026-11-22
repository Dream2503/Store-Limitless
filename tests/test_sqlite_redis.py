"""Tests for the Android SQLite-backed Redis compatibility adapter."""

from __future__ import annotations

from tempfile import TemporaryDirectory
from pathlib import Path
from time import time
import unittest

from backend.database.sqlite_redis import SQLiteRedisClient


class SQLiteRedisClientTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the Redis command subset used by StoreLimitless."""

    async def asyncSetUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.client = SQLiteRedisClient(Path(self.directory.name) / "state.sqlite3")
        await self.client.initialize()

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        self.directory.cleanup()

    async def test_string_commands_and_expiration(self) -> None:
        self.assertEqual(await self.client.set("name", "first", ex=60, nx=True), "OK")
        self.assertIsNone(await self.client.set("name", "second", nx=True))
        self.assertEqual(await self.client.get("name"), "first")
        self.assertEqual(await self.client.exists("name"), 1)
        self.assertTrue(await self.client.expire("name", 60))
        self.assertEqual(await self.client.incr("counter"), 1)
        self.assertEqual(await self.client.incr("counter", 2), 3)
        self.assertEqual(await self.client.get("counter"), "3")
        self.assertEqual(await self.client.delete("name", "counter"), 2)
        self.assertEqual(await self.client.exists("name", "counter"), 0)

    async def test_hash_commands(self) -> None:
        self.assertEqual(
            await self.client.hset("progress", mapping={"name": "movie", "transfer": 5}),
            2,
        )
        self.assertEqual(await self.client.hset("progress", "transfer", 10), 0)
        self.assertEqual(await self.client.hset("progress", "total", 20), 1)
        self.assertEqual(
            await self.client.hgetall("progress"),
            {"name": "movie", "transfer": "10", "total": "20"},
        )
        self.assertEqual(await self.client.hget("progress", "name"), "movie")
        self.assertTrue(await self.client.hexists("progress", "total"))
        self.assertEqual(await self.client.hdel("progress", "name", "total"), 2)
        self.assertEqual(await self.client.hgetall("progress"), {"transfer": "10"})

    async def test_set_commands(self) -> None:
        self.assertEqual(await self.client.sadd("jobs", "a", "b", "a"), 2)
        self.assertEqual(await self.client.smembers("jobs"), {"a", "b"})
        self.assertEqual(await self.client.srem("jobs", "a"), 1)
        self.assertEqual(await self.client.smembers("jobs"), {"b"})

    async def test_sorted_set_commands(self) -> None:
        self.assertEqual(await self.client.zadd("queue", {"second": 2, "first": 1}), 2)
        self.assertEqual(await self.client.zadd("queue", {"first": 3}), 0)
        self.assertEqual(await self.client.zrange("queue", 0, -1), ["second", "first"])
        self.assertEqual(await self.client.zscore("queue", "first"), 3.0)
        self.assertEqual(await self.client.zcard("queue"), 2)
        self.assertEqual(await self.client.zremrangebyscore("queue", "-inf", 2), 1)
        self.assertEqual(await self.client.zrange("queue", 0, -1), ["first"])
        self.assertEqual(await self.client.zrem("queue", "first"), 1)
        self.assertEqual(await self.client.zcard("queue"), 0)

    async def test_ingestion_queue_scripts_are_atomic_and_compatible(self) -> None:
        queue_key = "ingestion:upload:queue"
        sequence_key = "ingestion:upload:sequence"
        active_key = "ingestion:upload:active"
        ticket_id = "ticket-one"
        ticket_key = f"ingestion:upload:ticket:{ticket_id}"

        sequence = await self.client.eval(
            "-- storelimitless-ingestion-enqueue",
            3,
            queue_key,
            sequence_key,
            ticket_key,
            ticket_id,
            300,
        )
        self.assertEqual(sequence, 1)
        self.assertEqual(await self.client.zrange(queue_key, 0, -1), [ticket_id])

        now_ms = int(time() * 1000)
        claimed = await self.client.eval(
            "-- storelimitless-ingestion-claim",
            3,
            queue_key,
            active_key,
            ticket_key,
            ticket_id,
            now_ms,
            1,
            "ingestion:upload:ticket:",
            120_000,
        )
        self.assertEqual(claimed, 1)
        self.assertEqual(await self.client.zcard(queue_key), 0)
        self.assertEqual(await self.client.zcard(active_key), 1)

        renewed = await self.client.eval(
            "-- storelimitless-ingestion-renew-lease",
            1,
            active_key,
            ticket_id,
            now_ms + 1_000,
            120_000,
        )
        self.assertEqual(renewed, 1)

        released = await self.client.eval(
            "-- storelimitless-ingestion-release-lease",
            1,
            active_key,
            ticket_id,
        )
        self.assertEqual(released, 1)
        self.assertEqual(await self.client.zcard(active_key), 0)

    async def test_queue_claims_expired_tickets_and_honors_fifo(self) -> None:
        for ticket_id in ("first", "second"):
            await self.client.eval(
                "-- storelimitless-ingestion-enqueue",
                3,
                "queue",
                "sequence",
                f"ticket:{ticket_id}",
                ticket_id,
                300,
            )

        first = await self.client.eval(
            "-- storelimitless-ingestion-claim",
            3,
            "queue",
            "active",
            "ticket:first",
            "first",
            int(time() * 1000),
            1,
            "ticket:",
            120_000,
        )
        second_while_busy = await self.client.eval(
            "-- storelimitless-ingestion-claim",
            3,
            "queue",
            "active",
            "ticket:second",
            "second",
            int(time() * 1000),
            1,
            "ticket:",
            120_000,
        )
        self.assertEqual(first, 1)
        self.assertEqual(second_while_busy, 0)

        await self.client.eval("-- storelimitless-ingestion-release-lease", 1, "active", "first")
        second_after_release = await self.client.eval(
            "-- storelimitless-ingestion-claim",
            3,
            "queue",
            "active",
            "ticket:second",
            "second",
            int(time() * 1000),
            1,
            "ticket:",
            120_000,
        )
        self.assertEqual(second_after_release, 1)


if __name__ == "__main__":
    unittest.main()
