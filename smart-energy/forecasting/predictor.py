"""Runs the TFLite forecaster with LiteRT, the TFLite runtime the gateway uses (no TensorFlow needed)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
from ai_edge_litert.interpreter import Interpreter

from .features import HORIZON, Scales, input_features


class Forecaster:
    """Every plug's 15-minute energy over the last 7 days in, each plug's next 24 h out (Wh per slot)."""

    def __init__(self, model_path: Path, metadata_path: Path):
        metadata = json.loads(Path(metadata_path).read_text(encoding="utf-8"))
        self.plugs: list[str] = metadata["plugs"]
        self.scales = Scales(np.array(metadata["slot_wh"], dtype=np.float32),
                             np.array(metadata["daily_wh"], dtype=np.float32), metadata["household_daily_wh"])
        # One thread, as on a Raspberry Pi core that also runs the broker and the gateway.
        self._interpreter = Interpreter(model_path=str(model_path), num_threads=1)
        self._interpreter.allocate_tensors()
        self._input = self._interpreter.get_input_details()[0]["index"]
        self._output = self._interpreter.get_output_details()[0]["index"]

    def forecast(self, history_wh: np.ndarray, output_start: datetime) -> np.ndarray:
        """history_wh: (HISTORY, plugs), columns in the order of self.plugs. Returns (HORIZON, plugs)."""
        history = np.asarray(history_wh, dtype=np.float32)
        forecast = np.zeros((HORIZON, len(self.plugs)), dtype=np.float32)
        for index in range(len(self.plugs)):
            self._interpreter.set_tensor(self._input, input_features(history, output_start, index, self.scales)[np.newaxis])
            self._interpreter.invoke()
            forecast[:, index] = self._interpreter.get_tensor(self._output)[0] * self.scales.slot_wh[index]
        return np.clip(forecast, 0.0, None)
