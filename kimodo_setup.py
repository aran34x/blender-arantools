"""One-click installer for the Kimodo backend (Prompt to Animation).

Everything goes into one folder of its own, ``<drive>:\\AranTools\\Kimodo`` on
the drive the artist picks (nothing is installed system-wide):

    uv/        uv, the Python package manager (one exe, from GitHub)
    env/       Python 3.10 made by uv, with CUDA PyTorch and Kimodo
    huggingface/  HF_HOME: model weights (~17 GB) and the token
    ready.json written at the end: GPU, VRAM, python path

Steps (each one is skipped when it is already done, so pressing Install
again resumes or repairs):
    gpu      nvidia-smi: card, VRAM, highest CUDA the driver supports
    disk     enough free space
    uv       download uv
    python   uv venv --python 3.10
    torch    CUDA PyTorch (newest wheel index the driver can run)
    kimodo   Kimodo from its GitHub archive (no git needed)
    token    Hugging Face token saved + Llama 3 access checked (plain HTTP)
    models   download the Kimodo model and the text encoder (~17 GB)
    verify   import check, CUDA visible

The worker runs in a thread and never touches bpy: the UI reads ``state``.
The one manual part is Hugging Face: a free account, accepting Meta's
Llama 3 license, and pasting a token. The panel walks through it with
buttons that open the exact pages.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

LLAMA_REPO = "meta-llama/Meta-Llama-3-8B-Instruct"
URL_HF_JOIN = "https://huggingface.co/join"
URL_LLAMA = "https://huggingface.co/" + LLAMA_REPO
URL_TOKEN = "https://huggingface.co/settings/tokens/new?tokenType=read"

MODELS_GB = 17.0          # Llama 3 8B (bf16 safetensors) + adapters + Kimodo
NEED_FREE_GB = 30.0       # models + PyTorch + Kimodo + some room
VRAM_FULL_GPU_MB = 17000  # below this the text encoder goes to the CPU

_WIN = sys.platform == "win32"
_BACKEND = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kimodo_backend")

# (CUDA version the driver must support, PyTorch wheel index), newest first
_TORCH_INDEXES = [
    ((13, 0), "cu130"),
    ((12, 8), "cu128"),
    ((12, 6), "cu126"),
    ((11, 8), "cu118"),
]

STEPS = [
    # id, label shown to the artist, share of the progress bar
    ("gpu", "Check the graphics card", 1),
    ("disk", "Check free disk space", 1),
    ("uv", "Get the installer tool (uv)", 2),
    ("python", "Make a private Python", 4),
    ("torch", "Install PyTorch for your GPU (~3 GB)", 20),
    ("kimodo", "Install Kimodo", 8),
    ("token", "Hugging Face access to Llama 3", 1),
    ("models", "Download the AI models (~17 GB)", 60),
    ("verify", "Final check", 3),
]
_TOTAL = sum(s[2] for s in STEPS)

state = {
    "running": False,
    "cancel": False,
    "step": "",          # current step id
    "done": [],          # finished step ids (this run or found done)
    "fraction": 0.0,     # 0..1 over the whole install
    "detail": "",        # last useful line
    "error": "",         # plain-language problem, install stopped
    "need": "",          # 'token' | 'access' | 'gpu' : waits on the artist
    "proc": None,
    "result": None,      # ready.json content when finished
}


# ============================================================================
# Paths
# ============================================================================

# The artist picks only a drive; everything goes in <drive>\AranTools\Kimodo.
# Which drive is remembered in a tiny file at a fixed place.

def _location_file():
    base = os.environ.get("APPDATA") if _WIN else None
    base = base or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "AranTools", "kimodo_location.json")


def _default_root():
    return os.path.join(os.path.expanduser("~"), "AranTools", "Kimodo") if not _WIN else ""


def drive_root(drive):
    """Install folder for a drive ('D:\\' -> 'D:\\AranTools\\Kimodo')."""
    if not _WIN:
        return _default_root()
    return os.path.join(drive, "AranTools", "Kimodo")


def set_drive(drive):
    path = _location_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"root": drive_root(drive)}, fh)


def chosen_root():
    """Install folder the artist chose, or '' if not chosen yet."""
    try:
        with open(_location_file(), encoding="utf-8") as fh:
            return json.load(fh).get("root", "")
    except (OSError, ValueError):
        return ""


def install_dir():
    root = chosen_root()
    if root:
        return root
    if _WIN:  # nothing chosen yet: the drive with the most free space
        drives = list_drives()
        return drive_root(drives[0][0] if drives else "C:\\")
    return _default_root()


_drive_cache = {"t": 0.0, "list": []}


def list_drives():
    """[(drive, free_gb, total_gb)] of writable fixed drives, most free first.
    Cached for 10 s (the panel asks on every redraw)."""
    if time.monotonic() - _drive_cache["t"] < 10.0:
        return _drive_cache["list"]
    out = []
    if _WIN:
        try:
            drives = os.listdrives()  # Python 3.12+
        except AttributeError:
            drives = [f"{c}:\\" for c in "CDEFGHIJKLMNOPQRSTUVWXYZ"]
        for d in drives:
            try:
                u = shutil.disk_usage(d)
            except OSError:
                continue  # empty card reader, DVD drive...
            out.append((d, u.free / 1e9, u.total / 1e9))
    else:
        home = os.path.expanduser("~")
        u = shutil.disk_usage(home)
        out.append((home, u.free / 1e9, u.total / 1e9))
    out.sort(key=lambda x: -x[1])
    _drive_cache.update(t=time.monotonic(), list=out)
    return out


def env_python():
    d = os.path.join(install_dir(), "env")
    return os.path.join(d, "Scripts", "python.exe") if _WIN else os.path.join(d, "bin", "python")


def _uv_exe():
    return os.path.join(install_dir(), "uv", "uv.exe" if _WIN else "uv")


def log_path():
    return os.path.join(install_dir(), "install_log.txt")


def server_log_path():
    return os.path.join(install_dir(), "server_log.txt")


def _ready_file():
    return os.path.join(install_dir(), "ready.json")


def read_ready():
    try:
        with open(_ready_file(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def hf_home():
    """Hugging Face cache + token, inside our folder (the models go on the
    chosen drive too). The server and the downloader get it as HF_HOME."""
    return os.path.join(install_dir(), "huggingface")


def hf_env():
    return {"HF_HOME": hf_home()}


def _token_file():
    return os.path.join(hf_home(), "token")


def saved_token():
    tok = os.environ.get("HF_TOKEN", "").strip()
    if tok:
        return tok
    try:
        with open(_token_file(), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def save_token(token):
    path = _token_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(token.strip())


# ============================================================================
# Small helpers
# ============================================================================

def _log(text):
    try:
        os.makedirs(install_dir(), exist_ok=True)
        with open(log_path(), "a", encoding="utf-8") as fh:
            fh.write(text.rstrip("\n") + "\n")
    except OSError:
        pass


class _Stop(Exception):
    """Install stopped; state['error'] / state['need'] says why."""


def _fail(msg, need=""):
    state["error"] = "" if need else msg
    state["need"] = need
    state["detail"] = msg
    _log("STOP: " + msg)
    raise _Stop(msg)


def _set_progress(step_id, part=0.0):
    done = 0
    for sid, _label, w in STEPS:
        if sid == step_id:
            state["fraction"] = (done + w * max(0.0, min(1.0, part))) / _TOTAL
            return
        done += w


def _no_window():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if _WIN else {}


def _run(args, step_id, env=None, ok_codes=(0,)):
    """Run a command, stream its output to the log and the panel."""
    _log("$ " + " ".join(f'"{a}"' if " " in a else a for a in args))
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=full_env, text=True, encoding="utf-8", errors="replace",
                            **_no_window())
    state["proc"] = proc
    tail = []
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            _log(line)
            tail = (tail + [line])[-15:]
            state["detail"] = line[-120:]
            if state["cancel"]:
                proc.kill()
                break
        proc.wait()
    finally:
        state["proc"] = None
    if state["cancel"]:
        _fail("Stopped.")
    return proc.returncode in ok_codes, "\n".join(tail)


def _py_ok(code):
    """True if the env's Python runs `code` without error."""
    py = env_python()
    if not os.path.isfile(py):
        return False
    try:
        r = subprocess.run([py, "-c", code], capture_output=True, timeout=180, **_no_window())
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _download(url, dest, step_id):
    _log(f"download {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "AranTools-Installer"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            fh.write(chunk)
            got += len(chunk)
            if total:
                _set_progress(step_id, got / total)
            if state["cancel"]:
                _fail("Stopped.")


def _dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


# ============================================================================
# GPU
# ============================================================================

def detect_gpu():
    """{'name', 'vram_mb', 'cuda': (major, minor) or None} or None (no NVIDIA)."""
    exe = shutil.which("nvidia-smi")
    if exe is None and _WIN:
        cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        exe = cand if os.path.isfile(cand) else None
    if exe is None:
        return None
    try:
        q = subprocess.run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=20, **_no_window())
        full = subprocess.run([exe], capture_output=True, text=True, timeout=20, **_no_window())
    except (OSError, subprocess.SubprocessError):
        return None
    if q.returncode != 0 or not q.stdout.strip():
        return None
    best = None
    for line in q.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        try:
            gpu = {"name": parts[0], "vram_mb": int(float(parts[1]))}
        except (IndexError, ValueError):
            continue
        if best is None or gpu["vram_mb"] > best["vram_mb"]:
            best = gpu
    if best is None:
        return None
    m = re.search(r"CUDA Version:\s*(\d+)\.(\d+)", full.stdout or "")
    best["cuda"] = (int(m.group(1)), int(m.group(2))) if m else None
    return best


def torch_indexes(cuda):
    """Wheel indexes to try for a driver that supports CUDA `cuda`."""
    if cuda is None:
        return [i for _v, i in _TORCH_INDEXES[1:]]
    return [i for v, i in _TORCH_INDEXES if cuda >= v]


# ============================================================================
# Hugging Face (plain HTTP, works before the env exists)
# ============================================================================

def check_hf(token):
    """'ok' | 'no_token' | 'bad_token' | 'no_access' | 'offline'"""
    if not token:
        return "no_token"
    hdr = {"Authorization": f"Bearer {token}", "User-Agent": "AranTools-Installer"}
    try:
        req = urllib.request.Request("https://huggingface.co/api/whoami-v2", headers=hdr)
        urllib.request.urlopen(req, timeout=20).close()
    except urllib.error.HTTPError as exc:
        return "bad_token" if exc.code in (401, 403) else "offline"
    except (urllib.error.URLError, OSError):
        return "offline"
    try:
        url = f"https://huggingface.co/{LLAMA_REPO}/resolve/main/config.json"
        req = urllib.request.Request(url, headers=hdr, method="HEAD")
        urllib.request.urlopen(req, timeout=20).close()
        return "ok"
    except urllib.error.HTTPError as exc:
        return "no_access" if exc.code in (401, 403) else "offline"
    except (urllib.error.URLError, OSError):
        return "offline"


# ============================================================================
# Steps
# ============================================================================

def _step_gpu(ctx):
    gpu = detect_gpu()
    if gpu is None:
        _fail("No NVIDIA graphics card was found (or its driver is missing). "
              "Kimodo needs an NVIDIA card. If you have one, update its driver "
              "from nvidia.com and press Install again.", need="gpu")
    ctx["gpu"] = gpu
    cuda = gpu["cuda"]
    state["detail"] = (f"{gpu['name']}, {gpu['vram_mb'] / 1024:.0f} GB"
                       + (f", CUDA {cuda[0]}.{cuda[1]}" if cuda else ""))
    _log("GPU: " + state["detail"])
    if cuda is not None and cuda < (11, 8):
        _fail("Your NVIDIA driver is too old for PyTorch. Update it from "
              "nvidia.com (GeForce Experience or the NVIDIA App) and press Install again.",
              need="gpu")


def _step_disk(ctx):
    os.makedirs(install_dir(), exist_ok=True)
    os.makedirs(hf_home(), exist_ok=True)
    need = NEED_FREE_GB
    if os.path.isfile(env_python()):
        need -= 8.0  # Python + PyTorch + Kimodo already there
    if os.path.isdir(os.path.join(hf_home(), "hub")):
        need -= min(MODELS_GB, _dir_size(os.path.join(hf_home(), "hub")) / 1e9)
    free = shutil.disk_usage(hf_home()).free / 1e9
    if free < need:
        _fail(f"Not enough free disk space: about {need:.0f} GB is needed and "
              f"{free:.0f} GB is free on {os.path.splitdrive(install_dir())[0] or install_dir()}. "
              "Free some space or pick another drive, then press Install again.")


def _step_uv(ctx):
    if os.path.isfile(_uv_exe()):
        return
    folder = os.path.dirname(_uv_exe())
    os.makedirs(folder, exist_ok=True)
    if _WIN:
        asset = "uv-x86_64-pc-windows-msvc.zip"
    elif sys.platform == "darwin":
        asset = "uv-aarch64-apple-darwin.tar.gz"
    else:
        asset = "uv-x86_64-unknown-linux-gnu.tar.gz"
    url = "https://github.com/astral-sh/uv/releases/latest/download/" + asset
    tmp = os.path.join(folder, asset)
    _download(url, tmp, "uv")
    name = os.path.basename(_uv_exe())
    if asset.endswith(".zip"):
        with zipfile.ZipFile(tmp) as z:
            for member in z.namelist():
                if os.path.basename(member) in (name, "uvx.exe"):
                    with z.open(member) as src, open(os.path.join(folder, os.path.basename(member)), "wb") as dst:
                        shutil.copyfileobj(src, dst)
    else:
        with tarfile.open(tmp) as t:
            for member in t.getmembers():
                if os.path.basename(member.name) == name:
                    with t.extractfile(member) as src, open(_uv_exe(), "wb") as dst:
                        shutil.copyfileobj(src, dst)
        os.chmod(_uv_exe(), 0o755)
    os.remove(tmp)
    if not os.path.isfile(_uv_exe()):
        _fail("Could not unpack uv. See the install log.")


def _uv_env():
    # keep uv's own Python + cache inside our folder
    return {"UV_PYTHON_INSTALL_DIR": os.path.join(install_dir(), "python"),
            "UV_CACHE_DIR": os.path.join(install_dir(), "uv_cache")}


def _step_python(ctx):
    if os.path.isfile(env_python()):
        return
    ok, tail = _run([_uv_exe(), "venv", "--python", "3.10", "--seed",
                     "--python-preference", "only-managed",  # never the PC's own Python
                     os.path.join(install_dir(), "env")], "python", env=_uv_env())
    if not ok or not os.path.isfile(env_python()):
        _fail("Could not make the Python environment. See the install log.\n" + tail[-300:])


def _step_torch(ctx):
    if _py_ok("import torch, sys; sys.exit(0 if torch.cuda.is_available() else 1)"):
        return
    gpu = ctx.get("gpu") or {}
    last = ""
    for idx in torch_indexes(gpu.get("cuda")):
        state["detail"] = f"PyTorch ({idx}), a big download, please wait..."
        ok, tail = _run([_uv_exe(), "pip", "install", "--python", env_python(),
                         "--reinstall-package", "torch",
                         "torch", "--index-url", "https://pypi.org/simple",
                         # uv prefers --extra-index-url, so torch comes from the CUDA index
                         "--extra-index-url", f"https://download.pytorch.org/whl/{idx}"],
                        "torch", env=_uv_env())
        last = tail
        if ok and _py_ok("import torch, sys; sys.exit(0 if torch.cuda.is_available() else 1)"):
            ctx["torch_index"] = idx
            return
        _log(f"torch {idx}: not usable, trying the next one")
    _fail("PyTorch could not use your graphics card. Updating the NVIDIA driver "
          "usually fixes this; then press Install again.\n" + last[-300:])


def _step_kimodo(ctx):
    if _py_ok("import kimodo, bvhio, huggingface_hub"):
        return
    # Kimodo's setup.py also compiles a small C++ module (motion_correction,
    # the optional foot-skate clean-up) with CMake + a C++ compiler, which
    # an artist's PC doesn't have. Kimodo's own switch skips it; the server
    # then simply runs without that clean-up.
    ok, tail = _run([_uv_exe(), "pip", "install", "--python", env_python(),
                     "https://github.com/nv-tlabs/kimodo/archive/refs/heads/main.zip"],
                    "kimodo", env=dict(_uv_env(), SKIP_MOTION_CORRECTION_IN_SETUP="1"))
    if not ok or not _py_ok("import kimodo, bvhio, huggingface_hub"):
        _fail("Kimodo could not be installed. See the install log.\n" + tail[-300:])


def _step_token(ctx):
    token = (ctx.get("token") or "").strip()
    if token:
        save_token(token)
    token = token or saved_token()
    res = check_hf(token)
    if res == "ok":
        return
    if res == "no_token":
        _fail("Paste your Hugging Face token (steps 1-3 below), then press Install again.",
              need="token")
    if res == "bad_token":
        _fail("That Hugging Face token doesn't work. Make a new one (step 3), paste it "
              "and press Install again.", need="token")
    if res == "no_access":
        _fail("Your Hugging Face account doesn't have Llama 3 access yet. Do step 2 "
              "(press Agree on the Llama 3 page). Meta usually approves it within "
              "minutes to a few hours and sends you an email; then press Install again.",
              need="access")
    _fail("Hugging Face can't be reached. Check the internet connection and press "
          "Install again.")


def _models_marker():
    return os.path.join(install_dir(), "models_ok")


def _step_models(ctx):
    if os.path.isfile(_models_marker()):
        return
    hub = os.path.join(hf_home(), "hub")
    start = _dir_size(hub) / 1e9 if os.path.isdir(hub) else 0.0
    stop_watch = threading.Event()

    def watch():
        while not stop_watch.wait(3.0):
            now = _dir_size(hub) / 1e9 if os.path.isdir(hub) else 0.0
            _set_progress("models", min(0.99, now / MODELS_GB))
            state["detail"] = f"Downloaded {now:.1f} of ~{MODELS_GB:.0f} GB"

    threading.Thread(target=watch, daemon=True).start()
    try:
        ok, tail = _run([env_python(), os.path.join(_BACKEND, "download_models.py"),
                         "--model", ctx.get("model") or "kimodo-soma-rp"],
                        "models", env=dict(hf_env(), HF_HUB_DISABLE_PROGRESS_BARS="1"))
    finally:
        stop_watch.set()
    _log(f"hub size before: {start:.1f} GB")
    if not ok:
        if "GatedRepo" in tail or "403" in tail or "401" in tail:
            _fail("Hugging Face refused the Llama 3 download: the access isn't "
                  "approved yet. Press Install again once Meta's email arrives.", need="access")
        _fail("The model download stopped. Press Install again to continue "
              "where it left off.\n" + tail[-300:])
    with open(_models_marker(), "w", encoding="utf-8") as fh:
        fh.write(time.strftime("%Y-%m-%d %H:%M"))


def _step_verify(ctx):
    if not _py_ok("import torch, kimodo, bvhio, sys; sys.exit(0 if torch.cuda.is_available() else 1)"):
        _fail("The final check failed. See the install log.")
    gpu = ctx.get("gpu") or detect_gpu() or {}
    ready = {
        "python": env_python(),
        "gpu": gpu.get("name", ""),
        "vram_mb": gpu.get("vram_mb", 0),
        "text_encoder_cpu": gpu.get("vram_mb", 0) < VRAM_FULL_GPU_MB,
        "torch_index": ctx.get("torch_index", ""),
        "date": time.strftime("%Y-%m-%d %H:%M"),
    }
    with open(_ready_file(), "w", encoding="utf-8") as fh:
        json.dump(ready, fh, indent=1)
    state["result"] = ready


_STEP_FUNCS = {
    "gpu": _step_gpu, "disk": _step_disk, "uv": _step_uv, "python": _step_python,
    "torch": _step_torch, "kimodo": _step_kimodo, "token": _step_token,
    "models": _step_models, "verify": _step_verify,
}


def _worker(ctx):
    try:
        _log("=" * 60 + "\n" + time.strftime("Install started %Y-%m-%d %H:%M:%S"))
        for sid, label, _w in STEPS:
            state["step"] = sid
            state["detail"] = label + "..."
            _set_progress(sid, 0.0)
            _STEP_FUNCS[sid](ctx)
            state["done"].append(sid)
            _set_progress(sid, 1.0)
        state["step"] = ""
        state["fraction"] = 1.0
        state["detail"] = "Kimodo is installed."
        _log("Install finished")
    except _Stop:
        pass
    except Exception as exc:  # anything unexpected: say it plainly, keep the details in the log
        import traceback
        _log(traceback.format_exc())
        state["error"] = f"Something went wrong ({type(exc).__name__}: {exc}). See the install log."
    finally:
        state["running"] = False
        state["proc"] = None


def start(token="", model="kimodo-soma-rp", drive=""):
    if state["running"]:
        return False
    if drive:
        set_drive(drive)
    state.update(running=True, cancel=False, step="", done=[], fraction=0.0,
                 detail="Starting...", error="", need="", result=None)
    threading.Thread(target=_worker, args=({"token": token, "model": model},),
                     daemon=True).start()
    return True


def cancel():
    state["cancel"] = True
    proc = state.get("proc")
    if proc is not None:
        try:
            proc.kill()
        except OSError:
            pass
