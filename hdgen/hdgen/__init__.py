"""HD-Gen: high-density, token-adaptive one-step image generation (reference implementation)."""
from .generator import GenConfig, TokenAdaptiveGenerator, generate, generator_loss
from .tokenizer import ERBTokenizer, TokenizerConfig
from .engine import HDGenEngine, PagedLatentStore, TokenBudgetScheduler

__all__ = [
    "GenConfig", "TokenAdaptiveGenerator", "generate", "generator_loss",
    "TokenizerConfig", "ERBTokenizer", "HDGenEngine", "PagedLatentStore", "TokenBudgetScheduler",
]
