"""Windows desktop host. Only the parent process can send control commands."""

import os
from pathlib import Path
from queue import Empty
from subprocess import TimeoutExpired
import sys
from threading import Event, Thread

from hearts2line_archive import HOSTS, memory_shards
from hearts2line_cloud import CHECK_PORT, REPOSITORY, BRANCH, CloudServer, GitHubArchive, Snapshot
from hearts2line_cloud_sync import GitHubWriter, collect_online
from hearts2line_data import Store
from hearts2line_sync import MEMBERS
from hearts2line_web_sync import LISTS, TOKEN_ENV, browser_command
from hearts2line_worker import collection_worker


def notify(message):
    print(message, flush=True)


class OfflineArchive:
    """In-memory data for the packaged --self-test. No network clients."""
    def version(self):
        return "1" * 40

    def load(self, version):
        store = Store(":memory:", HOSTS, check_same_thread=False)
        entries, _ = memory_shards(store)
        store.db.execute("PRAGMA query_only = ON")
        return Snapshot(version, "a" * 64, {}, store, entries)

    def collect(self, window, selected):
        assert tuple(selected) == LISTS
        rows = [dict(member=m, kind=k, inserted=0, updated=0, duplicate=int(k == "post"),
                     skipped=0, errors=0, result="duplicate" if k == "post" else "empty_list")
                for m, k in LISTS]
        return dict(rows=rows, records=[dict(member="ian", kind="post", body="Offline desktop fixture",
                    author_id=MEMBERS["ian"][1], day="2026-12-06", offset_minutes=480,
                    url="https://weverse.io/hearts2hearts/artist/1-80003")])

    def write(self, expected, change):
        assert expected == self.version() and change.files
        return "2" * 40


def controls(server, offline):
    state = server.state
    save = Event()
    stop = Event()

    def login():
        result = "login-error"
        try:
            command, env = browser_command()
            command[1] = str(Path(__file__).with_name("hearts2line_desktop_login.mjs"))
            if offline:
                command.append("--self-test")
            with collection_worker(command, env) as (process, receive):
                if (receive(timeout=60) or "").strip() != "ready":
                    return
                notify("login-ready")
                while not save.wait(.2):
                    if stop.is_set() or process.poll() is not None:
                        return
                if stop.is_set():
                    return
                process.stdin.write("save\n")
                process.stdin.flush()
                if process.wait(timeout=30) == 0:
                    result = "login-saved"
        except (OSError, Empty, TimeoutExpired, ValueError):
            pass
        finally:
            with state.lock:
                state.login_active = False
            if not stop.is_set():
                notify(result)

    worker = None
    try:
        # Keep the pipe unbuffered. A quit from the page can end the process
        # while this daemon is still waiting for the next window command.
        for line in sys.stdin.buffer.raw:
            line = line.decode("ascii")
            action, _, value = line.strip().partition(" ")
            if action == "login":
                with state.lock:
                    if state.closed or state.login_active or state.check.state == "running" or state.uploading:
                        notify("busy")
                        continue
                    state.login_active = True
                save.clear()
                worker = Thread(target=login, daemon=True)
                worker.start()
            elif action == "save":
                save.set()
            elif action in ("quit", "discard"):
                result, generation = state.request_exit(int(value) if action == "discard" else None)
                if result == "closed":
                    break
                notify("confirm " + str(generation) if result == "confirm" else result)
    finally:
        # EOF also covers an unexpected exit of the window process.
        stop.set()
        if worker:
            worker.join(timeout=10)
        server.shutdown()


def main():
    offline = sys.argv[1:] == ["--self-test"]
    home = Path(os.environ["HEARTS2LINE_HOME"])
    token = os.environ.pop(TOKEN_ENV, None)
    if offline:
        source = OfflineArchive()
        collector, writer = source.collect, source.write
    else:
        try:
            source = GitHubArchive()
        except OSError:
            notify("https-error")
            return 1
        collector = collect_online
        writer = GitHubWriter(REPOSITORY, BRANCH, token, source.open_url)
    try:
        port = 0 if offline else int(os.environ.get("HEARTS2LINE_CLOUD_PORT", CHECK_PORT))
        if not 0 <= port <= 65535:
            raise ValueError
    except ValueError:
        notify("invalid-port")
        return 1
    try:
        server = CloudServer(port, source, collector=collector, writer=writer,
                             summary_path=home / "cloud.last-check.json")
    except OSError:
        notify("port-error")
        return 1
    with server:
        server.state.start_refresh()
        Thread(target=controls, args=(server, offline), daemon=True).start()
        notify("ready http://" + server.host + "/")
        server.serve_forever(poll_interval=.1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
