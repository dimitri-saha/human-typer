"""Version number, and a once-a-day check for a newer release on GitHub."""
import json
import os
import pty
import re
import select
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

VERSION = "1.5.2"
REPO = "dimitri-saha/human-typer"
STAMP = os.path.expanduser("~/Library/Application Support/Human Typer/last-update-check")


HERE = os.path.dirname(os.path.abspath(__file__))
# tools/notify.swift, built into Human Typer.app. Where to look, by how this copy is installed.
NOTIFIERS = [os.path.join(HERE, "..", "MacOS", "notify"),                          # inside the .app
             os.path.join(HERE, "..", "..", "Human Typer.app/Contents/MacOS/notify"),  # Homebrew
             os.path.join(HERE, "..", "dist/Human Typer.app/Contents/MacOS/notify"),   # a checkout
             "/Applications/Human Typer.app/Contents/MacOS/notify",
             os.path.expanduser("~/Applications/Human Typer.app/Contents/MacOS/notify")]


def notify(message, title="Human Typer"):
    """A macOS notification, shown as coming from Human Typer when its helper is built."""
    helper = next((p for p in NOTIFIERS if os.access(p, os.X_OK)), None)
    if helper and subprocess.run([helper, message, title], capture_output=True, timeout=10).returncode == 0:
        return
    script = (f"display notification {json.dumps(message, ensure_ascii=False)} "
              f"with title {json.dumps(title, ensure_ascii=False)}")
    subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)


def newer(latest, current=VERSION):
    """True if version `latest` ("1.2.0" or "v1.2.0") is above `current`."""
    def parts(v):
        return tuple(int(p) for p in v.lstrip("v").split("."))
    try:
        return parts(latest) > parts(current)
    except ValueError:
        return False


def _github(path):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{path}",
                                 headers={"Accept": "application/vnd.github+json",
                                          "User-Agent": "human-typer-update-check"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def latest_release():
    return _github("releases/latest")["tag_name"]


def changelog(tag, current=VERSION):
    """What changed since `current`: one line per commit, newest first."""
    commits = _github(f"compare/v{current}...{tag}").get("commits", [])
    lines = [c["commit"]["message"].splitlines()[0] for c in commits]
    return [line for line in reversed(lines) if not line.startswith("Release v")]


def is_brew():
    return "/Cellar/" in os.path.realpath(__file__)


def how_to_update():
    return "brew upgrade human-typer" if is_brew() else "git pull, then ./install.sh"


def _find_brew():
    # Apps opened from Finder don't get the shell's PATH, so look in brew's usual places too.
    return shutil.which("brew") or next(
        (p for p in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew") if os.path.exists(p)), None)


# Lines `brew upgrade --verbose` prints as it goes, and how far along each one is.
BREW_STEPS = [("Fetching downloads", 0.62, "Checking the download"),
              ("-m venv", 0.66, "Setting up Python"),
              ("pip install", 0.70, "Installing Python packages"),
              ("build_app.sh", 0.84, "Building the app"),
              ("==> Cleaning", 0.90, "Cleaning up"),
              ("==> Finishing up", 0.94, "Finishing up"),
              ("==> Summary", 0.98, "Almost done")]
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _run_live(cmd, env, on_line, timeout=900):
    """Runs cmd in a pseudo-terminal (so its output arrives line by line, not in one block at
    the end), calling on_line(line) for each line. Returns (exit code, all output)."""
    master, slave = pty.openpty()
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=slave, stderr=slave, env=env)
    os.close(slave)
    buf, out, deadline = "", [], time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if not select.select([master], [], [], 1)[0]:
                if p.poll() is not None:
                    break
                continue
            try:
                data = os.read(master, 4096)
            except OSError:   # the child closed its end of the terminal
                break
            if not data:
                break
            buf += data.decode(errors="replace")
            *lines, buf = re.split(r"[\r\n]", buf)
            for line in lines:
                line = ANSI.sub("", line).strip()
                if line:
                    out.append(line)
                    on_line(line)
        else:
            p.kill()
    finally:
        os.close(master)
    return p.wait(), "\n".join(out)


def _mb(n):
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"


def _download(url, path, on_progress, start, end):
    """Downloads url to path, reporting the percent. Brew then finds it in its cache."""
    req = urllib.request.Request(url, headers={"User-Agent": "human-typer-update"})
    with urllib.request.urlopen(req, timeout=30) as r, open(path + ".part", "wb") as f:
        total, got = int(r.headers.get("Content-Length") or 0), 0
        while chunk := r.read(64 * 1024):
            f.write(chunk)
            got += len(chunk)
            if total:
                on_progress(start + (end - start) * got / total,
                            f"Downloading… {100 * got // total}%  ({_mb(got)} of {_mb(total)})")
            else:
                on_progress(None, f"Downloading… {_mb(got)}")
    os.replace(path + ".part", path)


def brew_upgrade(on_progress=lambda fraction, text: None):
    """Runs `brew upgrade human-typer`, calling on_progress(fraction 0-1 or None, text) as it
    goes. Returns (ok, output)."""
    brew = _find_brew()
    if not brew:
        return False, "Homebrew wasn't found."
    # HOMEBREW_NO_ASK skips the [y/n] question nobody can answer here (older brews ignore it).
    env = {**os.environ, "HOMEBREW_NO_ASK": "1", "HOMEBREW_NO_AUTO_UPDATE": "1"}
    run = lambda *a: subprocess.run([brew, *a], capture_output=True, text=True, timeout=300,
                                    stdin=subprocess.DEVNULL, env=env)
    on_progress(0.03, "Checking Homebrew for the new version…")
    # brew only refreshes its formula list once a day on its own. A failure here (offline,
    # untrusted tap) shouldn't stop the upgrade.
    run("update", "--quiet")
    on_progress(0.15, "Downloading…")
    try:
        info = json.loads(run("info", "--json=v2", "human-typer").stdout)["formulae"][0]
        cache = run("--cache", "human-typer").stdout.strip()
        # Only when brew already knows the new version: else the file would land under the old name.
        if info["versions"]["stable"] in os.path.basename(cache) and not os.path.exists(cache):
            _download(info["urls"]["stable"]["url"], cache, on_progress, 0.15, 0.6)
    except Exception:
        pass   # brew downloads it itself, just without a percent
    on_progress(0.6, "Installing…")

    def on_line(line):
        for marker, fraction, text in BREW_STEPS:
            if marker in line:
                on_progress(fraction, text + "…")

    code, out = _run_live([brew, "upgrade", "--verbose", "human-typer"], env, on_line)
    # brew exits 0 with "already installed" when it found nothing newer: that's not an update.
    ok = code == 0 and "already installed" not in out
    if ok:
        on_progress(1.0, "Updated")
    return ok, out


def relaunch():
    """Starts Human Typer again as soon as this process has quit."""
    bundle = os.environ.get("__CFBundleIdentifier", "")
    if bundle == "io.github.dimitri-saha.human-typer":   # opened as the app
        cmd = f"open -b {bundle}"
    else:                                                 # opened from Terminal
        cmd = shlex.join([sys.executable, os.path.abspath(sys.argv[0]), *sys.argv[1:]])
    subprocess.Popen(["/bin/sh", "-c", f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 0.2; done; {cmd}"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def check(force=False, on_newer=None):
    """Notifies if a newer release is out, and calls on_newer(tag). Checks GitHub at most once a day."""
    try:
        if not force and time.time() - os.path.getmtime(STAMP) < 86400:
            return
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(STAMP), exist_ok=True)
        with open(STAMP, "w"):
            pass
        tag = latest_release()
        if newer(tag):
            notify(f"Version {tag.lstrip('v')} is out (you have {VERSION}). "
                   f"Update with: {how_to_update()}", "Human Typer update")
            if on_newer:
                on_newer(tag)
    except Exception:
        pass   # offline, rate-limited, no releases yet: try again tomorrow


def check_in_background(on_newer=None, force=False):
    threading.Thread(target=check, kwargs={"on_newer": on_newer, "force": force}, daemon=True).start()
