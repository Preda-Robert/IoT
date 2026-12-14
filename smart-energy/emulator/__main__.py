"""Command line: python -m emulator [--config FILE] [--duration 1d] [--speed 120] [--mqtt HOST] ..."""

from __future__ import annotations

import argparse
import re
import signal
import sys
from datetime import datetime, timedelta
from pathlib import Path

from .config import build_nodes, load_config
from .profiles import ProgramAppliance
from .simulation import Simulation
from .sinks import ConsoleSink, CsvSink, MqttSink, Sink
from .user import SimulatedUser

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "plugs.json"
DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(text: str) -> float:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", text.strip().lower())
    if not match:
        raise argparse.ArgumentTypeError(f"invalid duration '{text}' (examples: 3600, 90m, 6h, 2d)")
    return float(match.group(1)) * DURATION_UNITS[match.group(2) or "s"]


def parse_start(text: str) -> str:
    if text != "now":
        try:
            datetime.fromisoformat(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid start '{text}' (examples: now, 2026-11-16T06:00)") from None
    return text


def parse_broker(text: str) -> tuple[str, int]:
    host, _, port = text.partition(":")
    if not host or (port and not port.isdigit()):
        raise argparse.ArgumentTypeError(f"invalid broker '{text}' (examples: localhost, mosquitto:1883)")
    return host, int(port or 1883)


def parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m emulator", description="Simulated smart plug sensor nodes.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="JSON config (default: config/plugs.json)")
    parser.add_argument("--duration", type=parse_duration, help="simulated time to run, e.g. 6h or 1d (default: until Ctrl+C)")
    parser.add_argument("--speed", type=float, help="simulated seconds per real second; 1 = real time, 0 = as fast as possible")
    parser.add_argument("--start", type=parse_start, help="simulated start time, e.g. 2026-11-16T06:00, or 'now'")
    parser.add_argument("--backfill", type=parse_duration,
                        help="first simulate this much history before the start time, as fast as possible (e.g. 24h)")
    parser.add_argument("--mqtt", type=parse_broker, metavar="HOST[:PORT]", help="publish to this MQTT broker")
    parser.add_argument("--csv", type=Path, metavar="FILE", help="also write every reading (with ground truth) to a CSV file")
    parser.add_argument("--quiet", action="store_true", help="do not print readings")
    parser.add_argument("--accept", type=float, default=0.0, metavar="P",
                        help="chance (0-1) that the simulated user follows a schedule suggestion from the gateway "
                             "(needs --mqtt; default 0: never)")
    return parser.parse_args(argv)


def print_summary(simulation: Simulation, stream) -> None:
    if simulation.user is not None:
        print(f"\nsuggestions followed: {simulation.user.accepted} of {simulation.user.offered} runs", file=stream)
    print("\nplug              measured kWh   true kWh   error", file=stream)
    for node in simulation.nodes.values():
        measured, true = node.energy.total_kwh, node.true_energy_kwh
        error = f"{(measured - true) / true * 100:+6.2f} %" if true > 0 else "     n/a"
        print(f"{node.name:<16} {measured:12.4f} {true:10.4f}  {error}", file=stream)


def handle_mqtt_command(simulation: Simulation, plug: str, payload: str) -> None:
    try:
        simulation.submit_power(plug, payload)
    except ValueError as error:
        print(f"ignored cmnd/{plug}/POWER: {error}", file=sys.stderr)


def run_simulation(simulation: Simulation, arguments: argparse.Namespace, live_speed: float) -> None:
    if arguments.backfill:
        print(f"backfilling {arguments.backfill / 3600:g} h of history", flush=True)
        simulation.speed = 0
        simulation.run(arguments.backfill)
        if arguments.start == "now":
            # Backfilling took real time; catch up so the live part matches the wall clock.
            simulation.run((datetime.now() - simulation.now).total_seconds())
        simulation.speed = live_speed
    simulation.run(arguments.duration)


def main(argv: list[str] | None = None) -> int:
    arguments = parse_arguments(argv)
    config = load_config(arguments.config)
    if arguments.start == "now":
        config.start = datetime.now().replace(microsecond=0)
    elif arguments.start is not None:
        config.start = datetime.fromisoformat(arguments.start)
    if arguments.backfill:
        config.start -= timedelta(seconds=arguments.backfill)
    if arguments.speed is not None:
        config.speed = arguments.speed

    sinks: list[Sink] = []
    if not arguments.quiet:
        sinks.append(ConsoleSink(sys.stdout))
    if arguments.csv:
        sinks.append(CsvSink(arguments.csv))

    nodes = build_nodes(config)
    user = None
    if arguments.accept > 0:
        user = SimulatedUser({node.name: node.appliance for node in nodes
                              if isinstance(node.appliance, ProgramAppliance)}, arguments.accept, config.seed,
                             log=lambda text: print(text, flush=True))
    simulation = Simulation(nodes, config.start, config.sample_interval_s, config.speed, sinks, user)
    if arguments.mqtt:
        host, port = arguments.mqtt
        sinks.append(MqttSink(host, port, list(simulation.nodes),
                              on_command=lambda plug, payload: handle_mqtt_command(simulation, plug, payload),
                              on_suggestion=user.on_suggestion if user else None))
        print(f"publishing to mqtt://{host}:{port}", flush=True)
    signal.signal(signal.SIGTERM, lambda signum, frame: simulation.stop_requested.set())  # docker stop
    try:
        run_simulation(simulation, arguments, config.speed)
    except KeyboardInterrupt:
        pass
    finally:
        for sink in sinks:
            sink.close()
    print_summary(simulation, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
