"""REST API of the gateway: read the plugs' data and switch them from inside the house, without the cloud.

    GET  /plugs                          every plug the gateway has heard from
    GET  /plugs/{plug}/latest            last 10-second reading and relay state
    GET  /plugs/{plug}/history?from=&to= per-minute summaries (last 24 h)
    POST /plugs/{plug}/power             {"state": "ON" | "OFF" | "TOGGLE"}
    GET  /forecast                       the latest 24 h forecast of every plug (made every hour)
    GET  /suggestions                    when to run the appliances that can wait (renewed with every forecast)

Interactive documentation: /docs
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Callable

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from .forecast import EdgeForecaster
from .suggestions import EdgeScheduler
from .processing import Gateway, Message


class PowerCommand(BaseModel):
    state: str = Field(description="ON, OFF or TOGGLE", examples=["OFF"])


def create_app(gateway: Gateway, publish: Callable[[Message], None],
               forecaster: EdgeForecaster | None = None, scheduler: EdgeScheduler | None = None) -> FastAPI:
    app = FastAPI(title="Smart-energy edge gateway")

    @app.get("/plugs")
    def list_plugs() -> list[dict]:
        """Every plug the gateway has heard from, with its online and relay state."""
        return gateway.list_plugs()

    @app.get("/plugs/{plug}/latest")
    def latest(plug: str) -> dict:
        """The plug's last 10-second reading and relay state."""
        try:
            return gateway.latest(plug)
        except LookupError as error:
            raise HTTPException(404, str(error)) from None

    @app.get("/plugs/{plug}/history")
    def history(plug: str,
                start: Annotated[datetime | None, Query(alias="from")] = None,
                end: Annotated[datetime | None, Query(alias="to")] = None) -> list[dict]:
        """Per-minute summaries whose window ends in [from, to), at most the last 24 h.
        A time without UTC offset is the gateway's local time; in a URL write + as %2B, or use Z."""
        try:
            return gateway.history(plug, local_time(start), local_time(end))
        except LookupError as error:
            raise HTTPException(404, str(error)) from None

    @app.post("/plugs/{plug}/power", status_code=202)
    def power(plug: str, command: PowerCommand) -> dict:
        """Switch the plug's relay. 202 = sent to the plug; the new state then shows in /latest."""
        try:
            message = gateway.command(plug, command.state)
        except LookupError as error:
            raise HTTPException(404, str(error)) from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        publish(message)
        return {"plug": plug, "command": message.payload}

    @app.get("/forecast")
    def forecast() -> dict:
        """Energy per plug per 15 minutes for the 24 h from `Time`, in Wh; renewed every hour."""
        if forecaster is None:
            raise HTTPException(404, "forecasting is off")
        if forecaster.latest is None:
            raise HTTPException(404, f"no forecast yet: needs 7 days of history, has {gateway.history_days():.1f}")
        return forecaster.latest

    @app.get("/suggestions")
    def suggestions() -> list[dict]:
        """Per appliance that can wait: the cheaper start and the saving, or `start: null` if none."""
        if scheduler is None or not scheduler.latest:
            raise HTTPException(404, "no suggestions yet: they follow the first forecast")
        return list(scheduler.latest.values())

    return app


def local_time(time: datetime | None) -> datetime | None:
    return time.astimezone() if time is not None and time.tzinfo is None else time
