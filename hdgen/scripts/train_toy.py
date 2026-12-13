"""End-to-end toy training of HD-Gen on procedural images (CPU friendly).

Stage 1: entropy-ranked bit-plane tokenizer (rate-distortion + random token budget).
Stage 2: token-adaptive one-step generator (x-prediction on bit-planes + calibrated error head).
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
from hdgen.generator import GenConfig, TokenAdaptiveGenerator, generate, generator_loss
from hdgen.tokenizer import ERBTokenizer, TokenizerConfig


def train_tokenizer(cfg: TokenizerConfig, steps: int, bs: int, lr: float, rate_target: float,
                    gate_target: float, w_aux: float, device, simple: bool = True):
    """Rate-distortion training with dual variables and a semantic anchor.

    Three forces, each of which fails alone (all three failure modes were observed here):
      * L_rec alone -> posterior collapse: the decoder ignores the code and predicts the dataset mean.
      * + rate floor (signed dual) -> the code becomes high-entropy *noise*: the entropy term is
        satisfied by random bits that carry no information about the image.
      * + semantic anchor (bits must predict scene attributes / class, REPA / VA-VAE style)
        -> the entropy is forced into *informative* directions, and reconstruction drops below
        the mean-prediction baseline.
    Rate and token count are then plain costs with explicit budgets, dual-ascent updated.
    """
    tok = ERBTokenizer(cfg).to(device)
    opt = torch.optim.AdamW(tok.parameters(), lr=lr, weight_decay=0.01)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=steps)
    lam_r = torch.tensor(0.0)
    lam_g = torch.tensor(0.0)
    dual_lr = 0.2
    t0 = time.perf_counter()
    with torch.no_grad():   # reference point: a decoder that ignores the code and predicts the mean
        xb, _, _ = synth_batch(256, cfg.image_size, cfg.n_classes, device=device, seed=777, simple=simple)
        m = xb.mean(0, keepdim=True)
        base = ((m - xb).abs().mean() + 0.5 * ((m - xb) ** 2).mean()).item()
    print(f"[tok] mean-prediction baseline (code ignored) = {base:.4f}")
    for step in range(steps):
        x, y, attrs = synth_batch(bs, cfg.image_size, cfg.n_classes, device=device, seed=step, simple=simple)
        budget = int(torch.randint(1, cfg.max_tokens + 1, (1,)).item())   # nested-budget training
        out = tok(x, budget=budget, attrs=attrs, labels=y)
        rate = out["rate_bits"]
        gate_sum = out["gate"].sum(-1).mean()
        loss = (out["loss_rec"] + w_aux * out["loss_aux"]
                + lam_r * (rate - rate_target) + lam_g * (gate_sum - gate_target))
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(tok.parameters(), 1.0)
        opt.step()
        sched.step()
        with torch.no_grad():   # dual ascent; multipliers stay non-negative (rate/tokens are costs)
            lam_r = (lam_r + dual_lr * (rate.detach() - rate_target) / max(rate_target, 1e-6)).clamp(0, 5)
            lam_g = (lam_g + dual_lr * (gate_sum.detach() - gate_target) / max(gate_target, 1e-6)).clamp(0, 5)
        if step % max(1, steps // 10) == 0 or step == steps - 1:
            with torch.no_grad():
                x, _, _ = synth_batch(64, cfg.image_size, cfg.n_classes, device=device, seed=999, simple=simple)
                full = tok(x, budget=cfg.max_tokens)
                half = tok(x, budget=max(1, cfg.max_tokens // 2))
            print(f"[tok {step:5d}/{steps}] rec={out['loss_rec'].item():.4f} aux={out['loss_aux'].item():.4f} "
                  f"rate={rate.item():6.1f}b (target {rate_target:.0f}) gate={gate_sum.item():.2f} "
                  f"(target {gate_target:.0f}) lam_r={lam_r.item():.3f} lam_g={lam_g.item():.3f} | "
                  f"rec@{cfg.max_tokens}tok={full['loss_rec'].item():.4f} "
                  f"rec@{max(1, cfg.max_tokens // 2)}tok={half['loss_rec'].item():.4f} "
                  f"| {time.perf_counter() - t0:.0f}s")
    return tok


def train_generator(cfg: GenConfig, tok: ERBTokenizer, steps: int, bs: int, lr: float, device,
                    simple: bool = True):
    model = TokenAdaptiveGenerator(cfg).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=0.01)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=steps)
    t0 = time.perf_counter()
    for step in range(steps):
        x, y, _ = synth_batch(bs, tok.cfg.image_size, tok.cfg.n_classes, device=device, seed=10000 + step,
                              simple=simple)
        with torch.no_grad():
            bits, gate, _, _ = tok.encode(x)
            target = torch.cat([(bits + 1) / 2, gate.unsqueeze(-1)], dim=-1)
        loss, parts = generator_loss(model, target, y)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        sched.step()
        if step % max(1, steps // 10) == 0 or step == steps - 1:
            print(f"[gen {step:5d}/{steps}] loss={loss.item():.4f} bce={parts['bce']:.4f} "
                  f"cons={parts['cons']:.4f} err={parts['err']:.4f} | {time.perf_counter() - t0:.0f}s")
    return model


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--steps-tok", type=int, default=600)
    p.add_argument("--steps-gen", type=int, default=800)
    p.add_argument("--bs", type=int, default=32)
    p.add_argument("--image-size", type=int, default=16)
    p.add_argument("--bits", type=int, default=8)
    p.add_argument("--tokens", type=int, default=8)
    p.add_argument("--n-classes", type=int, default=3)
    p.add_argument("--simple", type=int, default=1, help="1 = finite 81-image dataset (CPU tractable)")
    p.add_argument("--rate-target", type=float, default=-1.0, help="bits/image target; -1 = 0.6 * K * B")
    p.add_argument("--gate-target", type=float, default=-1.0, help="expected kept tokens; -1 = 0.7 * K")
    p.add_argument("--w-aux", type=float, default=1.0, help="weight of the semantic anchor loss")
    p.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ckpt"))
    p.add_argument("--dim", type=int, default=96)
    p.add_argument("--depth", type=int, default=3)
    p.add_argument("--gen-dim", type=int, default=128)
    p.add_argument("--gen-depth", type=int, default=4)
    args = p.parse_args()
    device = "cpu"
    torch.manual_seed(0)
    torch.set_num_threads(2)
    simple = bool(args.simple)

    tcfg = TokenizerConfig(image_size=args.image_size, bits=args.bits, max_tokens=args.tokens,
                           dim=args.dim, depth=args.depth, dec_dim=args.dim, dec_depth=args.depth,
                           n_classes=args.n_classes)
    gcfg = GenConfig(bits=args.bits, max_tokens=args.tokens, n_classes=args.n_classes,
                     dim=args.gen_dim, depth=args.gen_depth)
    print(f"tokenizer params: {sum(p.numel() for p in ERBTokenizer(tcfg).parameters()) / 1e6:.2f}M")
    rate_target = args.rate_target if args.rate_target > 0 else 0.6 * args.tokens * args.bits
    gate_target = args.gate_target if args.gate_target > 0 else 0.7 * args.tokens
    tok = train_tokenizer(tcfg, args.steps_tok, args.bs, 3e-4, rate_target, gate_target,
                          args.w_aux, device, simple)
    model = train_generator(gcfg, tok, args.steps_gen, args.bs, 3e-4, device, simple)

    os.makedirs(args.out, exist_ok=True)
    torch.save({"tok": tok.state_dict(), "gen": model.state_dict(),
                "tcfg": vars(tcfg), "gcfg": vars(gcfg)}, os.path.join(args.out, "hdgen_toy.pt"))

    # ---- qualitative check: decode a few generated samples ----
    from PIL import Image
    y = torch.arange(args.n_classes, device=device).repeat(4)[:10]
    bits, gate, trace = generate(model, y, rounds=4, tau=0.10, seed=0, return_trace=True)
    with torch.no_grad():
        imgs = tok.decode(bits, gate, gate > 0.5)
    grid = torch.cat([imgs[i] for i in range(imgs.shape[0])], dim=-1)
    arr = ((grid.clamp(-1, 1) + 1) * 127.5).permute(1, 2, 0).byte().numpy()
    Image.fromarray(arr).resize((arr.shape[1] * 4, arr.shape[0] * 4), Image.NEAREST).save(
        os.path.join(args.out, "samples.png"))
    used = (gate > 0.5).sum(-1).float().mean().item()
    print(json.dumps({"tokens_used_per_image": used, "refinement_trace(active,err)": trace,
                      "bpp": used * args.bits / args.image_size ** 2}, ensure_ascii=False))
    print(f"saved -> {args.out}")


if __name__ == "__main__":
    main()
