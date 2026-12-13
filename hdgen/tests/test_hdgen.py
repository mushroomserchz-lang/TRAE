"""Invariant tests for the HD-Gen reference implementation (run: python3 tests/test_hdgen.py)."""
from __future__ import annotations

import os
import sys

import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hdgen.common import bernoulli_entropy, binarize
from hdgen.data import synth_batch
from hdgen.engine import HDGenEngine
from hdgen.generator import GenConfig, TokenAdaptiveGenerator, generate, generator_loss
from hdgen.tokenizer import ERBTokenizer, TokenizerConfig


def test_binarize_ste_gradient():
    logits = torch.randn(8, 4, requires_grad=True)
    out = binarize(logits, "ste")
    assert set(out.unique().tolist()) <= {-1.0, 1.0}
    out.sum().backward()
    assert logits.grad is not None and torch.isfinite(logits.grad).all()


def test_entropy_bounds():
    logits = torch.zeros(1000)
    assert abs(bernoulli_entropy(logits).mean().item() - 1.0) < 1e-3      # max entropy at p=0.5
    assert bernoulli_entropy(torch.full((10,), 20.0)).mean().item() < 1e-3  # saturated -> ~0 bits


def test_tokenizer_variable_length():
    tok = ERBTokenizer(TokenizerConfig())
    x, _, _ = synth_batch(4, 32, seed=0)
    out = tok(x, budget=5)
    assert out["rec"].shape == x.shape
    assert out["keep"].sum(-1).eq(5).all()
    out_thr = tok(x, threshold=0.5)
    assert out_thr["keep"].sum(-1).max() <= tok.cfg.max_tokens


def test_rate_is_marginal_not_posterior():
    """Rate must reflect the *marginal* code distribution, not the per-sample posterior entropy.

    A code that is constant across the batch carries no information and must be cheap; a code that
    varies carries ~1 bit per position. (Laplace smoothing keeps the constant case strictly above
    zero so the gradient that rescues a collapsed code never vanishes.)
    """
    tok = ERBTokenizer(TokenizerConfig())
    K, B = tok.cfg.max_tokens, tok.cfg.bits
    gate = torch.ones(8, K)
    const = torch.ones(8, K, B)
    rnd = torch.where(torch.rand(64, K, B) > 0.5, 1.0, -1.0)
    r_const = tok.rate_marginal(const, gate).mean().item()
    r_rnd = tok.rate_marginal(rnd, torch.ones(64, K)).mean().item()
    assert r_const < 0.35 * K * B
    assert r_rnd > 0.7 * K * B
    assert r_const < r_rnd


def test_generator_shapes_and_halting():
    model = TokenAdaptiveGenerator(GenConfig())
    y = torch.arange(4) % 10
    bits, gate, trace = generate(model, y, rounds=4, tau=0.1, return_trace=True)
    assert bits.shape == (4, model.cfg.max_tokens, model.cfg.bits)
    assert gate.shape == (4, model.cfg.max_tokens)
    assert set(bits.unique().tolist()) <= {-1.0, 1.0}
    assert 1 <= len(trace) <= 4
    # tau -> inf means "no refinement": a single round must be enough
    _, _, trace1 = generate(model, y, rounds=4, tau=1e6, return_trace=True)
    assert len(trace1) == 1


def test_generator_loss_finite_and_backward():
    model = TokenAdaptiveGenerator(GenConfig())
    target = torch.rand(4, model.cfg.max_tokens, model.channels)
    loss, parts = generator_loss(model, target, torch.arange(4) % 10)
    loss.backward()
    assert torch.isfinite(loss)
    assert all(torch.isfinite(torch.tensor(v)) for v in parts.values())
    assert any(p.grad is not None for p in model.parameters())


def test_engine_completes_and_frees_pages():
    tok = ERBTokenizer(TokenizerConfig())
    model = TokenAdaptiveGenerator(GenConfig())
    eng = HDGenEngine(model, tok, max_batch_tokens=64, page_tokens=4)
    pages0 = len(eng.store.free_list)
    reqs = [eng.submit(cond=i % 10, tokens=16, rounds=3, tau=0.1, seed=i) for i in range(6)]
    done = eng.run()
    assert len(done) == len(reqs)
    assert len(eng.store.free_list) == pages0            # every page returned to the pool
    s = eng.summary()
    assert s["token_steps_per_image"] <= s["dense_token_steps_per_image"]
    assert s["compaction_gain"] >= 1.0
    assert all(r.result[0].shape == (1, 3, 32, 32) for r in done)


def test_engine_tau_monotone():
    """A larger tau must not increase the number of refinement rounds."""
    tok, model = ERBTokenizer(TokenizerConfig()), TokenAdaptiveGenerator(GenConfig())
    rounds = []
    for tau in (0.01, 0.5):
        eng = HDGenEngine(model, tok, max_batch_tokens=512)
        for i in range(4):
            eng.submit(cond=i % 10, rounds=4, tau=tau, seed=i)
        eng.run()
        rounds.append(eng.summary()["avg_rounds_per_image"])
    assert rounds[0] >= rounds[1]


if __name__ == "__main__":
    torch.manual_seed(0)
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"{len(fns)} tests passed")
