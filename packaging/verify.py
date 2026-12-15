"""Offline QA for the release artifacts. Never use the normal desktop profile."""
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
from shutil import copyfile
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
from time import sleep
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist" / "packages"

# Exercise the normal startup path, including real HTTPS context creation.
# Replace only the response bytes and reject outbound connections.
STARTUP = """
import sys
def offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise RuntimeError('Unexpected network request')
sys.addaudithook(offline)
import ssl
from hearts2line_archive import FORMAT, MANIFEST, encode
from hearts2line_cloud import COMMIT_URL
from hearts2line_desktop import GitHubArchive, Store, HOSTS, memory_shards, main
context = ssl.create_default_context()
assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
store = Store(':memory:', HOSTS)
entries, data = memory_shards(store)
store.close()
data[MANIFEST] = encode(dict(FORMAT, shards=list(entries.values())))
def read(self, url, label, maximum):
    return encode({'sha': 'b' * 40}) if url == COMMIT_URL else data[url.rsplit('/', 1)[1]]
GitHubArchive.read = read
sys.exit(main())
"""


def verify_shutdown(app, work, env):
    # Test the service's HTML quit action while the desktop input pipe is idle.
    with Popen([app / "python/python.exe", "-I", "-B", "-u", "-c", STARTUP],
               cwd=app, env={**env, "HEARTS2LINE_HOME": str(work), "HEARTS2LINE_CLOUD_PORT": "0"}, stdin=PIPE, stdout=PIPE,
               creationflags=0x08000000) as server:
        try:
            prefix, url = server.stdout.readline().decode("ascii").strip().split()
            assert prefix == "ready" and urlsplit(url).hostname == "127.0.0.1"
            opener = build_opener(ProxyHandler({}))
            for _ in range(60):
                with opener.open(url + "__health", timeout=3) as response:
                    status = json.load(response)
                if not status["loading"]:
                    break
                sleep(.05)
            assert not status["loading"] and not status["error"]
            assert status["version"] == "b" * 40 and status["checks_enabled"]
            with opener.open(url, timeout=3) as response:
                assert b"b" * 40 in response.read()
            req = Request(url + "quit", urlencode({"token": status["token"]}).encode(),
                          {"Origin": url.rstrip("/")})
            with opener.open(req, timeout=5) as response:
                assert response.status == 200
            assert server.wait(timeout=8) == 0
            with socket.socket() as sock:
                sock.settimeout(1)
                assert sock.connect_ex(("127.0.0.1", urlsplit(url).port)) != 0
        finally:
            if server.poll() is None:
                server.kill()


def verify_single(base, env):
    # Launch with just the EXE in a separate folder, then test reuse and recovery.
    folder = base / "单文件 测试"
    folder.mkdir()
    exe = folder / "Hearts2Line.exe"
    copyfile(ROOT / "dist" / exe.name, exe)
    def launch():
        run([exe, "--self-test"], cwd=folder, env=env, check=True, timeout=120)
        assert list(folder.iterdir()) == [exe]

    launch()
    cache, = (base / "Hearts2Line-Cache").glob("*/Hearts2Line")
    host = cache / "Hearts2Line.exe"
    assert host.read_bytes() == (ROOT / "dist/Hearts2Line/Hearts2Line.exe").read_bytes()
    stamp = host.stat().st_ino, host.stat().st_mtime_ns
    launch()
    assert stamp == (host.stat().st_ino, host.stat().st_mtime_ns)
    config = cache / "Hearts2Line.exe.config"
    config.write_bytes(b"broken fixture")
    launch()
    assert config.read_bytes() == (ROOT / "dist/Hearts2Line" / config.name).read_bytes()
    profile = base / "existing"
    profile.mkdir()
    summary = profile / "cloud.last-check.json"
    copyfile(next(base.glob("H2L-*/cloud.last-check.json")), summary)
    marks = profile / "cloud.last-check.increment.json"
    marks.write_bytes(b"{}")
    previous = summary.read_bytes()
    verify_shutdown(cache, profile, env)
    assert summary.read_bytes() == previous and marks.read_bytes() == b"{}"
    print("PASS single EXE, warm cache, repair, previous check retained")


def main():
    for line in (DIST / "SHA256SUMS.txt").read_text().splitlines():
        digest, name = line.split()
        assert sha256((DIST / name).read_bytes()).hexdigest() == digest
    (ROOT / "build").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / "build", prefix="qa-") as folder:
        base = Path(folder)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("HEARTS2LINE", "PYTHON", "NODE_"))}
        env.update(TEMP=folder, TMP=folder, PATH=r"C:\Windows\System32;C:\Windows")
        with ZipFile(DIST / "Hearts2Line-Portable-x64.zip") as archive:
            for member in archive.namelist():
                path = Path(member)
                assert path.parts[0] == "Hearts2Line" and ".." not in path.parts
                assert not {"archive", ".git", "browser-profile", "edge-profile", "reader-webview"} & set(path.parts)
                assert path.name not in ("desktop.cfg", "cloud.last-check.json", "Cookies", ".env")
                assert path.suffix not in (".sqlite", ".jsonl", ".pyc")
                assert (ROOT / "dist" / path).read_bytes() == archive.read(member), member
            archive.extractall(base)
        portable = base / "Hearts2Line"
        setup = DIST / "Hearts2Line-Setup-x64.exe"
        run([setup, "--self-test"], cwd=base, env=env, check=True, timeout=90)
        installed = list(base.glob("S-*/Programs/Hearts2Line/*/Hearts2Line"))
        assert len(installed) == 2
        for app in (ROOT / "dist/Hearts2Line", portable, installed[-1]):
            verify_shutdown(app, base, env)
            result = run([app / "Hearts2Line.exe", "--self-test"], cwd=base, env=env,
                         stdout=PIPE, stderr=PIPE, timeout=100)
            print(result.stdout.decode(errors="replace").strip(), flush=True)
            if result.returncode:
                raise RuntimeError(result.stderr.decode(errors="replace") or "Desktop self-test failed")
        verify_single(base, env)
        results = list(base.glob("H2L-*/cloud.last-check.json"))
        assert len(results) == 6
        for path in results:
            report = json.loads(path.read_text(encoding="utf8"))
            assert report["state"] == "complete" and report["rows"][0][0] == 1
        print("PASS package contents, HTTPS startup, desktop, portable, install, update, sync, quit and port release")


if __name__ == "__main__":
    main()
