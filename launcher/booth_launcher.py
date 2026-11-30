"""Booth.exe: the one file you download. It sets Booth up on first run, then just starts it.

    Booth.exe              start Booth (first run: choose a folder, download Booth, install it)
    Booth.exe --version    print the launcher version and exit

Booth itself (Python files, web page) is downloaded from the newest GitHub release, so this program rarely changes.
Updates to Booth are handled inside the app (see UPDATES.md). Built into one exe by .github/workflows/release.yml.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

LAUNCHER_VERSION = "1.0.0"
REPO = os.environ.get("BOOTH_UPDATE_REPO", "usersajeeb-orochi/Booth")

if "--version" in sys.argv[1:]:
    print(f"Booth launcher {LAUNCHER_VERSION}")
    raise SystemExit(0)

if getattr(sys, "frozen", False):
    EXE_DIR = Path(sys.executable).resolve().parent
else:
    EXE_DIR = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(EXE_DIR))
from app import updater as U  # noqa: E402  (bundled into the exe; standard library only)


def pause(msg: str = "") -> None:
    if msg:
        print(msg)
    try:
        input("\nPress Enter to close this window.")
    except EOFError:
        pass


def installed(home: Path) -> bool:
    return (home / "app" / "config.py").is_file() and (home / "setup" / "bootstrap.py").is_file()


def pointer_file() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".config") / "Booth"
    return base / "home.txt"


def find_home() -> Path | None:
    env = os.environ.get("BOOTH_HOME")
    if env and installed(Path(env)):
        return Path(env)
    if installed(EXE_DIR):
        return EXE_DIR
    try:
        p = Path(pointer_file().read_text(encoding="utf-8").strip())
        if installed(p):
            return p
    except OSError:
        pass
    return None


def choose_home() -> Path:
    others = [p for p in EXE_DIR.iterdir() if p.name.lower() != "booth.exe"] if EXE_DIR.is_dir() else []
    default = EXE_DIR if not others else EXE_DIR / "Booth"
    print("Welcome to Booth. This sets up everything inside one folder; nothing is installed elsewhere.\n")
    print(f"Folder for Booth (about 3 GB with the voice and speech models):\n  {default}")
    ans = input("Press Enter to use it, or type another folder: ").strip().strip('"')
    home = Path(ans).expanduser() if ans else default
    home.mkdir(parents=True, exist_ok=True)
    return home.resolve()


def fetch_app(home: Path) -> None:
    print("\nDownloading Booth ...")
    rel = U.latest_release(REPO)
    if not rel:
        raise U.UpdateError("No published version of Booth was found. The GitHub repository may be private or have no release yet.")
    tmp = home / "updates" / "download"
    tmp.mkdir(parents=True, exist_ok=True)
    zpath = tmp / rel["name"]
    last = [-1]

    def prog(p: float) -> None:
        pct = int(p * 100)
        if pct != last[0] and pct % 5 == 0:
            last[0] = pct
            print(f"  {pct}%", end="\r", flush=True)
    U.http_download(rel["zip_url"], zpath, prog)
    if U.sha256_file(zpath) != rel["sha256"]:
        zpath.unlink(missing_ok=True)
        raise U.UpdateError("The download did not match its checksum. Check the connection and run Booth.exe again.")
    U.safe_extract(zpath, home)
    zpath.unlink(missing_ok=True)
    # the full release also carries the .bat helpers; the app zip does not, so write the two that matter
    for name, body in {
        "Start Booth.bat": '@echo off\r\ncd /d "%~dp0"\r\n"runtime\\venv\\Scripts\\python.exe" "setup\\bootstrap.py" run\r\nif errorlevel 1 pause\r\n',
        "Connect Claude.bat": '@echo off\r\ncd /d "%~dp0"\r\nset "BOOTH_HOME=%~dp0"\r\n"runtime\\venv\\Scripts\\python.exe" -m app connect --claude-desktop\r\npause\r\n',
    }.items():
        f = home / name
        if not f.exists():
            f.write_bytes(body.encode("ascii"))
    print(f"Booth {rel['version']} downloaded.        ")


def install_runtime(home: Path) -> None:
    py = home / "runtime" / "venv" / "Scripts" / "python.exe"
    if py.exists():
        return
    ps1 = home / "setup" / "install.ps1"
    if not ps1.is_file():
        raise RuntimeError("setup\\install.ps1 is missing. Delete the folder's contents and run Booth.exe again.")
    print("\nInstalling Booth's components. This takes a while and needs the internet (about 1 GB) ...\n")
    r = subprocess.call(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1), "-Speech"], cwd=str(home))
    if r != 0 or not py.exists():
        raise RuntimeError("The installation did not finish. Run Booth.exe again; it continues where it stopped.")


def main() -> int:
    try:
        home = find_home()
        if home is None:
            home = choose_home()
            fetch_app(home)
            pointer_file().parent.mkdir(parents=True, exist_ok=True)
            pointer_file().write_text(str(home), encoding="utf-8")
        install_runtime(home)
    except U.UpdateError as e:
        pause(f"\n{e}")
        return 1
    except (RuntimeError, OSError, KeyboardInterrupt) as e:
        pause(f"\n{e}")
        return 1
    py = home / "runtime" / "venv" / "Scripts" / "python.exe"
    code = subprocess.call([str(py), str(home / "setup" / "bootstrap.py"), "run"], cwd=str(home),
                           env=dict(os.environ, BOOTH_HOME=str(home)))
    if code != 0:
        pause(f"\nBooth stopped with an error (code {code}). The log is in {home / 'logs' / 'booth.log'}.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
