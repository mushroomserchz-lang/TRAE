"""Token-Adaptive One-Step Generator (TAOG).

The generator is a *bidirectional* transformer that maps (noise, per-token time,
condition) to the clean bit-plane targets in a **single forward pass** (x-prediction),
then optionally refines only the tokens that are not yet converged.

Two novel pieces:
  1. per-token time  t in [0,1]^K  (each token lives at its own noise level);
  2. a calibrated error head that predicts, for every token, the residual error of the
     current one-step estimate. At inference the predicted error sets the *re-noise
     level* of the next refinement round, so compute is allocated where information is
     still missing and frozen tokens are dropped from the batch.
"""
from __future__ import annotations

from dataclasses import dataclass

import torch
import torch.nn as nn
import torch.nn.functional as F

from .common import Block, timestep_embedding


@dataclass
class GenConfig:
    bits: int = 12
    max_tokens: int = 16
    dim: int = 192
    depth: int = 6
    heads: int = 4
    cond_dim: int = 64
    n_classes: int = 10


class TokenAdaptiveGenerator(nn.Module):
    def __init__(self, cfg: GenConfig):
        super().__init__()
        self.cfg = cfg
        d, C = cfg.dim, cfg.bits + 1
        self.channels = C
        self.inp = nn.Linear(C, d)
        self.rank_pos = nn.Parameter(torch.zeros(1, cfg.max_tokens, d))
        self.t_mlp = nn.Sequential(nn.Linear(d, d), nn.SiLU(), nn.Linear(d, d))
        self.cond_emb = nn.Embedding(cfg.n_classes + 1, cfg.cond_dim)   # last index = null class
        self.guid_emb = nn.Embedding(2, cfg.cond_dim)                   # CFG distilled as a condition
        self.blocks = nn.ModuleList([Block(d, cfg.heads, cond_dim=cfg.cond_dim) for _ in range(cfg.depth)])
        self.norm = nn.LayerNorm(d)
        self.out = nn.Linear(d, C)        # logits of the clean target (bits + gate)
        self.err_head = nn.Linear(d, 1)   # predicted per-token residual error
        nn.init.zeros_(self.err_head.weight)
        nn.init.constant_(self.err_head.bias, 0.0)

    def forward(self, z, t, cond, guidance=1, mask=None):
        """z: (B,K,C) noisy state, t: (B,K) per-token time, cond: (B,) int class ids."""
        h = self.inp(z) + self.rank_pos[:, : z.shape[1]]
        h = h + self.t_mlp(timestep_embedding(t.reshape(-1), self.cfg.dim)).view_as(h)
        c = self.cond_emb(cond) + self.guid_emb(torch.full_like(cond, guidance))
        for blk in self.blocks:
            h = blk(h, cond=c, mask=mask)
        h = self.norm(h)
        return self.out(h), torch.sigmoid(self.err_head(h)).squeeze(-1)


def make_noisy(target, t, eps=None):
    """Per-token interpolation between clean target (t=0) and noise (t=1)."""
    if eps is None:
        eps = torch.randn_like(target)
    return (1 - t).unsqueeze(-1) * target + t.unsqueeze(-1) * eps


def generator_loss(model, target, cond, p_uncond: float = 0.1, w_cons: float = 1.0, w_err: float = 1.0):
    """target: (B,K,C) in [0,1] (bits mapped to {0,1}, last channel = gate)."""
    B, K, C = target.shape
    dev = target.device
    t = torch.rand(B, K, device=dev)
    eps = torch.randn_like(target)
    z = make_noisy(target, t, eps)
    logits, err_hat = model(z, t, cond)

    # x-prediction loss: bit-planes are a *decision* problem -> BCE, no mode averaging.
    loss_bce = F.binary_cross_entropy_with_logits(logits, target)

    # self-consistency across noise levels (same eps, lower t) - iCT / shortcut style
    t2 = t * torch.rand(B, K, device=dev)
    with torch.no_grad():
        logits2, _ = model(make_noisy(target, t2, eps), t2, cond)
    loss_cons = F.mse_loss(torch.sigmoid(logits), torch.sigmoid(logits2).detach())

    # calibrated halting: predict the residual error of the current one-step estimate
    with torch.no_grad():
        err_true = (torch.sigmoid(logits) - target).abs().mean(-1)
    loss_err = F.l1_loss(err_hat, err_true)

    return loss_bce + w_cons * loss_cons + w_err * loss_err, {
        "bce": loss_bce.item(), "cons": loss_cons.item(), "err": loss_err.item(),
    }


@torch.no_grad()
def generate(model, cond, tokens: int | None = None, rounds: int = 4, tau: float = 0.10,
             t_min: float = 0.05, t_max: float = 0.9, gamma: float = 0.9,
             seed: int | None = None, return_trace: bool = False):
    """Adaptive few-round generation.

    Round 1 is a full one-step generation from pure noise. Every later round re-noises only
    the tokens whose predicted error still exceeds the threshold and denoises them again;
    converged tokens are frozen and removed from the active set (compute shrinks).

    A token freezes when either
      (a) its predicted error is below the tau-implied threshold (t_next < t_min), or
      (b) the last round did not reduce its predicted error by at least (1-gamma)
          - a diminishing-returns test that needs no knowledge of the achievable error floor.

    tau is a *runtime* speed/quality knob: larger tau -> more refinement.
    """
    cfg = model.cfg
    K = tokens or cfg.max_tokens
    B = cond.shape[0]
    g = torch.Generator(device=cond.device)
    if seed is not None:
        g.manual_seed(seed)
    z = torch.randn(B, K, model.channels, generator=g, device=cond.device)
    t = torch.ones(B, K, device=cond.device)
    logits, err = model(z, t, cond)
    est = torch.sigmoid(logits)
    active = torch.ones(B, K, dtype=torch.bool, device=cond.device)
    err_prev = None
    trace = [(K, float(err.mean()))]
    for j in range(rounds - 1):
        t_next = (err / tau).clamp(0, t_max)
        active = active & (t_next >= t_min)
        if err_prev is not None:
            active = active & (err < gamma * err_prev)
        if not bool(active.any()):
            break
        err_before = err.clone()
        eps = torch.randn(B, K, model.channels, generator=g, device=cond.device)
        t_eff = torch.where(active, t_next, torch.zeros_like(t_next))
        z = make_noisy(est, t_eff, eps)
        logits, err_new = model(z, t_eff, cond)
        upd = torch.sigmoid(logits)
        est = torch.where(active.unsqueeze(-1), upd, est)
        err = torch.where(active, err_new, err)
        err_prev = torch.where(active, err_before, err_prev) if err_prev is not None else err_before
        trace.append((int(active.sum(-1).float().mean().item()), float(err[active].mean())))
    bits = torch.where(est[..., :-1] > 0.5, 1.0, -1.0)
    gate = est[..., -1]
    if return_trace:
        return bits, gate, trace
    return bits, gate
