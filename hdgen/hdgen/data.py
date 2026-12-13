"""Tiny procedural image dataset (no download needed) so the pipeline can be trained end-to-end on CPU."""
from __future__ import annotations

import torch


def synth_batch(batch: int, size: int = 32, n_classes: int = 10, device="cpu", seed: int | None = None,
                simple: bool = False):
    """Returns (images in [-1,1], labels, attrs).

    `simple=True` gives a *finite* dataset: 3 shapes x 3 colours x 3x3 positions = 81 distinct
    images, i.e. log2(81) = 6.34 bits of information. That makes the rate-distortion curve of the
    tokenizer measurable on a CPU in minutes (a 32x32 continuous-colour version is far too
    undertrained at this compute budget and simply collapses to the dataset mean).

    `attrs` are the analytic scene parameters (colour, centroid, scale) - they play the role of the
    "vision foundation model features" that REPA / VA-VAE align the latent to, which is what keeps
    the code informative instead of high-entropy-but-meaningless.
    """
    g = torch.Generator(device="cpu")
    if seed is not None:
        g.manual_seed(seed)
    yy, xx = torch.meshgrid(torch.linspace(-1, 1, size), torch.linspace(-1, 1, size), indexing="ij")
    imgs = torch.zeros(batch, 3, size, size)
    attrs = torch.zeros(batch, 9)
    labels = torch.randint(0, n_classes, (batch,), generator=g)
    palette = torch.tensor([[0.9, -0.6, -0.6], [-0.6, 0.9, -0.6], [-0.6, -0.6, 0.9]])
    for i in range(batch):
        c = int(labels[i])
        if simple:
            # a non-zero, image-dependent background: predicting a constant (e.g. all zeros) must be
            # a bad solution, otherwise the tokenizer correctly collapses to "ignore the code".
            bg = palette[int(torch.randint(0, 3, (1,), generator=g))] * 0.45
            img = bg[:, None, None].expand(3, size, size).clone()
            col = palette[int(torch.randint(0, 3, (1,), generator=g))]
            cx, cy = [(v, w) for v in (-0.5, 0.0, 0.5) for w in (-0.5, 0.0, 0.5)][
                int(torch.randint(0, 9, (1,), generator=g))]
            s = 0.4
        else:
            bg = torch.rand(3, generator=g) * 0.6 - 0.3
            img = bg[:, None, None].expand(3, size, size).clone() + 0.15 * torch.stack([xx, yy, -xx])
            col = torch.rand(3, generator=g) * 2 - 1
            cx, cy = (torch.rand(2, generator=g) * 1.2 - 0.6).tolist()
            s = 0.25 + 0.35 * float(torch.rand(1, generator=g))
        d = ((xx - cx) ** 2 + (yy - cy) ** 2).sqrt()
        if c % 5 == 0:      # disc
            m = (d < s).float()
        elif c % 5 == 1:    # square
            m = ((xx - cx).abs() < s).float() * ((yy - cy).abs() < s).float()
        elif c % 5 == 2:    # ring
            m = ((d < s) & (d > s * 0.55)).float()
        elif c % 5 == 3:    # bar
            m = ((xx - cx).abs() < s * 1.6).float() * ((yy - cy).abs() < s * 0.35).float()
        else:               # cross
            m = (((xx - cx).abs() < s * 0.3).float() * ((yy - cy).abs() < s * 1.3).float()
                 + ((xx - cx).abs() < s * 1.3).float() * ((yy - cy).abs() < s * 0.3).float()).clamp(0, 1)
        m = m[None]
        imgs[i] = (img * (1 - m) + col[:, None, None] * m).clamp(-1, 1)
        attrs[i] = torch.tensor([*col.tolist(), *bg.tolist(), cx, cy, s])
    return imgs.to(device), labels.to(device), attrs.to(device)
