"""Build the x64 desktop distribution from an explicit source/runtime allowlist."""
from hashlib import sha256
from pathlib import Path
from shutil import copyfile, copytree
from subprocess import run
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile, ZIP_DEFLATED
import os
import sys

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
DIST = ROOT / "dist"
PACKAGES = DIST / "packages"
PYTHON = Path(sys.executable).parent
NODE = PYTHON.parent / "node"
CSC = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"


def dependency(name, url, digest):
    path = BUILD / "downloads" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with urlopen(url, timeout=60) as response:
            data = response.read()
        if sha256(data).hexdigest() != digest:
            raise ValueError("Unexpected download: " + name)
        path.write_bytes(data)
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Invalid dependency: " + name)
    return path


def icon(path):
    im = Image.new("RGBA", (256, 256))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle((0, 0, 255, 255), radius=58, fill="#2756b7")
    draw.ellipse((39, 63, 136, 160), fill="white")
    draw.ellipse((120, 63, 217, 160), fill="white")
    draw.polygon([(47, 139), (128, 218), (209, 139), (128, 99)], fill="white")
    draw.polygon([(207, 11), (214, 34), (237, 41), (214, 48), (207, 71),
                  (200, 48), (177, 41), (200, 34)], fill="#ffedac")
    im.save(path, sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])


def runtime(app):
    py = app / "python"
    py.mkdir()
    for name in ("python.exe", "python3.dll", "python312.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "LICENSE.txt"):
        copyfile(PYTHON / name, py / name)
    for item in (PYTHON / "DLLs").iterdir():
        if item.suffix in (".pyd", ".dll") and not item.name.startswith(("_test", "_tk", "tcl", "tk8")):
            copyfile(item, py / item.name)
    # ssl.py in the bundled runtime opens its adjacent CA policy by filename.
    # OpenSSL cannot read that file inside a Python import zip.
    stdlib = PYTHON / "Lib"
    copyfile(stdlib / "ssl.py", py / "ssl.py")
    policy = stdlib / "codex-rejected-cas.pem"
    if policy.exists():
        copyfile(policy, py / policy.name)
    with ZipFile(py / "python312.zip", "w", ZIP_DEFLATED) as lib:
        for item in (PYTHON / "Lib").glob("*.py"):
            if item.name == "ssl.py":
                continue
            if item.stem in sys.stdlib_module_names or item.stem in ("_sysconfigdata", "opcode"):
                lib.write(item, item.name)
        for name in ("collections concurrent ctypes email encodings html http importlib json logging "
                     "multiprocessing re sqlite3 urllib xml zipfile asyncio unittest xmlrpc zoneinfo").split():
            for item in (PYTHON / "Lib" / name).rglob("*.py"):
                lib.write(item, item.relative_to(PYTHON / "Lib"))
    (py / "python312._pth").write_text("python312.zip\n.\n..\\src\n", encoding="ascii")
    bin_dir = app / "node/bin"
    bin_dir.mkdir(parents=True)
    for item in (NODE / "bin").iterdir():
        if item.name == "node.exe" or item.suffix == ".dll":
            copyfile(item, bin_dir / item.name)
    copyfile(dependency("node-LICENSE.txt", "https://raw.githubusercontent.com/nodejs/node/v24.24.0/LICENSE",
                        "0d3371e921ea91519c5fb046f169eb2fb3ac3a9cee53d06a7e87604425dc491b"), app / "node/LICENSE.txt")
    for package in ("playwright", "playwright-core"):
        source = NODE / "node_modules" / package
        if not source.is_dir():
            raise FileNotFoundError(source)
        for item in source.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(source)
            if rel.parts[:3] == ("lib", "tools", "skills"):
                continue
            if rel.parts[0] not in ("lib", "package.json", "index.js", "index.mjs", "browsers.json",
                                    "LICENSE", "ThirdPartyNotices.txt", "NOTICE"):
                continue
            target = app / "node/node_modules" / package / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            copyfile(item, target)


def compile_exe(name, target, ico, options):
    run([str(CSC), "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
         "/win32icon:" + str(ico), "/out:" + str(target), *options, str(ROOT / "packaging/Version.cs"),
         str(ROOT / "packaging" / (name + ".cs"))],
        check=True)


def main():
    if sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
        raise RuntimeError("Use x64 Python 3.12")
    BUILD.mkdir(exist_ok=True)
    PACKAGES.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=BUILD, prefix="release-") as folder:
        build(Path(folder))


def build(stage):
    app = stage / "Hearts2Line"
    (app / "src").mkdir(parents=True)
    for item in (ROOT / "src").glob("hearts2line_*"):
        if item.suffix in {".py", ".mjs", ".js", ".css", ".json", ".sql"}:
            copyfile(item, app / "src" / item.name)
    runtime(app)
    sdk = dependency("WebView2.zip", "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/"
                     "1.0.2903.40/microsoft.web.webview2.1.0.2903.40.nupkg",
                     "ef128016dd1e51c59178c827ed5b8aa3322c57afa8675d930f8109505542ad74")
    with ZipFile(sdk) as package:
        for rel in ["lib/net462/Microsoft.Web.WebView2." + name + ".dll" for name in ("Core", "WinForms")] + [
                "runtimes/win-x64/native/WebView2Loader.dll", "LICENSE.txt", "NOTICE.txt"]:
            (app / (("WebView2-" if rel.endswith(".txt") else "") + Path(rel).name)).write_bytes(package.read(rel))
    ico = stage / "Hearts2Line.ico"
    icon(ico)
    compile_exe("Desktop", app / "Hearts2Line.exe", ico,
                ["/win32manifest:" + str(ROOT / "packaging/Desktop.manifest"), "/reference:System.Security.dll"]
                + ["/reference:" + str(x) for x in app.glob("Microsoft.Web.WebView2.*.dll")])
    copyfile(ROOT / "packaging/Desktop.exe.config", app / "Hearts2Line.exe.config")
    copyfile(ROOT / "packaging/使用说明.txt", app / "使用说明.txt")
    run([str(app / "python/python.exe"), "-I", "-B", "-c",
         "from hearts2line_desktop import GitHubArchive; GitHubArchive()"], cwd=app, check=True)
    run([str(app / "node/bin/node.exe"), "-e", "require('./node/node_modules/playwright').chromium.name()"],
        cwd=app, check=True)
    portable = stage / "Hearts2Line-Portable-x64.zip"
    inventory = stage / "Files.txt"
    with ZipFile(portable, "w", ZIP_DEFLATED, compresslevel=5) as archive, inventory.open("w", encoding="utf-8") as files:
        for item in sorted(app.rglob("*")):
            if item.is_file():
                rel = item.relative_to(stage)
                archive.write(item, rel)
                files.write(sha256(item.read_bytes()).hexdigest() + " " + rel.as_posix() + "\n")
    setup = stage / "Hearts2Line-Setup-x64.exe"
    single = stage / "Hearts2Line.exe"
    options = ["/reference:System.IO.Compression.dll", "/reference:System.IO.Compression.FileSystem.dll",
               "/resource:" + str(portable) + ",Portable.zip"]
    compile_exe("Setup", setup, ico, options)
    compile_exe("SingleFile", single, ico, options + ["/resource:" + str(inventory) + ",Files.txt"])
    (stage / "SHA256SUMS.txt").write_text("".join(
        sha256(item.read_bytes()).hexdigest() + "  " + path + "\n"
        for item, path in [(portable, portable.name), (setup, setup.name), (single, "../Hearts2Line.exe")]), encoding="ascii")
    copytree(app, DIST / app.name, dirs_exist_ok=True, copy_function=copyfile)
    single.replace(DIST / single.name)
    for artifact in (portable, setup, stage / "SHA256SUMS.txt"):
        artifact.replace(PACKAGES / artifact.name)
    print(DIST / single.name)


if __name__ == "__main__":
    main()
