"""
句向量模型的推理，只用 numpy

原来用 sentence-transformers，它要带上 torch，光加载这些库就要 10 到 30 秒，
每次打开 Claude Code 都得等一遍；而真正的计算量很小。
这里只实现推理用到的部分，读的是同一份模型文件，结果与原来一致，已有的记忆库不用重建。
"""

import json
import os
from pathlib import Path
from typing import Dict, List, Optional

# 必须在导入 numpy 之前。每次只算一小段文字，线程多了快不了多少，电脑忙时还会互相等，忽快忽慢
os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")

import numpy as np  # noqa: E402
from tokenizers import Tokenizer  # noqa: E402

FILES = [
    "config.json",
    "sentence_bert_config.json",
    "1_Pooling/config.json",
    "tokenizer.json",
    "model.safetensors",
]

WORD_EMBEDDINGS = "embeddings.word_embeddings.weight"


def _find_cached(repo: str) -> Optional[Path]:
    """按 Hugging Face 的缓存目录结构直接找，不联网，也不加载它的下载功能（要一到五秒）"""
    from huggingface_hub.constants import HF_HUB_CACHE

    root = Path(HF_HUB_CACHE) / f"models--{repo.replace('/', '--')}"
    try:
        revision = (root / "refs" / "main").read_text(encoding="utf-8").strip()
    except OSError:
        return None  # 从没下载过
    directory = root / "snapshots" / revision
    return directory if all((directory / name).exists() for name in FILES) else None


def locate(model_name: str) -> Path:
    """模型所在目录，本地没有才下载"""
    repo = f"sentence-transformers/{model_name}"
    cached = _find_cached(repo)
    if cached:
        return cached

    from huggingface_hub import snapshot_download

    return Path(snapshot_download(repo, allow_patterns=FILES))


def _read_json(path: Path) -> Dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_weights(path: Path) -> Dict[str, np.ndarray]:
    """safetensors 格式：8 字节长度 + JSON 目录 + 数据"""
    with open(path, "rb") as f:
        header_size = int.from_bytes(f.read(8), "little")
        header = json.loads(f.read(header_size))

    weights = {}
    for name, info in header.items():
        if name == "__metadata__" or info["dtype"] != "F32":
            continue
        offset = 8 + header_size + info["data_offsets"][0]
        weight = np.memmap(path, "<f4", "r", offset, tuple(info["shape"]))
        # 词向量占八成体积，而每次只用到几十行，留在硬盘上按需读
        weights[name] = weight if name == WORD_EMBEDDINGS else np.array(weight)
    return weights


def _softmax(x: np.ndarray) -> np.ndarray:
    x = np.exp(x - x.max(axis=-1, keepdims=True))
    return x / x.sum(axis=-1, keepdims=True)


def _gelu(x: np.ndarray) -> np.ndarray:
    """numpy 没有 erf，用 Abramowitz-Stegun 7.1.26 近似，误差 1.5e-7，与 float32 精度相当"""
    z = np.abs(x) * np.float32(0.5 ** 0.5)
    t = 1 / (1 + np.float32(0.3275911) * z)
    series = np.zeros_like(t)
    for coefficient in (1.061405429, -1.453152027, 1.421413741, -0.284496736, 0.254829592):
        series = (series + np.float32(coefficient)) * t
    erf = np.sign(x) * (1 - series * np.exp(-z * z))
    return x * (1 + erf) / 2


class BertEncoder:
    def __init__(self, directory: Path):
        config = _read_json(directory / "config.json")
        pooling = _read_json(directory / "1_Pooling" / "config.json")
        if config["model_type"] != "bert" or not pooling["pooling_mode_mean_tokens"]:
            raise ValueError(f"只支持平均池化的 BERT 模型: {directory}")

        self.heads = config["num_attention_heads"]
        self.layers = config["num_hidden_layers"]
        self.epsilon = config["layer_norm_eps"]
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(_read_json(directory / "sentence_bert_config.json")["max_seq_length"])
        self.weights = _load_weights(directory / "model.safetensors")

    def _linear(self, x: np.ndarray, name: str) -> np.ndarray:
        return x @ self.weights[f"{name}.weight"].T + self.weights[f"{name}.bias"]

    def _norm(self, x: np.ndarray, name: str) -> np.ndarray:
        x = x - x.mean(axis=-1, keepdims=True)
        x = x / np.sqrt((x * x).mean(axis=-1, keepdims=True) + self.epsilon)
        return x * self.weights[f"{name}.weight"] + self.weights[f"{name}.bias"]

    def _attention(self, x: np.ndarray, layer: str) -> np.ndarray:
        length, width = x.shape
        query, key, value = (
            self._linear(x, f"{layer}.attention.self.{name}")
            .reshape(length, self.heads, width // self.heads)
            .transpose(1, 0, 2)
            for name in ("query", "key", "value")
        )
        scores = query @ key.transpose(0, 2, 1) / np.float32((width // self.heads) ** 0.5)
        mixed = (_softmax(scores) @ value).transpose(1, 0, 2).reshape(length, width)
        return self._linear(mixed, f"{layer}.attention.output.dense")

    def _feed_forward(self, x: np.ndarray, layer: str) -> np.ndarray:
        return self._linear(_gelu(self._linear(x, f"{layer}.intermediate.dense")), f"{layer}.output.dense")

    def encode(self, text: str) -> List[float]:
        ids = self.tokenizer.encode(text.strip()).ids
        x = (
            self.weights[WORD_EMBEDDINGS][ids]
            + self.weights["embeddings.position_embeddings.weight"][: len(ids)]
            + self.weights["embeddings.token_type_embeddings.weight"][0]
        )
        x = self._norm(np.asarray(x), "embeddings.LayerNorm")
        for i in range(self.layers):
            layer = f"encoder.layer.{i}"
            x = self._norm(x + self._attention(x, layer), f"{layer}.attention.output.LayerNorm")
            x = self._norm(x + self._feed_forward(x, layer), f"{layer}.output.LayerNorm")
        return x.mean(axis=0).tolist()
