"""Kimodo motion server for Aran Tools (Blender add-on).

Run this with the Python of the environment where NVIDIA Kimodo is
installed (it needs PyTorch and, in practice, an NVIDIA GPU). It is NOT
imported by Blender: Blender's own Python can't run Kimodo, so the add-on
talks to this small HTTP server instead.

    python kimodo_server.py --port 9560 --model kimodo-soma-rp

The model is loaded once, in the background, so every prompt after the
first one only pays for the diffusion itself.

Endpoints (JSON):
    GET  /health   -> {"ok": true, "state": "loading"|"ready"|"error",
                       "model": str, "fps": float, "error": str}
    POST /generate {"prompt": str, "duration": float|str, "num_samples": int,
                    "seed": int|null, "diffusion_steps": int,
                    "postprocess": bool,
                    "keyframes": [{"frame": int, "joints": {name: [x, y, z]}}]}
                   keyframes (optional): full-body poses the motion must hit,
                   Kimodo frame index (model fps from 0) and global joint
                   positions in metres, Y up (Kimodo's own space)
                -> {"fps": float, "bvh": [str, ...], "texts": [...],
                    "seconds": float}

The BVH files use the SOMA 77-joint skeleton with a standard T-pose rest
pose, in centimetres, Y up (Kimodo's own BVH exporter).

Only the standard library is used besides Kimodo and its dependencies.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_state = {
    "state": "loading",
    "error": "",
    "model": None,
    "model_name": "",
    "fps": 30.0,
    "device": "cpu",
    "foot_fix": False,   # motion_correction (C++) installed?
}
_gen_lock = threading.Lock()
_last_used = [time.time()]  # last generate (health checks don't count)

# ----------------------------------------------------------------------------
# Progress for Blender's bar. Real numbers where there are some (the
# diffusion steps, read from Kimodo's own tqdm bar on stderr), learned time
# estimates where there aren't (model load, Llama text encoding).
# ----------------------------------------------------------------------------
_prog = {"phase": "", "fraction": 0.0, "t0": 0.0, "steps": 0, "step": 0,
         "first_step_t": 0.0}
_TIMES_FILE = os.path.join(tempfile.gettempdir(), "kimodo_server_times.json")
_times = {"load": 360.0, "encode": 20.0}
try:
    with open(_TIMES_FILE, encoding="utf-8") as _fh:
        _times.update(json.load(_fh))
except (OSError, ValueError):
    pass


def _save_times():
    try:
        with open(_TIMES_FILE, "w", encoding="utf-8") as fh:
            json.dump(_times, fh)
    except OSError:
        pass


class _TqdmTee:
    """Forward stderr untouched, and pick 'n/total [' out of tqdm bars."""
    _rx = re.compile(r"(\d+)/(\d+) \[")

    def __init__(self, stream):
        self._s = stream

    def write(self, text):
        if _prog["phase"] in ("encoding", "diffusing") and _prog["steps"]:
            for m in self._rx.finditer(text):
                cur, tot = int(m.group(1)), int(m.group(2))
                if tot == _prog["steps"]:
                    if _prog["phase"] == "encoding":
                        _prog["phase"] = "diffusing"
                        _prog["first_step_t"] = time.time()
                    _prog["step"] = max(_prog["step"], cur) if cur else cur
        return self._s.write(text)

    def __getattr__(self, name):
        return getattr(self._s, name)


def _progress():
    """(phase, 0..1) for /health."""
    ph = _prog["phase"]
    el = time.time() - _prog["t0"]
    if ph == "loading":
        return ph, min(0.97, el / max(1.0, _times["load"]))
    if ph == "encoding":  # 0 .. 0.6 on the learned time
        return ph, 0.6 * min(0.97, el / max(1.0, _times["encode"]))
    if ph == "diffusing":
        return ph, 0.6 + 0.35 * (_prog["step"] / max(1, _prog["steps"]))
    if ph == "exporting":
        return ph, 0.97
    return ph, 0.0


def _load(model_name):
    _prog.update(phase="loading", t0=time.time())
    try:
        import torch
        from kimodo import load_model

        try:
            import motion_correction  # noqa: F401  optional C++ module
            _state["foot_fix"] = True
        except ImportError:
            print("[kimodo-server] motion_correction not installed: foot-skate "
                  "clean-up is off", flush=True)
        device = "cuda:0" if torch.cuda.is_available() else "cpu"
        _state["device"] = device
        print(f"[kimodo-server] device: {device}", flush=True)
        if device == "cpu":
            print("[kimodo-server] WARNING: no CUDA GPU found, generation will be very slow.",
                  flush=True)
        model, resolved = load_model(model_name, device=device, default_family="Kimodo",
                                     return_resolved_name=True)
        _state["model"] = model
        _state["model_name"] = resolved
        _state["fps"] = float(model.fps)
        _state["state"] = "ready"
        _times["load"] = time.time() - _prog["t0"]
        _save_times()
        _prog["phase"] = ""
        print(f"[kimodo-server] model ready: {resolved} ({model.fps} fps)", flush=True)
    except Exception as exc:  # report to Blender instead of dying silently
        _state["state"] = "error"
        _state["error"] = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()


def _texts_and_frames(prompt, duration, fps):
    """Same rule as kimodo_gen: sentences split on '.', one duration for all
    or one per sentence (space separated)."""
    texts = [t.strip() for t in prompt.split(".")]
    texts = [t + "." for t in texts if t]
    if not texts:
        raise ValueError("Empty prompt")
    duration = str(duration).strip()
    if " " in duration:
        parts = duration.split()
        if len(parts) != len(texts):
            raise ValueError("Give one duration, or one per sentence")
        frames = [max(2, int(float(d) * fps)) for d in parts]
    else:
        frames = [max(2, int(float(duration) * fps))] * len(texts)
    return texts, frames


def _keyframe_constraints(skeleton, keyframes, total_frames, device):
    """Full-body key poses from Blender -> Kimodo FullBodyConstraintSet."""
    if not keyframes:
        return []
    import torch
    from kimodo.constraints import FullBodyConstraintSet

    names = list(skeleton.bone_order_names)
    parents = skeleton.bone_parents
    idx, pos = [], []
    for item in keyframes:
        f = int(item.get("frame", -1))
        if not 0 <= f < total_frames or f in idx:
            continue
        joints = item.get("joints") or {}
        row = []
        for n in names:
            p, a = joints.get(n), n
            while p is None and parents.get(a) is not None:  # nearest parent
                a = parents[a]
                p = joints.get(a)
            if p is None:
                raise ValueError(f"key pose at frame {f} has no '{n}' joint")
            row.append([float(v) for v in p])
        idx.append(f)
        pos.append(row)
    if not idx:
        return []
    order = sorted(range(len(idx)), key=lambda i: idx[i])
    idx = [idx[i] for i in order]
    pos = [pos[i] for i in order]
    positions = torch.tensor(pos, dtype=torch.float32, device=device)
    # global rotations are not used by full-body constraints; identity
    rots = torch.eye(3, device=device).expand(len(idx), len(names), 3, 3).clone()
    print(f"[kimodo-server] {len(idx)} key poses: frames {idx}", flush=True)
    return [FullBodyConstraintSet(skeleton, torch.tensor(idx, device=device),
                                  positions, rots)]


def _generate(req):
    import torch
    from kimodo.exports.bvh import motion_to_bvh
    from kimodo.skeleton import SOMASkeleton30, global_rots_to_local_rots
    from kimodo.tools import seed_everything

    model = _state["model"]
    fps = _state["fps"]
    device = _state["device"]
    texts, frames = _texts_and_frames(req.get("prompt", ""), req.get("duration", 5.0), fps)
    n = max(1, min(8, int(req.get("num_samples", 1))))
    seed = req.get("seed")
    if seed is not None and int(seed) >= 0:
        seed_everything(int(seed))

    skeleton = model.skeleton
    if "somaskel" not in skeleton.name:
        raise RuntimeError("This server only exports SOMA models to BVH "
                           f"(loaded skeleton: {skeleton.name})")

    constraints = _keyframe_constraints(model.skeleton, req.get("keyframes") or [],
                                        sum(frames), device)
    steps = int(req.get("diffusion_steps", 100))
    _prog.update(phase="encoding", t0=time.time(), steps=steps, step=0, first_step_t=0.0)
    out = model(
        texts,
        frames,
        constraint_lst=constraints,
        num_denoising_steps=int(req.get("diffusion_steps", 100)),
        num_samples=n,
        multi_prompt=True,
        num_transition_frames=int(req.get("num_transition_frames", 5)),
        post_processing=bool(req.get("postprocess", True)) and _state["foot_fix"],
        return_numpy=True,
    )

    if isinstance(skeleton, SOMASkeleton30):
        skeleton = skeleton.somaskel77.to(device)

    if _prog["first_step_t"]:
        # learn how long the text encoding takes on this PC
        _times["encode"] = _prog["first_step_t"] - _prog["t0"]
        _save_times()
    _prog["phase"] = "exporting"
    bvhs = []
    for i in range(int(out["posed_joints"].shape[0])):
        joints_pos = torch.from_numpy(out["posed_joints"][i]).to(device)
        joints_rot = torch.from_numpy(out["global_rot_mats"][i]).to(device)
        local_rot = global_rots_to_local_rots(joints_rot, skeleton)
        root_pos = joints_pos[:, skeleton.root_idx, :]
        bvhs.append(motion_to_bvh(local_rot, root_pos, skeleton=skeleton, fps=fps,
                                  standard_tpose=True))
    return {"fps": fps, "bvh": bvhs, "texts": texts}


class _Handler(BaseHTTPRequestHandler):
    server_version = "KimodoForBlender/1.0"

    def _send(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print("[kimodo-server] " + fmt % args, flush=True)

    def do_GET(self):
        if self.path.rstrip("/") in ("", "/health"):
            self._send(200, {
                "ok": True,
                "state": _state["state"],
                "error": _state["error"],
                "model": _state["model_name"],
                "fps": _state["fps"],
                "device": _state["device"],
                "busy": _gen_lock.locked(),
                "foot_fix": _state["foot_fix"],
                "features": ["keyframes"],
                "phase": _progress()[0],
                "progress": round(_progress()[1], 3),
            })
        else:
            self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if self.path.rstrip("/") == "/shutdown":
            self._send(200, {"ok": True})
            print("[kimodo-server] shutdown asked by Blender", flush=True)
            threading.Timer(0.3, lambda: os._exit(0)).start()
            return
        if self.path.rstrip("/") != "/generate":
            self._send(404, {"ok": False, "error": "not found"})
            return
        if _state["state"] != "ready":
            self._send(503, {"ok": False, "error": f"model is {_state['state']} {_state['error']}"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception as exc:
            self._send(400, {"ok": False, "error": f"bad request: {exc}"})
            return
        t0 = time.time()
        try:
            with _gen_lock:  # one generation at a time on the GPU
                print(f"[kimodo-server] generate: {req.get('prompt')!r}", flush=True)
                try:
                    res = _generate(req)
                finally:
                    _prog["phase"] = ""
            _last_used[0] = time.time()
            res["ok"] = True
            res["seconds"] = round(time.time() - t0, 2)
            print(f"[kimodo-server] done in {res['seconds']} s", flush=True)
            self._send(200, res)
        except Exception as exc:
            traceback.print_exc()
            self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def main():
    ap = argparse.ArgumentParser(description="Kimodo motion server for Aran Tools")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9560)
    ap.add_argument("--model", default="kimodo-soma-rp",
                    help="Kimodo model name (SOMA models only), e.g. kimodo-soma-rp")
    ap.add_argument("--idle-hours", type=float, default=0.0,
                    help="Quit after this many hours without a generate, to free "
                         "the memory (0 = never)")
    args = ap.parse_args()

    if args.idle_hours > 0:
        def idle_watch():
            while True:
                time.sleep(60)
                if (_state["state"] != "loading" and not _gen_lock.locked()
                        and time.time() - _last_used[0] > args.idle_hours * 3600):
                    print("[kimodo-server] idle, quitting to free memory", flush=True)
                    os._exit(0)
        threading.Thread(target=idle_watch, daemon=True).start()

    if os.environ.get("TEXT_ENCODER_DEVICE"):
        print(f"[kimodo-server] TEXT_ENCODER_DEVICE={os.environ['TEXT_ENCODER_DEVICE']}", flush=True)
    sys.stderr = _TqdmTee(sys.stderr)
    threading.Thread(target=_load, args=(args.model,), daemon=True).start()
    httpd = ThreadingHTTPServer((args.host, args.port), _Handler)
    print(f"[kimodo-server] listening on http://{args.host}:{args.port} "
          f"(loading {args.model}...)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
