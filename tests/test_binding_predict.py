"""ane.model.predict against a library that records what it is given. No device."""
import ctypes
import importlib.util
from ctypes import c_int, c_void_p
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("construct")
ROOT = Path(__file__).parents[1]
PROGRAM = str(ROOT / "fixtures/h14-anec/island-c-pv/program-0.anec")
BINDINGS = "bindings/python/python/ane/__init__.py", "tools/qwen4-mtp/ane/__init__.py"
ARGS = ctypes.CFUNCTYPE(c_int, *[c_void_p] * 33)


@pytest.fixture(params=BINDINGS)
def model(request, monkeypatch):
    spec = importlib.util.spec_from_file_location("ane_under_test", ROOT / request.param)
    ane = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ane)
    calls = SimpleNamespace(sent=None, answer=None)

    def send(handle, *xs):
        calls.sent = handle, [ctypes.string_at(x, int(np.prod(g[:4])) * 2) for x, g in zip(xs, made.src_nchw)]
        return 0

    def read(handle, *xs):
        assert handle == 77
        for x, answer in zip(xs, calls.answer):
            ctypes.memmove(x, answer.tobytes(), answer.nbytes)
        return 0

    lib = SimpleNamespace(pyane_send=ARGS(send), pyane_read=ARGS(read), pyane_exec=lambda handle: 0)
    monkeypatch.setattr(ane, "_Driver", lambda path: SimpleNamespace(lib=lib, register=lambda path, dev_id: 77))
    made = ane.model(PROGRAM)
    return made, calls


def arrays(geometries, seed):
    rng = np.random.default_rng(seed)
    return [rng.random(g[:4], np.float32).astype(np.float16) for g in geometries]


@pytest.mark.parametrize("layout", ["c", "fortran", "every other column", "read-only"])
def test_the_library_gets_the_inputs_in_c_order(model, layout):
    made, calls = model
    plain = arrays(made.src_nchw, 1)
    inputs = {"c": lambda x: x, "fortran": np.asfortranarray, "every other column": lambda x: np.repeat(x, 2, axis=3)[..., ::2],
              "read-only": lambda x: np.frombuffer(x.tobytes(), np.float16).reshape(x.shape)}[layout]
    calls.answer = arrays(made.dst_nchw, 2)
    made.predict([inputs(x) for x in plain])
    assert calls.sent == (77, [x.tobytes() for x in plain])


def test_predict_returns_what_the_library_wrote_on_every_call(model):
    made, calls = model
    for seed in (3, 4):
        calls.answer = arrays(made.dst_nchw, seed)
        got = made.predict(arrays(made.src_nchw, seed))
        assert len(got) == len(calls.answer)
        assert all(np.array_equal(a, b) and a.dtype == np.float16 for a, b in zip(got, calls.answer))


def test_every_call_returns_new_array_objects(model):
    """A caller may reshape or lock a result in place. That must not reach the next one."""
    made, calls = model
    calls.answer = arrays(made.dst_nchw, 5)
    made.predict(arrays(made.src_nchw, 5))[0].flags.writeable = False
    assert made.predict(arrays(made.src_nchw, 5))[0].flags.writeable
