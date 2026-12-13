"""Load a JSON simulation config and build the plug nodes it describes."""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .node import SmartPlugNode
from .profiles import Household, create_appliance
from .sensor import MeteringChip


@dataclass
class SimulationConfig:
    start: datetime
    speed: float = 60.0
    sample_interval_s: float = 1.0
    report_interval_s: float = 10.0
    seed: int = 42
    plugs: list[dict] = field(default_factory=list)


def load_config(path: str | Path) -> SimulationConfig:
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("plugs"):
        raise ValueError(f"{path}: config needs at least one entry in 'plugs'")
    return SimulationConfig(
        start=datetime.fromisoformat(data.get("start", "2026-11-16T00:00:00")),
        speed=float(data.get("speed", 60.0)),
        sample_interval_s=float(data.get("sample_interval_s", 1.0)),
        report_interval_s=float(data.get("report_interval_s", 10.0)),
        seed=int(data.get("seed", 42)),
        plugs=data["plugs"],
    )


def build_nodes(config: SimulationConfig) -> list[SmartPlugNode]:
    nodes = []
    names = set()
    household = Household(config.seed)  # shared: trips away, laundry and dishes concern every plug
    for plug in config.plugs:
        name = plug.get("name")
        if not name or "/" in name or "+" in name or "#" in name:
            raise ValueError(f"invalid plug name {name!r}: it becomes part of MQTT topics")
        if name in names:
            raise ValueError(f"duplicate plug name '{name}'")
        names.add(name)
        options = {key: value for key, value in plug.items() if key not in ("name", "appliance", "relay_on")}
        appliance = create_appliance(plug.get("appliance", name), name, config.seed, household, **options)
        chip = MeteringChip(random.Random(f"{config.seed}:{name}:chip"))
        nodes.append(SmartPlugNode(name, appliance, chip, config.start,
                                   report_interval_s=config.report_interval_s,
                                   relay_on=bool(plug.get("relay_on", True))))
    return nodes
