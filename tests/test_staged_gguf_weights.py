"""Check tied-host-weight startup on genuine small GGUFs without loading ANE."""

import sys
from pathlib import Path

import numpy as np
import pytest

gguf = pytest.importorskip("gguf")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "staged-qwen"))
from staged_gguf_abba import digest, fixture
from staged_gguf_weights import load_host_weights


@pytest.mark.parametrize("quantized", [True, False])
@pytest.mark.parametrize("chunk_rows", [1, 4, 32])
def test_streaming_matches_the_independent_full_table_reference(tmp_path, quantized, chunk_rows):
    from gguf.quants import dequantize

    path = tmp_path / "tied.gguf"
    fixture(path, 11, 512, quantized=quantized)
    reader = gguf.GGUFReader(path)
    tensors = {t.name: t for t in reader.tensors}
    tied = tensors["token_embd.weight"]
    full = dequantize(np.asarray(tied.data), tied.tensor_type)
    norm = tensors["output_norm.weight"]
    expected = (full.astype(np.float16), dequantize(np.asarray(norm.data), norm.tensor_type).astype(np.float16),
                np.ascontiguousarray(full.T, dtype=np.float32), reader.fields)
    result = load_host_weights(path, chunk_rows=chunk_rows)
    assert all(a.flags.c_contiguous for a in result[:3])
    assert digest(expected) == digest(result)
    assert not np.shares_memory(result[0], result[2])


def test_tied_rows_dequantize_once_and_metadata_uses_the_same_reader(tmp_path, monkeypatch):
    import gguf.quants as quants

    path = tmp_path / "head.gguf"
    fixture(path, 11, 512)
    calls, readers = [], []
    decode, open_reader = quants.dequantize, gguf.GGUFReader

    def trace_decode(data, kind):
        if kind == gguf.GGMLQuantizationType.Q6_K:
            calls.append(len(data))
        return decode(data, kind)

    def trace_open(path):
        r = open_reader(path)
        readers.append(r)
        return r

    monkeypatch.setattr(quants, "dequantize", trace_decode)
    monkeypatch.setattr(gguf, "GGUFReader", trace_open)
    *_, fields = load_host_weights(path, chunk_rows=4)
    assert calls == [4, 4, 3]
    assert len(readers) == 1 and fields is readers[0].fields
