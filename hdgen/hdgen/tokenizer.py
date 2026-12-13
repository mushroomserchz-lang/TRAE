"""Entropy-Ranked Bit-Plane Tokenizer (ERBT).

An image is mapped to a *variable-length*, *entropy-ranked* sequence of tokens.
Each token is a vector of B binary bit-planes plus one importance gate, so the
representation has no codebook and its rate is measured directly in bits/pixel.

  x -> E -> {bits_i in {-1,1}^B, gate_i in [0,1]}_{i=1..K_max}
  rank tokens by gate, keep the top-k / above-threshold ones  -> variable length K
  decoder D reconstructs x from the kept tokens only.

Rate-distortion objective:  L = L_rec + lambda_rate * rate(bits) + lambda_gate * gate_L1
"""
from __future__ import annotations

from dataclasses import dataclass

import torch
import torch.nn as nn
import torch.nn.functional as F

from .common import Block, binarize


@dataclass
class TokenizerConfig:
    image_size: int = 32
    patch: int = 4
    dim: int = 128
    depth: int = 4
    heads: int = 4
    bits: int = 12          # bit-planes per token
    max_tokens: int = 16    # K_max queries
    dec_dim: int = 128
    dec_depth: int = 4
    dec_heads: int = 4
    n_attrs: int = 9        # semantic anchor: scene attributes predicted from the bits
    n_classes: int = 10
    null_subtract: bool = True   # remove the decoder's free constant path (see decode)


class ERBTokenizer(nn.Module):
    def __init__(self, cfg: TokenizerConfig):
        super().__init__()
        self.cfg = cfg
        self.null_subtract = cfg.null_subtract
        self._null_cache = None
        d = cfg.dim
        g = cfg.image_size // cfg.patch
        self.grid = g

        # ---- encoder: image -> K_max 1D tokens ----
        self.patch = nn.Conv2d(3, d, cfg.patch, cfg.patch)
        self.pos = nn.Parameter(torch.zeros(1, g * g, d))
        self.enc_blocks = nn.ModuleList([Block(d, cfg.heads) for _ in range(cfg.depth)])
        self.queries = nn.Parameter(torch.randn(1, cfg.max_tokens, d) * 0.02)
        self.enc_x = nn.ModuleList([Block(d, cfg.heads, cross=True) for _ in range(2)])
        self.bit_head = nn.Linear(d, cfg.bits)
        self.gate_head = nn.Linear(d, 1)
        # semantic anchor: the *bits* must predict scene attributes / class (REPA / VA-VAE style).
        # Without it a rate floor buys high-entropy-but-meaningless bits and the decoder simply
        # ignores the code (reconstruction stays at the "predict the dataset mean" baseline).
        self.attr_head = nn.Linear(cfg.bits, cfg.n_attrs)
        self.cls_head = nn.Linear(cfg.bits, cfg.n_classes)

        # ---- decoder: kept tokens -> image ----
        dd = cfg.dec_dim
        self.tok_in = nn.Linear(cfg.bits + 1, dd)
        self.rank_pos = nn.Parameter(torch.zeros(1, cfg.max_tokens, dd))
        self.spatial_q = nn.Parameter(torch.zeros(1, g * g, dd))
        self.dec_blocks = nn.ModuleList([Block(dd, cfg.dec_heads, cross=True) for _ in range(cfg.dec_depth)])
        self.out_norm = nn.LayerNorm(dd)
        self.up = nn.Sequential(
            nn.Conv2d(dd, dd * 4, 3, 1, 1), nn.PixelShuffle(2), nn.GELU(),
            nn.Conv2d(dd, dd * 4, 3, 1, 1), nn.PixelShuffle(2), nn.GELU(),
            nn.Conv2d(dd, 3, 3, 1, 1),
        )

    # ------------------------------------------------------------------ encode
    def train(self, mode: bool = True):
        self._null_cache = None      # the null-code output changes with the weights
        return super().train(mode)

    def encode(self, x: torch.Tensor, hard: bool = True):
        B = x.shape[0]
        h = self.patch(x).flatten(2).transpose(1, 2) + self.pos
        for blk in self.enc_blocks:
            h = blk(h)
        q = self.queries.expand(B, -1, -1)
        for blk in self.enc_x:
            q = blk(q, ctx=h)
        bit_logits = self.bit_head(q)                      # (B,K,B)
        gate_logits = self.gate_head(q).squeeze(-1)        # (B,K)
        bits = binarize(bit_logits, "ste" if hard else "soft")
        gate = torch.sigmoid(gate_logits)
        return bits, gate, bit_logits, gate_logits

    # ------------------------------------------------------------------ decode
    def _decode_raw(self, bits: torch.Tensor, gate: torch.Tensor, keep_mask: torch.Tensor | None = None):
        B, K, _ = bits.shape
        w = gate if keep_mask is None else gate * keep_mask
        bits = bits * w.unsqueeze(-1)
        # entropy/importance ranking: most important token first
        order = torch.argsort(gate, dim=1, descending=True)
        bits = torch.gather(bits, 1, order.unsqueeze(-1).expand(-1, -1, bits.shape[-1]))
        w = torch.gather(w, 1, order)
        tok = self.tok_in(torch.cat([bits, w.unsqueeze(-1)], dim=-1))
        tok = tok + self.rank_pos[:, :K]
        q = self.spatial_q.expand(B, -1, -1)
        for blk in self.dec_blocks:
            q = blk(q, ctx=tok)
        g = self.grid
        feat = self.out_norm(q).transpose(1, 2).reshape(B, -1, g, g)
        return torch.tanh(self.up(feat))

    def decode(self, bits: torch.Tensor, gate: torch.Tensor, keep_mask: torch.Tensor | None = None):
        """bits: (B,K,B) in {-1,1}; gate: (B,K) in [0,1]; keep_mask: (B,K) bool.

        Two design points that decide whether the code is used at all:

        1. The gate is a *soft* multiplier on the token content, so a token with gate~0 carries no
           information even when it is not masked - this is what makes the gate a learnable
           importance ranking instead of an arbitrary permutation.
        2. The output of the *null code* is subtracted, which removes the decoder's free constant
           path (learned spatial queries + conv/MLP biases can otherwise fit the dataset mean
           without reading a single token). Without this the tokenizer collapses: we measured
           identical reconstruction for real, shuffled and all-zero codes. With it, an empty code
           decodes to exactly zero, so every bit of the image has to come through the code.
        """
        out = self._decode_raw(bits, gate, keep_mask)
        if not self.null_subtract:
            return out
        if self._null_cache is None or self.training:
            with torch.no_grad():
                z = torch.zeros(1, bits.shape[1], bits.shape[2], device=bits.device, dtype=bits.dtype)
                self._null_cache = self._decode_raw(z, torch.zeros(1, bits.shape[1], device=bits.device,
                                                                  dtype=gate.dtype))
        return out - self._null_cache

    # ------------------------------------------------------------------ budget
    @staticmethod
    def keep_from_budget(gate: torch.Tensor, budget: int | None = None, threshold: float | None = None):
        """Return a boolean keep-mask: top-`budget` tokens by gate, or all above `threshold`."""
        B, K = gate.shape
        if threshold is not None:
            return gate > threshold
        if budget is None or budget >= K:
            return torch.ones_like(gate, dtype=torch.bool)
        idx = torch.topk(gate, budget, dim=1).indices
        mask = torch.zeros_like(gate, dtype=torch.bool)
        return mask.scatter(1, idx, True)

    # ------------------------------------------------------------------ rate
    @staticmethod
    def marginal_bits(bits: torch.Tensor, w: torch.Tensor, eps: float = 1.0) -> torch.Tensor:
        """(K,B) empirical P(bit=+1) per token/bit position, gate-weighted over the batch.

        Laplace smoothing (eps pseudo-counts) is not cosmetic: without it the marginal degenerates
        when the gate collapses (0/0), the entropy becomes 0 *and its gradient vanishes*, so the
        rate floor can never pull the code out of the collapse. With smoothing a constant code
        still has non-zero entropy and a usable gradient, which is exactly the pressure needed.
        """
        ww = w.unsqueeze(-1)
        p1 = (((bits + 1) / 2) * ww).sum(0) + 0.5 * eps
        p1 = p1 / (ww.sum(0) + eps)
        return p1.clamp(1e-4, 1 - 1e-4)

    def rate_marginal(self, bits: torch.Tensor, gate: torch.Tensor, keep: torch.Tensor | None = None):
        """Rate (bits/image) an entropy coder pays with a context-free per-bit model.

        The per-image posterior entropy of the encoder is *not* a rate: it can be driven to zero
        by saturating the logits while the bits still carry information. The marginal entropy over
        the batch is the quantity that is actually billed by the coder, so it is what we optimise.
        """
        w = gate if keep is None else gate * keep
        p1 = self.marginal_bits(bits, w)
        ent = -(p1 * torch.log2(p1) + (1 - p1) * torch.log2(1 - p1))        # (K,B)
        return (ent.sum(-1) * w).sum(-1)                                    # (B,) bits per image

    def coded_bits(self, bits: torch.Tensor, gate: torch.Tensor, keep: torch.Tensor | None = None):
        """Actual code length per image under the same context-free bit model (cross-entropy)."""
        w = gate if keep is None else gate * keep
        p1 = self.marginal_bits(bits, w).detach()
        b01 = (bits + 1) / 2
        ce = -(b01 * torch.log2(p1) + (1 - b01) * torch.log2(1 - p1))        # (B,K,B)
        return (ce.sum(-1) * w).sum(-1)                                      # (B,)

    # ------------------------------------------------------------------ semantic anchor
    def aux_loss(self, bits: torch.Tensor, gate: torch.Tensor, attrs: torch.Tensor, labels: torch.Tensor):
        """Force the *code* (not the encoder features) to carry scene semantics."""
        w = gate / gate.sum(-1, keepdim=True).clamp_min(1e-6)
        pooled = (bits * w.unsqueeze(-1)).sum(1)                 # (B, bits)
        return F.mse_loss(self.attr_head(pooled), attrs) + F.cross_entropy(self.cls_head(pooled), labels)

    # ------------------------------------------------------------------ losses
    def forward(self, x: torch.Tensor, budget: int | None = None, threshold: float | None = None,
                attrs: torch.Tensor | None = None, labels: torch.Tensor | None = None):
        bits, gate, bit_logits, gate_logits = self.encode(x)
        keep = self.keep_from_budget(gate, budget, threshold)
        rec = self.decode(bits, gate, keep)
        rate = self.rate_marginal(bits, gate, keep).mean()              # bits per image
        loss = F.l1_loss(rec, x) + 0.5 * F.mse_loss(rec, x)
        out = {"rec": rec, "loss_rec": loss, "rate_bits": rate,
               "keep": keep, "bits": bits, "gate": gate}
        if attrs is not None and labels is not None:
            out["loss_aux"] = self.aux_loss(bits, gate, attrs, labels)
        return out

    def bits_per_pixel(self, x: torch.Tensor, budget: int | None = None) -> float:
        """Nominal bpp = kept tokens x B / pixels (the number usually reported in the literature)."""
        with torch.no_grad():
            out = self.forward(x, budget=budget)
            used = out["keep"].sum(-1).float().mean()
            return float(used * self.cfg.bits / (self.cfg.image_size ** 2))
