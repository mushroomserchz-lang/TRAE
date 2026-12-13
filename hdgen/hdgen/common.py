"""Shared building blocks for HD-Gen reference implementation."""
from __future__ import annotations

import math

import torch
import torch.nn as nn
import torch.nn.functional as F


def timestep_embedding(t: torch.Tensor, dim: int, max_period: float = 10000.0) -> torch.Tensor:
    """Sinusoidal embedding for a *per-token* time vector. t: (N,) -> (N, dim)."""
    half = dim // 2
    freqs = torch.exp(
        -math.log(max_period) * torch.arange(half, dtype=torch.float32, device=t.device) / half
    )
    args = t.float()[:, None] * freqs[None] * 1000.0
    return torch.cat([torch.cos(args), torch.sin(args)], dim=-1)


class Block(nn.Module):
    """Pre-LN transformer block with optional cross-attention and adaLN conditioning."""

    def __init__(self, d: int, heads: int, cond_dim: int | None = None, cross: bool = False):
        super().__init__()
        self.n1 = nn.LayerNorm(d, elementwise_affine=False)
        self.attn = Attention(d, heads)
        self.n2 = nn.LayerNorm(d, elementwise_affine=False)
        self.mlp = nn.Sequential(nn.Linear(d, 4 * d), nn.GELU(), nn.Linear(4 * d, d))
        self.cross = cross
        if cross:
            self.nx = nn.LayerNorm(d, elementwise_affine=False)
            self.xattn = Attention(d, heads)
        self.cond_dim = cond_dim
        if cond_dim is not None:
            self.ada = nn.Sequential(nn.SiLU(), nn.Linear(cond_dim, 6 * d if cross else 4 * d))
            nn.init.zeros_(self.ada[-1].weight)
            nn.init.zeros_(self.ada[-1].bias)

    def forward(self, x, cond=None, ctx=None, mask=None):
        """x: (B,N,D). cond: (B,cond_dim) adaLN modulation. ctx: (B,M,D) cross-attention memory."""
        s1 = g1 = s2 = g2 = sx = gx = None
        if self.cond_dim is not None and cond is not None:
            mods = self.ada(cond)
            if self.cross:
                s1, g1, sx, gx, s2, g2 = mods.chunk(6, dim=-1)
            else:
                s1, g1, s2, g2 = mods.chunk(4, dim=-1)

        def modulated(norm, shift):
            h = norm(x)
            return h * (1 + shift[:, None]) if shift is not None else h

        x = x + (g1[:, None] if g1 is not None else 1.0) * self.attn(modulated(self.n1, s1), mask=mask)
        if self.cross and ctx is not None:
            x = x + (gx[:, None] if gx is not None else 1.0) * self.xattn(modulated(self.nx, sx), kv=ctx)
        x = x + (g2[:, None] if g2 is not None else 1.0) * self.mlp(modulated(self.n2, s2))
        return x


class Attention(nn.Module):
    def __init__(self, d: int, heads: int):
        super().__init__()
        self.h = heads
        self.qkv = nn.Linear(d, 3 * d)
        self.proj = nn.Linear(d, d)

    def forward(self, x, kv=None, mask=None):
        B, N, D = x.shape
        src = x if kv is None else kv
        q = self.qkv(x)[:, :, :D]
        k, v = self.qkv(src).chunk(3, dim=-1)[1:]
        q, k, v = (t.view(B, -1, self.h, D // self.h).transpose(1, 2) for t in (q, k, v))
        o = F.scaled_dot_product_attention(q, k, v, attn_mask=mask)
        return self.proj(o.transpose(1, 2).reshape(B, N, D))


class _SignSTE(torch.autograd.Function):
    """sign() forward, identity backward.

    A tanh-based surrogate (grad = 1 - tanh^2) dies once the logits saturate, which is exactly
    what a rate penalty pushes them to do: the bits freeze and can never be revived. The identity
    estimator keeps the bit-planes trainable under rate pressure.
    """

    @staticmethod
    def forward(ctx, x):
        return torch.sign(x)

    @staticmethod
    def backward(ctx, g):
        return g


def binarize(logits: torch.Tensor, mode: str = "ste") -> torch.Tensor:
    """Bit-plane binarization. mode: ste | hard | soft | sample."""
    if mode == "hard":
        return torch.sign(logits)
    if mode == "soft":
        return torch.tanh(logits)
    if mode == "sample":
        return torch.where(torch.rand_like(logits) < torch.sigmoid(logits), 1.0, -1.0)
    return _SignSTE.apply(logits)


def bernoulli_entropy(logits: torch.Tensor) -> torch.Tensor:
    """Differentiable entropy (in bits) of Bernoulli(sigmoid(logits))."""
    p = torch.sigmoid(logits).clamp(1e-6, 1 - 1e-6)
    return -(p * torch.log2(p) + (1 - p) * torch.log2(1 - p))
