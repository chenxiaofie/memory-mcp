import json
import math

import numpy as np
import pytest

from memory_mcp.vector import _bert
from memory_mcp.vector.store import MODEL_NAME

# 用 sentence-transformers 5.6 算出的前 5 个数，换掉它之后结果不能变，否则已有的记忆库就搜不准了
REFERENCE = {
    "": [0.226917, 0.081784, 0.023543, -0.030236, 0.011576],
    "m1那套给我一下": [-0.028110, 0.187490, -0.001605, -0.097740, 0.055850],
    "Hello, how are you today?": [0.233292, 0.139208, 0.220568, 0.374993, -0.097759],
    "很长的一段话。" * 200: [0.235290, 0.276506, 0.337506, 0.167193, -0.410934],  # 超过 128 个 token，要截断
}


def write_safetensors(path, tensors):
    header, data = {}, b""
    for name, array in tensors.items():
        raw = array.astype("<f4").tobytes()
        header[name] = {"dtype": "F32", "shape": list(array.shape), "data_offsets": [len(data), len(data) + len(raw)]}
        data += raw
    header["__metadata__"] = {"format": "pt"}
    encoded = json.dumps(header).encode()
    path.write_bytes(len(encoded).to_bytes(8, "little") + encoded + data)


def test_weights_are_read_back(tmp_path):
    tensors = {_bert.WORD_EMBEDDINGS: np.arange(12).reshape(4, 3), "bias": np.array([0.5, -1.0])}
    write_safetensors(tmp_path / "m.safetensors", tensors)
    weights = _bert._load_weights(tmp_path / "m.safetensors")
    assert set(weights) == set(tensors)
    for name, expected in tensors.items():
        assert np.array_equal(weights[name], expected)


def test_gelu_matches_exact_formula():
    x = np.linspace(-8, 8, 2001, dtype=np.float32)
    exact = [v * (1 + math.erf(v / math.sqrt(2))) / 2 for v in x.tolist()]
    assert np.abs(_bert._gelu(x) - exact).max() < 2e-6


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_CACHE", str(tmp_path))
    downloads = []
    monkeypatch.setattr("huggingface_hub.snapshot_download",
                        lambda repo, allow_patterns: downloads.append(repo) or "downloaded")
    root = tmp_path / "models--sentence-transformers--m"
    (root / "refs").mkdir(parents=True)
    (root / "refs" / "main").write_text("abc")
    directory = root / "snapshots" / "abc"
    for name in _bert.FILES:
        (directory / name).parent.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text("x")
    return directory, downloads


def test_cached_model_needs_no_network(cache):
    directory, downloads = cache
    assert _bert.locate("m") == directory
    assert downloads == []


def test_missing_or_partial_model_is_downloaded(cache):
    directory, downloads = cache
    (directory / "model.safetensors").unlink()
    assert str(_bert.locate("m")) == "downloaded"
    assert str(_bert.locate("other")) == "downloaded"
    assert downloads == ["sentence-transformers/m", "sentence-transformers/other"]


@pytest.mark.skipif(not _bert._find_cached(f"sentence-transformers/{MODEL_NAME}"), reason="本机没有模型")
def test_vectors_match_sentence_transformers():
    encoder = _bert.BertEncoder(_bert.locate(MODEL_NAME))
    for text, expected in REFERENCE.items():
        assert encoder.encode(text)[:5] == pytest.approx(expected, abs=1e-5)
