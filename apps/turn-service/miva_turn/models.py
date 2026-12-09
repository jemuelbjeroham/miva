"""The two ONNX models behind `Vad` and `TurnModel` (CPU, onnxruntime). Files in TurnSettings.model_dir, fetched and
checksum-checked when the image is built (Dockerfile):

- silero_vad.onnx (Silero VAD v5, MIT): input [1, 64 context + 512] float32, state [2, 1, 128], sr int64 ->
  speech probability, new state. One `SileroStream` per call (its state and context), one shared session.
- smart-turn-v3.2-cpu.onnx (Pipecat Smart Turn v3.2, BSD-2-Clause): input_features [1, 80, 800] (Whisper log-mel of
  the last 8 s, as the official inference.py: WhisperFeatureExtractor(chunk_length=8), padding to 8 s,
  do_normalize) -> P(turn complete) (sigmoid, already 0..1). Shared.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

VAD_FILE, TURN_FILE = "silero_vad.onnx", "smart-turn-v3.2-cpu.onnx"
CONTEXT = 64


def _session(path: Path):
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.inter_op_num_threads, opts.intra_op_num_threads = 1, 1
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])


class SileroStream:
    """Silero VAD for one call's audio: carries the model state and the last 64 samples between chunks."""

    def __init__(self, session) -> None:
        self.session = session
        self.reset()

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), np.float32)
        self._context = np.zeros((1, CONTEXT), np.float32)

    def prob(self, chunk: np.ndarray) -> float:
        x = np.concatenate([self._context, chunk.reshape(1, -1).astype(np.float32)], axis=1)
        out, self._state = self.session.run(None, {"input": x, "state": self._state, "sr": np.array(16000, np.int64)})
        self._context = x[:, -CONTEXT:]
        return float(out[0][0])


class SmartTurn:
    def __init__(self, session) -> None:
        from transformers import WhisperFeatureExtractor

        self.session = session
        self.features = WhisperFeatureExtractor(chunk_length=8)

    def complete(self, audio: np.ndarray) -> float:
        a = audio[-8 * 16000 :]
        f = self.features(a, sampling_rate=16000, return_tensors="np", padding="max_length", max_length=8 * 16000,
                          truncation=True, do_normalize=True).input_features.astype(np.float32)  # fmt: skip
        return float(self.session.run(None, {"input_features": f})[0][0][0])


class Models:
    """Loaded once per process; `stream()` makes a per-call VAD."""

    def __init__(self, model_dir: Path) -> None:
        self.vad_session = _session(model_dir / VAD_FILE)
        self.turn = SmartTurn(_session(model_dir / TURN_FILE))

    def stream(self) -> SileroStream:
        return SileroStream(self.vad_session)
