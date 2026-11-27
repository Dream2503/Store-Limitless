"""Regression checks for embedded Android state-store selection without redis-py."""
import ast
import asyncio
import builtins
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AndroidRedisStartupTests(unittest.TestCase):
    def test_android_does_not_import_redis_py(self):
        # Execute the actual initialization method without importing desktop DB
        # dependencies or needing PostgreSQL, Discord, or a Redis installation.
        source = (ROOT / "backend/database/redis_server.py").read_text()
        tree = ast.parse(source)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Redis")
        method = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "initialize")
        method.decorator_list = []
        module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))
        imports = []
        real_import = builtins.__import__
        def guarded_import(name, *args, **kwargs):
            imports.append(name)
            if name == "redis" or name.startswith("redis."):
                raise AssertionError("Android attempted to import redis-py")
            return real_import(name, *args, **kwargs)

        class Client:
            def __init__(self, path):
                self.path = path
                self.initialized = False
            async def initialize(self):
                self.initialized = True

        storage = types.ModuleType("core.storage")
        storage.Database = object()
        adapter = types.ModuleType("backend.database.sqlite_redis")
        adapter.SQLiteRedisClient = Client
        config = types.ModuleType("core.config")
        config.TRANSFER_PATH = ROOT / "test-unused"
        for platform, env, explicit in [
            ("linux", {}, True),
            ("android", {}, False),
            ("linux", {"STORELIMITLESS_PLATFORM": "android"}, False),
            ("linux", {"STORELIMITLESS_ANDROID_RUNTIME": "1"}, False),
        ]:
            with self.subTest(platform=platform, env=env, explicit=explicit):
                scope = {"environ": env, "platform": platform, "token_urlsafe": lambda n: "epoch",
                         "write_log": lambda *args: None}
                with patch.dict(sys.modules, {"core.storage": storage,
                        "backend.database.sqlite_redis": adapter, "core.config": config}):
                    with patch.object(builtins, "__import__", guarded_import):
                        exec(compile(module, "<initialize>", "exec"), scope)
                        state = types.SimpleNamespace()
                        asyncio.run(scope["initialize"](state, android=explicit))
                self.assertIsInstance(state.redis, Client)
                self.assertTrue(state.redis.initialized)
                self.assertEqual(state.auth_epoch, "epoch")

    def test_embedded_entrypoint_and_dependency_fingerprint(self):
        runtime = (ROOT / "android/app/src/main/python/mobile_runtime.py").read_text()
        builder = (ROOT / "android/build_android.py").read_text()
        self.assertIn("await Redis.initialize(android=True)", runtime)
        self.assertEqual(builder.count('ANDROID_DIR / "requirements-mobile.txt"'), 2)
        self.assertNotIn('ROOT / "requirements-mobile.txt"', builder)


if __name__ == "__main__":
    unittest.main()
