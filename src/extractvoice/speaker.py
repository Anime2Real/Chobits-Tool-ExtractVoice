"""Speaker-embedding math and optional SpeechBrain ECAPA backend.

Vectors are plain Python lists so the core stays dependency-free. Scores are
cosine similarities for ranking only, never speaker confirmation.
"""

from __future__ import annotations

import math
from pathlib import Path

from .errors import DataError, MissingExtraError

DEFAULT_MODEL = "speechbrain/spkrec-ecapa-voxceleb"


def _import_speechbrain():
    try:
        import torch  # type: ignore
        from speechbrain.inference.speaker import EncoderClassifier  # type: ignore
    except ImportError:
        raise MissingExtraError(
            "speaker", "speechbrain>=1.0, torch>=2.0", "说话人嵌入"
        ) from None
    return torch, EncoderClassifier


def l2_normalize(values) -> list[float]:
    vector = [float(value) for value in values]
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0:
        return [0.0 for _ in vector]
    return [value / norm for value in vector]


def cosine(a, b) -> float:
    left = [float(value) for value in a]
    right = [float(value) for value in b]
    if len(left) != len(right):
        raise DataError(f"嵌入维度不一致: {len(left)} vs {len(right)}")
    norm_left = math.sqrt(sum(value * value for value in left))
    norm_right = math.sqrt(sum(value * value for value in right))
    if norm_left <= 0 or norm_right <= 0:
        return 0.0
    score = sum(x * y for x, y in zip(left, right)) / (norm_left * norm_right)
    return max(-1.0, min(1.0, score))


class SpeechBrainEmbedder:
    """ECAPA-TDNN embeddings from a local SpeechBrain model directory."""

    def __init__(self, savedir: str | Path, device: str = "cpu"):
        torch, classifier = _import_speechbrain()
        model_dir = Path(savedir)
        if not (model_dir / "hyperparams.yaml").is_file():
            raise MissingExtraError(
                "speaker",
                "speechbrain + 本地模型目录（含 hyperparams.yaml）",
                "说话人嵌入",
            )
        self.torch = torch
        self.device = device
        self.model = classifier.from_hparams(
            source=str(model_dir),
            savedir=str(model_dir),
            run_opts={"device": device},
        )
        self.dim = 192

    def embed(self, samples, sample_rate: int = 16000) -> list[float]:
        if sample_rate != 16000:
            raise DataError(f"ECAPA 需要 16000 Hz，实为 {sample_rate}")
        tensor = self.torch.as_tensor(list(samples), dtype=self.torch.float32) / 32768.0
        with self.torch.no_grad():
            encoded = self.model.encode_batch(tensor.unsqueeze(0))
        return l2_normalize(encoded.squeeze().cpu().tolist())
