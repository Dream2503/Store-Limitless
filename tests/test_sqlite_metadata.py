"""Exercise the real Android SQLite Redis adapter, never the user's database."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.database.sqlite_redis import SQLiteRedisClient


class SQLiteMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "test.sqlite3"
        self.db = SQLiteRedisClient(self.path)
        self.addAsyncCleanup(self.db.aclose)
        await self.db.initialize()

    async def test_string_conditions_and_deletion(self):
        self.assertIsNone(await self.db.get("missing"))
        self.assertIsNone(await self.db.set("x", "first", xx=True))
        self.assertEqual(await self.db.set("x", "first", nx=True), "OK")
        self.assertIsNone(await self.db.set("x", "second", nx=True))
        self.assertEqual(await self.db.get("x"), "first")
        self.assertEqual(await self.db.set("x", "second", xx=True), "OK")
        self.assertEqual(await self.db.exists("x", "missing"), 1)
        self.assertEqual(await self.db.delete("x", "missing"), 1)
        self.assertIsNone(await self.db.get("x"))

    async def test_expiration_and_reuse(self):
        with patch("backend.database.sqlite_redis.time", return_value=100) as clock:
            await self.db.set("lease", "owner", ex=10)
            clock.return_value = 109
            self.assertEqual(await self.db.get("lease"), "owner")
            clock.return_value = 111
            self.assertIsNone(await self.db.get("lease"))
            self.assertEqual(await self.db.set("lease", "next", nx=True), "OK")
            self.assertTrue(await self.db.expire("lease", 1))
            clock.return_value = 113
            self.assertEqual(await self.db.exists("lease"), 0)

    async def test_concurrent_counters_are_atomic(self):
        results = await asyncio.wait_for(asyncio.gather(*(self.db.incr("sequence") for _ in range(40))), 5)
        self.assertEqual(sorted(results), list(range(1, 41)))
        self.assertEqual(await self.db.get("sequence"), "40")

    async def test_wrong_type_does_not_destroy_hash(self):
        await self.db.hset("metadata", mapping={"id": "7"})
        with self.assertRaises(TypeError):
            await self.db.get("metadata")
        self.assertEqual(await self.db.hgetall("metadata"), {"id": "7"})

    async def test_hash_updates_and_atomic_replacement(self):
        self.assertEqual(await self.db.hset("files", mapping={"1": "old", "2": "keep"}), 2)
        self.assertEqual(await self.db.hset("files", "1", "new"), 0)
        self.assertEqual(await self.db.hget("files", "1"), "new")
        self.assertTrue(await self.db.hexists("files", "2"))
        self.assertEqual(await self.db.hdel("files", "2", "absent"), 1)
        await self.db.replace_hashes({"files": {"3": "new"}, "folders": {"4": "folder"}})
        self.assertEqual(await self.db.hgetall_many(["files", "folders"]), {"files": {"3": "new"}, "folders": {"4": "folder"}})
        await self.db.replace_hashes({"files": {}})
        self.assertEqual(await self.db.hgetall("files"), {})

    async def test_sets_deduplicate_queue_members(self):
        self.assertEqual(await self.db.sadd("jobs", "a", "b", "a"), 2)
        self.assertEqual(await self.db.smembers("jobs"), {"a", "b"})
        self.assertEqual(await self.db.srem("jobs", "a", "missing"), 1)
        self.assertEqual(await self.db.smembers("jobs"), {"b"})

    async def test_sorted_queue_order_and_score_updates(self):
        self.assertEqual(await self.db.zadd("queue", {"third": 30, "first": 10, "second": 20}), 3)
        self.assertEqual(await self.db.zrange("queue", 0, -1), ["first", "second", "third"])
        self.assertEqual(await self.db.zadd("queue", {"third": 5}), 0)
        self.assertEqual(await self.db.zrange("queue", 0, 1, withscores=True), [("third", 5.0), ("first", 10.0)])
        self.assertEqual(await self.db.zscore("queue", "second"), 20.0)
        self.assertEqual(await self.db.zremrangebyscore("queue", 0, 10), 2)
        self.assertEqual(await self.db.zcard("queue"), 1)
        self.assertEqual(await self.db.zrem("queue", "second"), 1)

    async def test_lock_excludes_other_callers_and_releases(self):
        first, second = self.db.lock("queue"), self.db.lock("queue")
        async with first:
            self.assertFalse(await second.acquire(blocking=False))
        self.assertTrue(await second.acquire(blocking=False))
        await second.release()

    async def test_metadata_persists_across_reopen(self):
        await self.db.hset("files", "1", "stored")
        await self.db.aclose()
        reopened = SQLiteRedisClient(self.path)
        self.addAsyncCleanup(reopened.aclose)
        self.assertEqual(await reopened.hget("files", "1"), "stored")

    async def test_file_tree_is_account_scoped_and_hides_clipboard(self):
        def record(**fields):
            return json.dumps(fields)
        await self.db.hset("user:alice:directories", mapping={"1": record(id=1, path="/home", username="alice")})
        await self.db.hset("user:alice:files", mapping={
            "2": record(id=2, name="z.txt", size=3, links=[["m1", "u1"]]),
            "3": record(id=3, name="a.txt", deleted_at="2026-01-01"),
            "4": record(id=4, name=".clipboard.json"),
        })
        await self.db.hset("user:bob:files", "5", record(id=5, name="private.txt", username="bob"))
        folders, files = await self.db.get_cached_tree_records("alice")
        self.assertEqual([f["id"] for f in folders], [1])
        self.assertEqual([f["id"] for f in files], [2, 3])
        self.assertEqual(files[0]["total_parts"], 1)
        self.assertNotIn("links", files[0])
        self.assertFalse(files[0]["is_deleted"])
        self.assertTrue(files[1]["is_deleted"])
        _, bob_files = await self.db.get_cached_tree_records("bob")
        self.assertEqual([f["id"] for f in bob_files], [5])
