#!/usr/bin/env python3
"""Inspect local MKV files for Shaka's experimental Matroska requirements.

Requires ffprobe (from FFmpeg) and mkvinfo (from MKVToolNix).
The report contains stream metadata and evidence that the Matroska Cues
element exists. It intentionally omits absolute filesystem paths.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_ffprobe(path: Path, executable: str) -> tuple[dict[str, Any] | None, str]:
    command = [
        executable,
        "-v", "error",
        "-show_streams",
        "-show_format",
        "-show_chapters",
        "-of", "json",
        str(path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None, (result.stderr or "ffprobe exited with code " + str(result.returncode)).strip()
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        return None, "Could not parse ffprobe JSON: " + str(error)
    if not isinstance(report, dict) or not isinstance(report.get("streams"), list):
        return None, "ffprobe output did not contain a streams array."
    # ffprobe's format.filename is an absolute local path. Keep only the base
    # filename at the top level of our report, so uploaded JSON reveals no
    # workstation directory structure.
    if isinstance(report.get("format"), dict):
        report["format"].pop("filename", None)
    return report, ""


def inspect_cues(path: Path, executable: str) -> tuple[bool | None, str, str, int | None]:
    """Use mkvinfo's full element scan; stream output so large files do not fill RAM."""
    command = [
        executable,
        "--all",
        "--positions",
        "--ui-language", "en",
        str(path),
    ]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as error:
        return None, "", "Could not start mkvinfo: " + str(error), None

    evidence: list[str] = []
    try:
        assert process.stdout is not None
        for line in process.stdout:
            stripped = line.strip()
            if re.search(r"\bCues\b|\bCue point\b|\bCue track positions?\b", stripped, re.IGNORECASE):
                if len(evidence) < 12 and stripped not in evidence:
                    evidence.append(stripped)
        exit_code = process.wait()
    except Exception:
        process.kill()
        process.wait()
        raise

    if exit_code not in (0, 1):
        return None, "\n".join(evidence), "mkvinfo failed with exit code " + str(exit_code), exit_code

    # mkvinfo exit code 1 means it completed with warnings; the scan still
    # completed, so retain any Cues evidence while surfacing the warning.
    cues_lines = [
        line for line in evidence
        if re.search(r"\bCues\b|\bCue point\b|\bCue track positions?\b", line, re.IGNORECASE)
    ]
    warning = "mkvinfo completed with warnings (exit code 1)." if exit_code == 1 else ""
    return bool(cues_lines), "\n".join(cues_lines), warning, exit_code


def safe_report_name(path: Path) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem).strip("._-") or "mkv"
    # Hash the resolved source path so same-named files from different folders
    # do not overwrite each other's reports. The path itself is never exported.
    identity = str(path.expanduser().resolve()) + ":" + str(path.stat().st_size)
    digest = hashlib.sha256(identity.encode("utf-8", errors="replace")).hexdigest()[:8]
    return stem[:80] + "-" + digest + ".shaka-inspection.json"


def inspect_file(path: Path, ffprobe_bin: str, mkvinfo_bin: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError("Not a regular file: " + str(path))
    ffprobe, ffprobe_error = run_ffprobe(path, ffprobe_bin)
    cues_present, cues_evidence, cues_error, cues_exit_code = inspect_cues(path, mkvinfo_bin)

    return {
        "schema": 1,
        "fileName": path.name,
        "fileSize": path.stat().st_size,
        "cuesPresent": cues_present,
        "cuesEvidence": cues_evidence,
        "cuesTool": "mkvinfo --all --positions",
        "cuesExitCode": cues_exit_code,
        "cuesError": cues_error,
        "ffprobeError": ffprobe_error,
        "ffprobe": ffprobe or {"streams": []},
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create ffprobe and Matroska Cues reports for Shaka MKV testing."
    )
    parser.add_argument(
        "files",
        nargs="+",
        type=Path,
        help="One or more local MKV/MKA files.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("shaka-inspections"),
        help="Directory for JSON reports (default: ./shaka-inspections).",
    )
    parser.add_argument("--ffprobe", default="ffprobe", help="ffprobe executable name/path.")
    parser.add_argument("--mkvinfo", default="mkvinfo", help="mkvinfo executable name/path.")
    args = parser.parse_args()

    missing = [
        name for name, value in (("ffprobe", args.ffprobe), ("mkvinfo", args.mkvinfo))
        if shutil.which(value) is None and not Path(value).is_file()
    ]
    if missing:
        print("Missing required tools: " + ", ".join(missing), file=sys.stderr)
        print("Ubuntu/Debian: sudo apt install ffmpeg mkvtoolnix", file=sys.stderr)
        print("Windows: install FFmpeg and MKVToolNix, then add their bin folders to PATH.", file=sys.stderr)
        return 2

    args.output_dir.mkdir(parents=True, exist_ok=True)
    failures = 0

    for file_path in args.files:
        try:
            report = inspect_file(file_path.expanduser().resolve(), args.ffprobe, args.mkvinfo)
            output_path = args.output_dir / safe_report_name(file_path)
            output_path.write_text(
                json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            stream_summary = []
            for stream in report["ffprobe"].get("streams", []):
                if stream.get("codec_type") in {"video", "audio", "subtitle"}:
                    details = [
                        stream.get("codec_name", "unknown"),
                        stream.get("profile"),
                        stream.get("pix_fmt"),
                        (str(stream.get("width")) + "x" + str(stream.get("height")))
                        if stream.get("width") and stream.get("height") else None,
                        (str(stream.get("channels")) + "ch")
                        if stream.get("channels") else None,
                    ]
                    stream_summary.append(" ".join(str(item) for item in details if item))

            cue_summary = "present" if report["cuesPresent"] is True else (
                "missing" if report["cuesPresent"] is False else "not verified"
            )
            print("FILE: " + report["fileName"])
            print("  Cues: " + cue_summary)
            for item in stream_summary:
                print("  " + item)
            if report["ffprobeError"]:
                print("  ffprobe error: " + report["ffprobeError"], file=sys.stderr)
                failures += 1
            if report["cuesError"]:
                print("  mkvinfo warning: " + report["cuesError"], file=sys.stderr)
            print("  Report: " + str(output_path))
        except (OSError, subprocess.SubprocessError) as error:
            failures += 1
            print("FAILED: " + str(file_path) + ": " + str(error), file=sys.stderr)

    print()
    print("Created reports in: " + str(args.output_dir.resolve()))
    if failures:
        print(str(failures) + " file(s) had inspection errors.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
