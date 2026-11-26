from __future__ import annotations
import asyncio
import unittest
from types import SimpleNamespace
from scripts.tools.apply_stream_integration import IMPORT_ANCHOR, METHOD_ANCHOR, rewrite_stream_source


class IntegrationAnchorTests(unittest.IsolatedAsyncioTestCase):
    async def test_generated_media3_wrapper_shares_exact_range_and_preserves_legacy(self):
        # A minimal fixture containing the exact pinned method signature and import
        # anchor. This tests the generated wrapper, NOT the full application module.
        fixture = IMPORT_ANCHOR + '''\nclass Stream:\n'''+ METHOD_ANCHOR + '''        self.calls.append((index, local_start, local_end))
        await self.release.wait()
        return b"media"
'''
        rewritten = rewrite_stream_source(fixture)
        namespace = {}
        exec(rewritten.replace(IMPORT_ANCHOR, ""), namespace)
        cls = namespace["Stream"]
        def instance(owner, media3=True):
            obj = cls()
            obj.is_media3 = media3
            obj.file = SimpleNamespace(id=1, username=owner)
            obj.chunks = [SimpleNamespace(start=0, end=10, message_reference="immutable-ref")]
            obj.release = asyncio.Event()
            obj.calls = []
            return obj
        one, two, other = instance("owner"), instance("owner"), instance("other")
        one_task = asyncio.create_task(one._load_chunk(0, 2, 4))
        while not one.calls:
            await asyncio.sleep(0)
        two_task = asyncio.create_task(two._load_chunk(0, 2, 4))
        other_task = asyncio.create_task(other._load_chunk(0, 2, 4))
        await asyncio.sleep(0)
        one.release.set()
        other.release.set()
        self.assertEqual(await asyncio.gather(one_task, two_task, other_task), [b"media"] * 3)
        self.assertEqual(len(one.calls), 1)
        self.assertEqual(two.calls, [])
        self.assertEqual(len(other.calls), 1)
        legacy = instance("owner", False)
        legacy.release.set()
        await legacy._load_chunk(0, 0, None)
        self.assertEqual(legacy.calls, [(0, 0, None)])

    async def test_wrong_source_refused(self):
        with self.assertRaises(ValueError):
            rewrite_stream_source("different revision")
