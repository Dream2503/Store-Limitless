"""Offline contract/orchestration regressions for the real API workflow harness."""
from collections import deque
from contextlib import redirect_stdout, redirect_stderr
import io
import unittest
from unittest.mock import Mock, patch
import wave
import zipfile

from test_live_harness import live


def archive_bytes(items):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in items:
            archive.writestr(name, content)
    return output.getvalue()


class WorkflowHelpersTests(unittest.TestCase):
    def test_zip_round_trip_exact_content(self):
        live.verify_zip(archive_bytes([("folder/", b""), ("folder/a.txt", b"abc")]), {"folder/a.txt": b"abc"})

    def test_zip_wrong_bytes_or_inventory_fails(self):
        for entries in ([('a', b'wrong')], [('other', b'abc')], [('a', b'abc'), ('extra', b'abc')], []):
            with self.subTest(entries=entries), self.assertRaises(live.CheckFailed):
                live.verify_zip(archive_bytes(entries), {"a": b"abc"})

    def test_zip_duplicate_names_fail_even_if_set_matches(self):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            data = archive_bytes([("a", b"abc"), ("a", b"abc")])
        with self.assertRaisesRegex(live.CheckFailed, "inventory"):
            live.verify_zip(data, {"a": b"abc"})

    def test_live_step_reports_pass_and_failure_without_raw_exception(self):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            with live.live_step("fixture success"):
                pass
            with self.assertRaisesRegex(live.CheckFailed, "fixture failure: RuntimeError"):
                with live.live_step("fixture failure"):
                    raise RuntimeError("private token should never appear")
        self.assertIn("PASS: fixture success", out.getvalue())
        self.assertIn("FAIL: fixture failure: RuntimeError", err.getvalue())
        self.assertNotIn("private token", out.getvalue() + err.getvalue())

    def test_chunk_helpers_track_jobs_and_send_exact_ranges(self):
        api = Mock()
        api.call.side_effect = [{"job_id": "job"}, {"contiguous": 3}]
        w = live.Workspace(api, {})
        self.assertEqual(w.begin_upload("file.bin", 6), "job")
        self.assertEqual(w.jobs, {"job"})
        self.assertEqual(w.send_chunk("job", 0, 6, b"abc"), 3)
        api.call.assert_any_call("POST", "/auth/upload", headers={"X-Directory": w.path, "X-File-Name": "file.bin", "X-File-Size": "6"})
        api.call.assert_any_call("PUT", "/public/upload/job/chunk", params={"offset": 0, "total": 6}, data=b"abc", headers={"Content-Type": "application/octet-stream"})

    def test_failed_range_acknowledgement_does_not_finalize_upload(self):
        api = Mock()
        api.call.side_effect = [{"job_id": "job"}, {"contiguous": 0}]
        w = live.Workspace(api, {})
        w.finish = Mock()
        with self.assertRaisesRegex(live.CheckFailed, "acknowledgement"):
            w.upload("file.bin", b"abc")
        w.finish.assert_not_called()
        self.assertEqual(w.jobs, {"job"})


class ApplicationWorkflowTests(unittest.TestCase):
    def fixture(self):
        """Script exact API contracts. No real service or credentials are used here."""
        api, visitor = Mock(), Mock()
        w = Mock(spec=live.Workspace)
        w.api, w.name, w.path = api, "sltest-fixture1234", "/home/sltest-fixture1234"
        w.config = {"account": {"username": "sltest_primary", "password": "fixture-only"}}
        note_name = "note-" + w.name[-8:] + ".txt"
        data = bytes(range(256)) * 40960 + b"tail"
        original = b"StoreLimitless live note\n"
        edited = "Edited live note: café, नमस्ते\n".encode()
        wav = io.BytesIO()
        with wave.open(wav, "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(1)
            stream.setframerate(8000)
            stream.writeframes(bytes(range(256)) * 4)
        sound = wav.getvalue()
        zipped = archive_bytes([(f"destination/{note_name}", edited), ("destination/renamed/sub/copy.txt", edited)])
        block = 1024 * 1024
        w.begin_upload.side_effect = ["resume", "cancel"]
        w.send_chunk.side_effect = lambda job, offset, total, body: offset + len(body)
        w.upload.side_effect = [{"id": 2}, {"id": 3}]
        w.wait.return_value = "cancelled"
        w.files.side_effect = [
            {"discord.bin": {"id": 1, "size": len(data), "total_parts": 2}},
            {f"destination/{note_name}": {"id": 2}, "destination/renamed/sub/copy.txt": {"id": 4}},
            {}, {},
        ]
        directories = [{"id": i, "path": w.path + path, "is_deleted": False} for i, path in [(10, "/incoming"), (11, "/destination"), (12, "/incoming/sub")]]
        initial_tree = {"directories": directories, "files": []}
        moved_tree = {"directories": [{"id": 12, "path": w.path + "/destination/renamed/sub", "is_deleted": False}], "files": []}
        api.tree.side_effect = [initial_tree] * 4 + [moved_tree, {"files": [{"id": 2}]}]
        api.link.side_effect = ["private-bin", "private-note"]
        api.download.side_effect = [data, original, edited, edited, edited, edited, edited, edited]
        item = {"id": "existing", "type": "text", "content": "keep"}
        text = "Integration clipboard " + w.name
        file_data = "data:application/octet-stream;base64," + live.base64.b64encode(b"clipboard test bytes").decode("ascii")
        t = {"id": "test-text", "type": "text", "content": text}
        f = {"id": "test-file", "type": "file", "file_data": file_data}
        responses = deque([
            ("GET", "/public/ready", {"ready": True}), ("GET", "/auth/metadata", {"storage_used_bytes": 0}), ("POST", "/auth/login", {}),
            ("GET", "/auth/upload-jobs/resume/status", {}), ("GET", "/auth/metadata", {"storage_used_bytes": len(data)}),
            ("HEAD", "/public/download/private-bin", (b"", {"Content-Length": str(len(data)), "Accept-Ranges": "bytes"})),
            ("GET", "/public/download/private-bin", (data[-7:], {"Content-Range": f"bytes {len(data)-7}-{len(data)-1}/{len(data)}"})),
            ("GET", "/public/download/private-bin", (b"tail", {})), ("GET", "/public/download/private-bin", (b"", {"Content-Range": f"bytes */{len(data)}"})),
            ("PUT", "/auth/file/2/content", {}), ("GET", "/auth/file/2/metadata", {"name": note_name, "size": len(edited)}),
            ("POST", "/auth/file/2/private-stream-link", {"public_token": "text-stream"}),
            ("GET", "/public/stream/text-stream", (edited, {"Content-Type": "text/plain"})), ("GET", "/public/stream/text-stream", (edited[:6], {})),
            ("POST", "/auth/file/3/private-stream-link", {"public_token": "audio-stream"}),
            ("HEAD", "/public/stream/audio-stream", (b"", {"Content-Length": str(len(sound)), "Content-Type": "audio/wav", "ETag": '"current"'})),
            ("GET", "/public/stream/audio-stream", (sound[:44], {"Content-Range": f"bytes 0-43/{len(sound)}"})),
            ("GET", "/public/stream/audio-stream", (sound[-16:], {})), ("GET", "/public/stream/audio-stream", (sound, {})),
            *[("POST", "/auth/create-folder", {})] * 3,
            ("POST", "/auth/file/2/copy", {"file_id": 4}), ("PATCH", "/auth/file/4/rename", {}), ("PATCH", "/auth/directory/10/rename", {}),
            ("PATCH", "/auth/directory/10/move", {}), ("PATCH", "/auth/file/2/move", {}),
            ("GET", "/auth/directory", [[{"id": 10}], [{"id": 2}]]),
            ("GET", "/auth/search", {"files": [{"id": 2, "directory": w.path + "/destination"}]}),
            ("POST", "/auth/file/2/public-link", {"share_id": "file-share"}), ("POST", "/auth/directory/11/public-link", {"share_id": "folder-share"}),
            ("POST", "/auth/files/zip-link", {"public_token": "zip"}), ("GET", "/public/download-zip/zip", (zipped, {})),
            ("DELETE", "/auth/file/2", {}), ("POST", "/auth/trash/file/2/restore", {}), ("DELETE", "/auth/directory/11", {}), ("POST", "/auth/trash/directory/11/restore", {}),
            ("DELETE", "/auth/file/4", {}), ("DELETE", "/auth/trash/file/4", {}),
            ("POST", "/auth/upload-jobs/cancel/cancel", {"status": "cancelled"}), ("PUT", "/public/upload/cancel/chunk", {}),
            ("GET", "/auth/clipboard", {"items": [item]}), ("POST", "/auth/clipboard", t), ("POST", "/auth/clipboard", f),
            ("GET", "/auth/clipboard", {"items": [f, t, item]}), ("DELETE", "/auth/clipboard/test-text", {}), ("DELETE", "/auth/clipboard/test-file", {}), ("GET", "/auth/clipboard", {"items": [item]}),
        ])
        visitors = deque([
            ("GET", "/auth/tree", {}), ("GET", "/public/metadata/file-share", {"name": note_name, "size": len(edited)}),
            ("GET", "/public/download/file-share", (edited, {})),
            ("GET", "/public/folder/folder-share", {"files": [{"folder_path": "", "name": note_name, "size": len(edited)}, {"folder_path": "renamed/sub", "name": "copy.txt", "size": len(edited)}], "folders": [{"path": "renamed"}, {"path": "renamed/sub"}]}),
            ("GET", "/public/download-zip/folder/folder-share", (zipped, {})),
            ("GET", "/public/download-zip/folder/folder-share", (zipped[-32:], {"Content-Range": f"bytes {len(zipped)-32}-{len(zipped)-1}/{len(zipped)}"})),
            ("GET", "/public/metadata/file-share", {}), ("GET", "/public/folder/folder-share", {}),
            ("GET", "/public/download/private-note", {}), ("GET", "/public/download-zip/zip", {}), ("GET", "/public/download/file-share", (edited, {})),
        ])
        def scripted(queue):
            def response(method, path, **kwargs):
                m, p, result = queue.popleft()
                self.assertEqual((method, path), (m, p))
                return result
            return response
        api.call.side_effect = scripted(responses)
        visitor.call.side_effect = scripted(visitors)
        return w, api, visitor, responses, visitors, data, block

    def test_full_workflow_asserts_every_step_and_resumes_exact_offsets(self):
        w, api, visitor, responses, visitors, data, block = self.fixture()
        with patch.object(live, "API", return_value=visitor), redirect_stdout(io.StringIO()) as out:
            live.discord_check(w)
        self.assertFalse(responses)
        self.assertFalse(visitors)
        self.assertEqual(out.getvalue().count("  PASS:"), 14)
        self.assertEqual(api.logout.call_count, 2)
        self.assertEqual(api.login.call_count, 2)
        chunks = [call.args for call in w.send_chunk.call_args_list if call.args[0] == "resume"]
        self.assertEqual([chunk[1] for chunk in chunks], list(range(0, len(data), block)))
        self.assertEqual(b"".join(chunk[3] for chunk in chunks), data)
        visitor.login.assert_not_called()
        visitor.session.close.assert_called_once()
        visitor.call.assert_any_call("GET", "/auth/tree", expected=401)
        visitor.call.assert_any_call("GET", "/public/download/private-note", expected=401)

    def test_corrupt_real_download_is_not_counted_as_pass(self):
        w, api, visitor, _, _, _, _ = self.fixture()
        api.download.side_effect = None
        api.download.return_value = b"corrupted"
        with patch.object(live, "API", return_value=visitor), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()), self.assertRaisesRegex(live.CheckFailed, "SHA-256 mismatch"):
            live.discord_check(w)
        self.assertEqual(out.getvalue().count("  PASS:"), 2)
        w.upload.assert_not_called()
        visitor.call.assert_not_called()

    def test_clipboard_cleanup_does_not_delete_preexisting_entries(self):
        w, api, visitor, responses, visitors, _, _ = self.fixture()
        # Return the old ID instead of a new one for the first clipboard write.
        for index, (method, path, result) in enumerate(responses):
            if (method, path) == ("POST", "/auth/clipboard"):
                responses[index] = (method, path, {"id": "existing", "type": "text", "content": "keep"})
                break
        with patch.object(live, "API", return_value=visitor), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), self.assertRaisesRegex(live.CheckFailed, "Clipboard write response mismatch"):
            live.discord_check(w)
        self.assertFalse(any(call.args[:2] == ("DELETE", "/auth/clipboard/existing") for call in api.call.call_args_list))
