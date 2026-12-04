#!/usr/bin/env python3
"""Supervise the complete Linux release build, including orphaned descendants."""
import ctypes
import os
import signal
import subprocess
import sys
import time


def descendants(root):
    """Read Linux process parentage; retain identity to avoid PID reuse races."""
    processes = {}
    for entry in os.scandir('/proc'):
        if not entry.name.isdecimal():
            continue
        try:
            with open(entry.path + '/stat', encoding='utf-8') as handle:
                fields = handle.read().rsplit(')', 1)[1].split()
            if fields[0] != 'Z':
                processes[int(entry.name)] = (int(fields[1]), fields[19])
        except (OSError, ValueError, IndexError):
            continue
    parents = {root}
    while True:
        children = {pid for pid, (parent, _) in processes.items() if parent in parents}
        new = children - parents
        if not new:
            break
        parents.update(new)
    return {pid: processes[pid][1] for pid in parents - {root}}


def send(pid, identity, sig):
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8') as handle:
            if handle.read().rsplit(')', 1)[1].split()[19] != identity:
                return
        os.kill(pid, sig)
    except (ProcessLookupError, FileNotFoundError):
        pass
    except PermissionError:
        # A privileged installer may need to finish or handle its own signal.
        pass


def main():
    # Adopt orphaned grandchildren, even when a build tool daemonizes or calls
    # setsid(). Do not signal the caller's process group or unrelated builds.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), 'Could not enable build process supervision')
    interrupted = 0

    def handle_signal(sig, _frame):
        nonlocal interrupted
        if not interrupted:
            interrupted = sig

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, handle_signal)

    env = dict(os.environ, STORELIMITLESS_BUILD_SUPERVISED='1')
    child = subprocess.Popen(['bash', *sys.argv[1:]], env=env)
    while not interrupted and child.poll() is None:
        time.sleep(0.1)

    if interrupted:
        print('\n==> Build interrupted; stopping all build and upload processes...', flush=True)
    # Also drain orphaned children after an ordinary error or successful exit.
    # Keep the root bash's exit status, and reap it through Popen before waitpid.
    deadline = time.monotonic() + 3
    hard_deadline = deadline + 5
    sent_term = set()
    remaining = {}
    while True:
        child.poll()
        if child.returncode is not None:
            while True:
                try:
                    pid, _ = os.waitpid(-1, os.WNOHANG)
                except ChildProcessError:
                    break
                if pid == 0:
                    break
        remaining = descendants(os.getpid())
        if not remaining and child.returncode is not None:
            break
        now = time.monotonic()
        sig = signal.SIGTERM if now < deadline else signal.SIGKILL
        for pid, identity in remaining.items():
            if sig == signal.SIGKILL or (pid, identity) not in sent_term:
                send(pid, identity, sig)
                sent_term.add((pid, identity))
        if now >= hard_deadline:
            print('WARNING: Some build processes could not be stopped: ' + ', '.join(map(str, remaining)), file=sys.stderr, flush=True)
            break
        time.sleep(0.1)
    if interrupted:
        if not remaining:
            print('==> All build processes stopped.', flush=True)
        return 128 + interrupted
    status = child.returncode
    if remaining and status == 0:
        return 1
    return 1 if status is None else (128 - status if status < 0 else status)


if __name__ == '__main__':
    sys.exit(main())
