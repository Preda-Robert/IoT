"""Runs the TFLite forecaster with LiteRT, the TFLite runtime the gateway uses (no TensorFlow needed)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
from ai_edge_litert.interpreter import Interpreter

from .features import HORIZON, input_features


class Forecaster:
    """A plug's 15-minute energy over the last 24 h in, its next 24 h out (Wh per slot)."""

    def __init__(self, model_path: Path, metadata_path: Path):
        metadata = json.loads(Path(metadata_path).read_text(encoding="utf-8"))
        self.plugs: list[str] = metadata["plugs"]
        self.scale = np.array(metadata["scale_wh"], dtype=np.float32)
        # One thread, as on a Raspberry Pi core that also runs the broker and the gateway.
        self._interpreter = Interpreter(model_path=str(model_path), num_threads=1)
        self._interpreter.allocate_tensors()
        self._input = self._interpreter.get_input_details()[0]["index"]
        self._output = self._interpreter.get_output_details()[0]["index"]

    def forecast(self, plug: str, history_wh: np.ndarray, output_start: datetime) -> np.ndarray:
        index = self.plugs.index(plug)
        features = input_features(np.asarray(history_wh, dtype=np.float32) / self.scale[index],
                                  output_start, index, len(self.plugs))
        self._interpreter.set_tensor(self._input, features[np.newaxis])
        self._interpreter.invoke()
        scaled = self._interpreter.get_tensor(self._output)[0]
        return np.clip(scaled[:HORIZON] * self.scale[index], 0.0, None)
