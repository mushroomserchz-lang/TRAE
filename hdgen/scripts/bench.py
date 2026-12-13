"""Benchmark: measured toy numbers + analytic production-scale comparison.

Measured (this machine, CPU):
  * tokenizer rate-distortion curve: nominal bpp, entropy-coded bpp, PSNR vs token budget
  * generator/scheduler: rounds, active token-steps per image, compaction gain, latency
Analytic (no GPU here): token-steps per image for mainstream diffusion stacks vs HD-Gen.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hdgen.data import synth_batch
from hdgen.engine import HDGenEngine
from hdgen.generator import GenConfig, TokenAdaptiveGenerator, generate
from hdgen.tokenizer import ERBTokenizer, TokenizerConfig


def psnr(a, b):
    mse = ((a - b) ** 2).mean().item()
    return 10 * torch.log10(torch.tensor(4.0 / max(mse, 1e-12))).item()   # range [-1,1] -> peak 2


def rd_curve(tok, device, n=64):
    x, _, _ = synth_batch(n, tok.cfg.image_size, tok.cfg.n_classes, device=device, seed=4242, simple=True)
    rows = []
    for budget in sorted({b for b in (1, 2, 4, 8, tok.cfg.max_tokens) if b <= tok.cfg.max_tokens}):
        with torch.no_grad():
            bits, gate, _, _ = tok.encode(x)
            keep = tok.keep_from_budget(gate, budget=budget)
            rec = tok.decode(bits, gate, keep)
            # entropy-coded rate: what an arithmetic coder pays with a context-free bit model
            coded = tok.coded_bits(bits, gate, keep).mean().item()
            nominal = keep.sum(-1).float().mean().item() * tok.cfg.bits
        px = tok.cfg.image_size ** 2
        rows.append({"tokens": budget, "nominal_bpp": nominal / px, "coded_bpp": coded / px,
                     "psnr": psnr(rec, x), "l1": (rec - x).abs().mean().item()})
    return rows


def engine_bench(model, tok, n_images=32, rounds=4, taus=(0.05, 0.1, 0.2, 0.4)):
    out = []
    for tau in taus:
        eng = HDGenEngine(model, tok, max_batch_tokens=1024)
        t0 = time.perf_counter()
        for i in range(n_images):
            eng.submit(cond=i % model.cfg.n_classes, tokens=model.cfg.max_tokens, rounds=rounds,
                       tau=tau, seed=i)
        done = eng.run()
        dt = time.perf_counter() - t0
        s = eng.summary()
        s.update({"tau": tau, "wall_s": dt, "img_per_s": n_images / dt,
                  "kept_tokens": sum(d.result[1] for d in done) / len(done)})
        out.append(s)
    return out


def analytic_table(hd_tokens=256, hd_rounds=2.0):
    """Token-steps per image at 1024x1024 (each token-step = one token through the network once)."""
    px = 1024 * 1024
    rows = [
        {"system": "SDXL/SD3-class diffusion (f8, 50 steps, CFG)",
         "tokens": 4096, "nfe": 50 * 2, "token_steps": 4096 * 100, "bpp": 4096 * 4 * 16 / px},
        {"system": "FLUX-class (f8, 28 steps, guidance-distilled)",
         "tokens": 4096, "nfe": 28, "token_steps": 4096 * 28, "bpp": 4096 * 4 * 16 / px},
        {"system": "SANA-class (f32 deep-compression AE, 20 steps, CFG)",
         "tokens": 1024, "nfe": 40, "token_steps": 1024 * 40, "bpp": 1024 * 32 * 16 / px},
        {"system": "1-step distilled diffusion (f8, 1 NFE)",
         "tokens": 4096, "nfe": 1, "token_steps": 4096, "bpp": 4096 * 4 * 16 / px},
        {"system": "TiTok-style AR (32 tokens @256px, ~32 steps)",
         "tokens": 32, "nfe": 32, "token_steps": 32 * 32, "bpp": 32 * 12 / (256 * 256)},
        {"system": f"HD-Gen (this work, {hd_tokens} tokens, {hd_rounds} avg rounds, adaptive)",
         "tokens": hd_tokens, "nfe": hd_rounds, "token_steps": int(hd_tokens * hd_rounds),
         "bpp": hd_tokens * 16 / px},
    ]
    base = rows[0]["token_steps"]
    for r in rows:
        r["vs_sdxl"] = base / r["token_steps"]
    return rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ckpt", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ckpt", "hdgen_toy.pt"))
    p.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "results", "bench.json"))
    args = p.parse_args()
    torch.set_num_threads(2)
    device = "cpu"
    if os.path.exists(args.ckpt):
        ck = torch.load(args.ckpt, map_location=device, weights_only=False)
        tok = ERBTokenizer(TokenizerConfig(**ck["tcfg"]))
        tok.load_state_dict(ck["tok"])
        model = TokenAdaptiveGenerator(GenConfig(**ck["gcfg"]))
        model.load_state_dict(ck["gen"])
        trained = True
    else:
        tok, model, trained = ERBTokenizer(TokenizerConfig()), TokenAdaptiveGenerator(GenConfig()), False
    tok.eval(), model.eval()

    rd = rd_curve(tok, device)
    print("== tokenizer rate-distortion (toy, measured; dataset entropy = log2(81) = 6.34 bits) ==")
    print(f"{'tokens':>7} {'nominal bpp':>12} {'coded bpp':>10} {'coded bits':>12} {'PSNR':>7} {'L1':>7}")
    for r in rd:
        print(f"{r['tokens']:>7} {r['nominal_bpp']:>12.4f} {r['coded_bpp']:>10.4f} "
              f"{r['coded_bpp'] * tok.cfg.image_size ** 2:>12.2f} {r['psnr']:>7.2f} {r['l1']:>7.4f}")

    eb = engine_bench(model, tok)
    print("\n== engine (toy, measured): tau is the runtime speed/quality knob ==")
    print(f"{'tau':>5} {'rounds/img':>11} {'tok-steps/img':>13} {'compaction':>11} {'kept tok':>9} {'img/s':>7}")
    for s in eb:
        print(f"{s['tau']:>5.2f} {s['avg_rounds_per_image']:>11.2f} {s['token_steps_per_image']:>13.1f} "
              f"{s['compaction_gain']:>11.2f} {s['kept_tokens']:>9.1f} {s['img_per_s']:>7.1f}")

    an = analytic_table()
    print("\n== analytic token-steps per 1024x1024 image ==")
    print(f"{'system':<58} {'tokens':>7} {'NFE':>6} {'token-steps':>12} {'speedup':>8}")
    for r in an:
        print(f"{r['system']:<58} {r['tokens']:>7} {r['nfe']:>6.1f} {r['token_steps']:>12} {r['vs_sdxl']:>7.0f}x")

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump({"trained": trained, "rd_curve": rd, "engine": eb, "analytic": an}, f, indent=2)
    print(f"\nsaved -> {args.out} (trained={trained})")


if __name__ == "__main__":
    main()
