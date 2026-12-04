#!/usr/bin/env python3
"""One-time metadata backfill using the same parsers as new uploads.

Run from the repository root using the backend's Python environment.
Only NULL descriptions are selected; completed rows are skipped on rerun.
No full-file staging or changes to stored content, links or timestamps.
"""
import argparse
import asyncio
from threading import Thread


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--max-mib", type=int, default=32, help="Maximum inspected Discord bytes per file")
    parser.add_argument("--limit", type=int, default=0, help="Maximum scanned rows (0 = all)")
    parser.add_argument("--username", help="Optional account filter")
    parser.add_argument("--ids", nargs="+", type=int, help="Inspect only these file IDs")
    args = parser.parse_args()
    if not 1 <= args.workers <= 8 or not 1 <= args.max_mib <= 1024 or args.limit < 0:
        parser.error("workers must be 1–8, max-mib 1–1024, limit nonnegative")
    asyncio.run(backfill(args))


async def backfill(args):
    from backend.database.connection import POOL
    from backend.database.models import File
    from core.discord_storage import Discord
    from core.file_metadata import describe_remote, kind

    def load_batch(after, limit):
        with POOL.connection() as conn:
            sql = """SELECT id, directory_id, name, type, size, modified_at, deleted_at,
                            links, username, public_slug, description
                     FROM public.files WHERE description IS NULL AND id > %s
                     AND name NOT IN ('.clipboard.json', '.__folder__')"""
            params = [after]
            if args.username:
                sql += " AND username = %s"
                params.append(args.username)
            if args.ids:
                sql += " AND id = ANY(%s)"
                params.append(args.ids)
            sql += " ORDER BY id LIMIT %s"
            params.append(limit)
            return conn.execute(sql, tuple(params)).fetchall()

    def write(file, description):
        with POOL.connection() as conn:
            row = conn.execute(
                """UPDATE public.files SET description = %s
                   WHERE id = %s AND username = %s AND modified_at = %s
                     AND size = %s AND name = %s AND description IS NULL
                   RETURNING id""",
                (description, file.id, file.username, file.modified_at, file.size, file.name)
            ).fetchone()
            conn.commit()
            return bool(row)

    stats = {"scanned":0, "updated":0, "unavailable":0, "unsupported":0, "changed":0, "errors":0}
    thread = Thread(target=Discord.main, daemon=True, name="metadata-backfill-discord")
    await Discord.initialize_download_session()
    thread.start()
    try:
        async def wait_ready():
            while not Discord.ready:
                if Discord.startup_error is not None or not thread.is_alive():
                    raise RuntimeError("Discord initialization failed")
                await asyncio.sleep(.2)
        await asyncio.wait_for(wait_ready(), timeout=90)
        after = 0
        slots = asyncio.Semaphore(args.workers)
        async def inspect(row):
            async with slots:
                stats["scanned"] += 1
                file_id = row["id"]
                try:
                    if not kind(row["name"], row["type"]):
                        stats["unsupported"] += 1
                        return
                    file = File(**row)
                    details = []
                    description = await describe_remote(file, args.max_mib * 1024 * 1024, diagnostic=details.append)
                    if description is None:
                        stats["unavailable"] += 1
                        print(f"[{file_id}] No reliable metadata ({file.size:,} bytes, {len(file.links)} parts): " + "; ".join(details), flush=True)
                        return
                    if await asyncio.to_thread(write, file, description):
                        stats["updated"] += 1
                        print(f"[{file_id}] {description} ({'; '.join(details)})", flush=True)
                    else:
                        stats["changed"] += 1
                except Exception as exc:
                    stats["errors"] += 1
                    print(f"[{file_id}] {type(exc).__name__}", flush=True)
        while not args.limit or stats["scanned"] < args.limit:
            batch_size = min(100, args.limit - stats["scanned"]) if args.limit else 100
            rows = await asyncio.to_thread(load_batch, after, batch_size)
            if not rows:
                break
            await asyncio.gather(*(inspect(row) for row in rows))
            after = rows[-1]["id"]
            print("Progress:", stats, flush=True)
    finally:
        await Discord.close_download_session()
        await Discord.shutdown()
        await asyncio.to_thread(thread.join, 5)
        print("Final:", stats, flush=True)
        print("Use the directory's explicit refresh after restarting the backend to reload descriptions from PostgreSQL.", flush=True)


if __name__ == "__main__":
    main()
