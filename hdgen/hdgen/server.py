"""HTTP server exposing HD-Gen behind OpenAI- and ollama-style endpoints.

    POST /v1/images/generations   {model, prompt, n, size, response_format, tau, rounds}
    POST /api/generate            {model, prompt, options:{tau, rounds}}      (ollama style)
    GET  /v1/models  /health

The toy checkpoint has no text encoder, so `prompt` is hashed into a class id; in the real
model this is where the text encoder stage is plugged in (see docs/ARCHITECTURE.md).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import threading
import time

import torch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PIL import Image

from .engine import HDGenEngine
from .generator import GenConfig, TokenAdaptiveGenerator
from .tokenizer import ERBTokenizer, TokenizerConfig

_LOCK = threading.Lock()
_STATE: dict = {}


def load(ckpt: str, max_batch_tokens: int = 4096):
    if os.path.exists(ckpt):
        ck = torch.load(ckpt, map_location="cpu", weights_only=False)
        tok = ERBTokenizer(TokenizerConfig(**ck["tcfg"]))
        tok.load_state_dict(ck["tok"])
        model = TokenAdaptiveGenerator(GenConfig(**ck["gcfg"]))
        model.load_state_dict(ck["gen"])
    else:
        tok, model = ERBTokenizer(TokenizerConfig()), TokenAdaptiveGenerator(GenConfig())
    tok.eval(), model.eval()
    _STATE.update(tok=tok, model=model, engine=HDGenEngine(model, tok, max_batch_tokens=max_batch_tokens),
                  n_classes=model.cfg.n_classes)


def _prompt_to_class(prompt: str, n_classes: int) -> int:
    return int(hashlib.sha256(prompt.encode()).hexdigest(), 16) % n_classes


def _to_png_b64(img: torch.Tensor) -> str:
    arr = ((img.squeeze(0).clamp(-1, 1) + 1) * 127.5).permute(1, 2, 0).byte().numpy()
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _generate(prompt: str, n: int, tau: float, rounds: int) -> tuple[list[str], dict]:
    eng: HDGenEngine = _STATE["engine"]
    cls = _prompt_to_class(prompt, _STATE["n_classes"])
    t0 = time.perf_counter()
    with _LOCK:
        reqs = [eng.submit(cond=cls, rounds=rounds, tau=tau, seed=None) for _ in range(n)]
        done = []
        while len(done) < n:
            done.extend(eng.step())
        stats = eng.summary()
    return [_to_png_b64(r.result[0]) for r in done], {
        "latency_s": round(time.perf_counter() - t0, 4),
        "rounds": [r.result[2] for r in done],
        "tokens_used": [r.result[1] for r in done],
        "engine": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in stats.items()},
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # keep the console quiet
        pass

    def _send(self, code: int, payload: dict):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/health"):
            return self._send(200, {"status": "ok"})
        if self.path.startswith("/v1/models"):
            return self._send(200, {"object": "list", "data": [
                {"id": "hdgen-1", "object": "model", "owned_by": "hdgen",
                 "architecture": "token-adaptive one-step bit-plane generator"}]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return self._send(400, {"error": "invalid json"})
        prompt = req.get("prompt", "")
        if self.path.startswith("/v1/images/generations"):
            n_img = int(req.get("n", 1))
            tau = float(req.get("tau", 0.1))
            rounds = int(req.get("rounds", 4))
            images, meta = _generate(prompt, n_img, tau, rounds)
            if req.get("response_format") == "url":
                return self._send(200, {"created": int(time.time()), "data": [{"url": "data:image/png;base64," + i}
                                                                              for i in images], "hdgen": meta})
            return self._send(200, {"created": int(time.time()),
                                    "data": [{"b64_json": i} for i in images], "hdgen": meta})
        if self.path.startswith("/api/generate"):
            opts = req.get("options", {})
            images, meta = _generate(prompt, int(opts.get("n", 1)), float(opts.get("tau", 0.1)),
                                     int(opts.get("rounds", 4)))
            return self._send(200, {"model": "hdgen-1", "created_at": int(time.time()),
                                    "image": images[0], "done": True, "hdgen": meta})
        return self._send(404, {"error": "not found"})


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ckpt", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ckpt", "hdgen_toy.pt"))
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8017)
    args = p.parse_args()
    torch.set_num_threads(2)
    load(args.ckpt)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"hdgen serving on http://{args.host}:{args.port}  (POST /v1/images/generations)")
    srv.serve_forever()


if __name__ == "__main__":
    main()
