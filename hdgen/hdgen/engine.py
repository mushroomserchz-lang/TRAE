"""HD-Gen serving engine.

The engine treats one denoising round exactly like one LLM decode step:

  * a paged latent store plays the role of the paged KV cache (memory is allocated per
    request in fixed-size pages of latent tokens);
  * a token-budget scheduler plays the role of vLLM's continuous batching, but the budget
    counts *latent tokens*, not text tokens;
  * active-set compaction shrinks the batch every round: converged tokens are frozen and
    leave the compute, so round 2..n cost only a fraction of round 1.

Result: total compute ~= sum over tokens of its own step count, instead of
        (#images x #tokens x #steps).
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

import torch

from .generator import TokenAdaptiveGenerator
from .tokenizer import ERBTokenizer


@dataclass
class GenRequest:
    cond: int
    tokens: int
    rounds: int = 4
    tau: float = 0.10
    seed: int | None = None
    req_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    # runtime state
    est: torch.Tensor | None = None
    err: torch.Tensor | None = None
    active: torch.Tensor | None = None
    t_next: torch.Tensor | None = None
    err_prev: torch.Tensor | None = None
    done_rounds: int = 0
    pages: list[int] = field(default_factory=list)
    submitted: float = field(default_factory=time.perf_counter)
    finished: float | None = None
    result: tuple | None = None


class PagedLatentStore:
    """Fixed-size pages of latent tokens + a block table. vLLM-style, for latents."""

    def __init__(self, max_pages: int, page_tokens: int, channels: int, device="cpu"):
        self.page_tokens, self.channels, self.device = page_tokens, channels, device
        self.pool = torch.zeros(max_pages, page_tokens, channels, device=device)
        self.free_list = list(range(max_pages))

    def alloc(self, n_tokens: int) -> list[int]:
        need = (n_tokens + self.page_tokens - 1) // self.page_tokens
        if len(self.free_list) < need:
            raise RuntimeError("latent store exhausted")
        pages, self.free_list = self.free_list[:need], self.free_list[need:]
        return pages

    def free(self, pages: list[int]):
        self.free_list.extend(pages)

    def write(self, pages: list[int], x: torch.Tensor):
        for i, p in enumerate(pages):
            seg = x[i * self.page_tokens:(i + 1) * self.page_tokens]
            self.pool[p, : seg.shape[0]] = seg

    def read(self, pages: list[int], n_tokens: int) -> torch.Tensor:
        out = torch.cat([self.pool[p] for p in pages], dim=0)
        return out[:n_tokens]


class TokenBudgetScheduler:
    """Continuous batching over latent tokens (the vLLM scheduler analogue)."""

    def __init__(self, max_batch_tokens: int, max_batch_reqs: int = 64):
        self.max_batch_tokens, self.max_batch_reqs = max_batch_tokens, max_batch_reqs
        self.queue: list[GenRequest] = []

    def add(self, req: GenRequest):
        self.queue.append(req)

    def pop_batch(self) -> list[GenRequest]:
        batch, used = [], 0
        for req in list(self.queue):
            cost = int(req.active.sum()) if req.active is not None else req.tokens
            if batch and (used + cost > self.max_batch_tokens or len(batch) >= self.max_batch_reqs):
                continue
            batch.append(req)
            used += cost
            self.queue.remove(req)
        return batch


class HDGenEngine:
    def __init__(self, model: TokenAdaptiveGenerator, tokenizer: ERBTokenizer, max_pages: int = 4096,
                 page_tokens: int = 8, max_batch_tokens: int = 4096, t_min: float = 0.05,
                 t_max: float = 0.9, gamma: float = 0.9):
        self.model, self.tokenizer = model, tokenizer
        self.store = PagedLatentStore(max_pages, page_tokens, model.channels)
        self.sched = TokenBudgetScheduler(max_batch_tokens)
        self.t_min, self.t_max, self.gamma = t_min, t_max, gamma
        self.stats = {"rounds": 0, "tokens_computed": 0, "tokens_total": 0, "dense_steps": 0,
                      "img_rounds": 0, "images": 0, "latency": [], "active_per_round": []}

    # ------------------------------------------------------------------ submit
    def submit(self, cond: int, tokens: int | None = None, rounds: int = 4, tau: float = 0.10,
               seed: int | None = None) -> GenRequest:
        req = GenRequest(cond=cond, tokens=tokens or self.model.cfg.max_tokens, rounds=rounds, tau=tau, seed=seed)
        req.pages = self.store.alloc(req.tokens)
        req.est = torch.zeros(req.tokens, self.model.channels)
        req.err = torch.ones(req.tokens)
        req.active = torch.ones(req.tokens, dtype=torch.bool)
        req.t_next = torch.ones(req.tokens)
        self.sched.add(req)
        return req

    # ------------------------------------------------------------------ one round
    def step(self) -> list[GenRequest]:
        """Run one denoising round for the whole scheduled batch. Returns finished requests."""
        batch = self.sched.pop_batch()
        if not batch:
            return []
        dev = next(self.model.parameters()).device
        B, C = len(batch), self.model.channels
        # --- active-set compaction: only tokens that still need compute enter the batch ---
        idxs = [torch.nonzero(r.active, as_tuple=True)[0] for r in batch]
        N = max(int(i.numel()) for i in idxs)
        z = torch.zeros(B, N, C, device=dev)
        t = torch.zeros(B, N, device=dev)
        valid = torch.zeros(B, N, dtype=torch.bool, device=dev)
        for i, (req, idx) in enumerate(zip(batch, idxs)):
            n = int(idx.numel())
            tn = req.t_next[idx].to(dev)
            est = req.est[idx].to(dev)
            z[i, :n] = (1 - tn).unsqueeze(-1) * est + tn.unsqueeze(-1) * torch.randn(n, C, device=dev)
            t[i, :n] = tn
            valid[i, :n] = True
        cond = torch.tensor([r.cond for r in batch], dtype=torch.long, device=dev)
        # padded keys are masked; position 0 stays visible so padded rows never produce NaN
        mask = torch.where(valid[:, None, None, :], 0.0, float("-inf")).expand(B, 1, N, N).clone()
        mask[:, :, :, 0] = 0.0

        logits, err = self.model(z, t, cond, mask=mask)
        computed = int(valid.sum())
        self.stats["tokens_computed"] += computed
        self.stats["active_per_round"].append(computed)

        # --- write back, update the per-token refinement budget ---
        finished = []
        for i, (req, idx) in enumerate(zip(batch, idxs)):
            n = int(idx.numel())
            err_before = req.err.clone()          # full-size snapshot of the pre-round errors
            req.est[idx] = torch.sigmoid(logits[i, :n]).cpu()
            req.err[idx] = err[i, :n].cpu()
            req.done_rounds += 1
            req.t_next = (req.err / req.tau).clamp(0, self.t_max)
            alive = req.active & (req.t_next >= self.t_min)
            if req.err_prev is not None:   # diminishing returns -> stop spending compute here
                alive &= req.err < self.gamma * req.err_prev
                req.err_prev = torch.where(req.active, err_before, req.err_prev)
            else:
                req.err_prev = err_before
            req.active = alive
            self.store.write(req.pages, req.est)
            if not bool(req.active.any()) or req.done_rounds >= req.rounds:
                finished.append(self._finish(req))
            else:
                self.sched.add(req)   # re-queue for its next round
        self.stats["rounds"] += 1
        return finished

    def _finish(self, req: GenRequest) -> GenRequest:
        bits = torch.where(req.est[:, :-1] > 0.5, 1.0, -1.0).unsqueeze(0)
        gate = req.est[:, -1].unsqueeze(0)
        keep = gate > 0.5
        with torch.no_grad():
            img = self.tokenizer.decode(bits, gate, keep)
        req.result = (img, int(keep.sum()), req.done_rounds)
        req.finished = time.perf_counter()
        self.store.free(req.pages)
        self.stats["images"] += 1
        self.stats["tokens_total"] += req.tokens
        self.stats["img_rounds"] += req.done_rounds
        self.stats["dense_steps"] += req.tokens * req.done_rounds
        self.stats["latency"].append(req.finished - req.submitted)
        return req

    # ------------------------------------------------------------------ drain
    def run(self) -> list[GenRequest]:
        out = []
        while self.sched.queue:
            out.extend(self.step())
        return out

    def summary(self) -> dict:
        s = self.stats
        n = max(1, s["images"])
        return {
            "images": s["images"],
            "avg_rounds_per_image": s["img_rounds"] / n,
            "engine_steps": s["rounds"],
            "avg_active_tokens_per_round": sum(s["active_per_round"]) / max(1, len(s["active_per_round"])),
            "token_steps_per_image": s["tokens_computed"] / n,
            "dense_token_steps_per_image": s["dense_steps"] / n,
            "compaction_gain": s["dense_steps"] / max(1, s["tokens_computed"]),
            "avg_latency_s": sum(s["latency"]) / max(1, len(s["latency"])),
        }
