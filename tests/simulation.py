#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: simulation.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import DEFAULT, NonCallableMock

from typing import TYPE_CHECKING, Any, ClassVar

from clu import Command, CommandStatus
from clu.legacy.tron import TronKey
from clu.legacy.types.keys import Key
from clu.legacy.types.types import Bool

from hal.actor import HALActor
from hal.exceptions import HALError, MacroError
from hal.helpers import HALHelper
from hal.macros import Macro


if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture

    from clu.testing import MockReplyList

    from hal.helpers.jaeger import Configuration


def set_key(actor: HALActor, model: str, key: str, *value: Any):
    """Updates a keyword as if it had been received from Tron."""

    actor.models[model][key].value = list(value)


def add_offset_keyword(actor: HALActor):
    """Adds ``preloaded_is_offset``, which may not be in the installed actorkeys."""

    name = "preloaded_is_offset"
    model = actor.models["jaeger"]
    model[name] = TronKey(name, Key(name, Bool("F", "T")), model=model)


def as_mock(obj: Any) -> Any:
    """Checks that an attribute has been mocked and returns it without its real type."""

    assert isinstance(obj, NonCallableMock)
    return obj


class MockedActor(HALActor):
    """The type of the actor returned by ``setup_test_actor``. Only for annotations."""

    mock_replies: MockReplyList


class Clock:
    """A simulated clock. Sleeping advances the time but does not wait."""

    def __init__(self, mocker: MockerFixture):
        self.now = time.time()
        self.sleeps: list[float] = []

        self._sleep = asyncio.sleep

        mocker.patch("asyncio.sleep", side_effect=self.sleep)
        for module in [
            "helpers.apogee",
            "helpers.cherno",
            "macros.goto_field",
            "macros.expose",
        ]:
            mocker.patch(f"hal.{module}.time", side_effect=lambda: self.now)

        lamps_time = SimpleNamespace(time=lambda: self.now)
        mocker.patch("hal.helpers.lamps.time", lamps_time)

    async def sleep(self, delay: float, *args: Any):
        """Advances the clock and yields to the event loop."""

        self.sleeps.append(delay)
        self.now += delay

        # During a long sleep the background tasks have time to send their commands.
        for _ in range(10 if delay >= 5 else 1):
            await self._sleep(0)

    async def settle(self):
        """Lets the background tasks advance without changing the time."""

        for _ in range(20):
            await self._sleep(0)


class SentCommands(list[str]):
    """Records the commands sent to other actors, as ``<actor> <command string>``."""

    def __init__(self):
        self.kwargs: list[dict[str, Any]] = []

        self._results: dict[str, Command] = {}
        self._callbacks: dict[str, Callable[[], Any]] = {}
        self._blocked: dict[str, asyncio.Event] = {}

        #: Duration of the commands, in seconds of the simulated clock.
        self.durations: dict[str, int] = {}

        # These have been replaced with mocks in mock_send_command.
        helper_mock: Any = HALHelper._send_command
        macro_mock: Any = Macro.send_command

        helper_mock.side_effect = self._from_helper
        macro_mock.side_effect = self._from_macro

    def fail(
        self,
        prefix: str,
        status: CommandStatus = CommandStatus.FAILED,
        **message: Any,
    ):
        """Fails the commands that start with ``prefix``, with an optional reply."""

        command: Any = Command()
        command.set_status(status)
        if message:
            command.replies.append(SimpleNamespace(message=message))
        self._results[prefix] = command

    def reply(self, prefix: str, **message: Any):
        """Sets the reply to the commands that start with ``prefix``."""

        command: Any = Command()
        command.set_status(CommandStatus.DONE)
        command.replies.append(SimpleNamespace(message=message))
        self._results[prefix] = command

    def block(self, prefix: str):
        """Blocks the commands that start with ``prefix`` until the event is set."""

        self._blocked[prefix] = asyncio.Event()
        return self._blocked[prefix]

    def on(self, prefix: str, callback: Callable[[], Any]):
        """Calls a function when a command that starts with ``prefix`` is sent."""

        self._callbacks[prefix] = callback

    def to(self, actor: str):
        """Returns the command strings sent to an actor."""

        return [cmd.split(" ", 1)[1] for cmd in self if cmd.split()[0] == actor]

    async def _from_helper(
        self, _: Any, target: str, command_string: str, *args: Any, **kwargs: Any
    ):
        return await self._send(HALError, target, command_string, *args, **kwargs)

    async def _from_macro(
        self, target: str, command_string: str, *args: Any, **kwargs: Any
    ):
        return await self._send(MacroError, target, command_string, *args, **kwargs)

    async def _send(
        self,
        exception: type[Exception],
        target: str,
        command_string: str,
        raise_on_fail: bool = True,
        **kwargs: Any,
    ):
        full_command = f"{target} {command_string}"

        self.append(full_command)
        self.kwargs.append(kwargs)

        for prefix, event in self._blocked.items():
            if full_command.startswith(prefix):
                await event.wait()

        for prefix, duration in self.durations.items():
            if full_command.startswith(prefix):
                for _ in range(duration):
                    await asyncio.sleep(1)

        result: Any = DEFAULT
        for prefix, prefix_result in self._results.items():
            if full_command.startswith(prefix):
                result = prefix_result

        if result is not DEFAULT and result.status.did_fail:
            if raise_on_fail:
                raise exception(f"Command '{full_command}' failed.")
            return result

        for prefix, callback in self._callbacks.items():
            if full_command.startswith(prefix):
                callback()

        return result


class SimulatedObservatory:
    """Keywords and responses common to both observatories."""

    def __init__(self, actor: MockedActor, sent_commands: SentCommands, clock: Clock):
        self.actor = actor
        self.sent = sent_commands
        self.clock = clock

        self.command: Command[HALActor] = Command(actor=actor)

        self.set("apogee", "exposureState", "Done", "science", 1, "file")
        self.set("apogee", "ditherPosition", 13.0, "A")
        self.set("jaeger", "configuration_loaded", *self.configuration_loaded())

        self.sent.reply("jaeger unwind --status", folded=[True])
        self.sent.reply("jaeger ieb status", fbi_led=[0.0, 0.0])

        self.set_guider(1)

        self.sent.on("cherno guide", lambda: self.set_guider(2))
        self.sent.on("cherno stop", lambda: self.set_guider(1))

    @property
    def configuration(self) -> Configuration:
        """The current configuration. Fails if there is none."""

        configuration = self.actor.helpers.jaeger.configuration
        assert configuration is not None

        return configuration

    async def start(self):
        """Processes the initial keywords."""

        await self.clock.settle()
        self.actor.mock_replies.clear()

    @staticmethod
    def configuration_loaded(
        configuration_id: int | None = 123,
        design_id: int | None = 1234,
        field_id: int | None = 12345,
        cloned: bool = False,
    ):
        """Returns the values of the ``configuration_loaded`` keyword."""

        coordinates = [10.0, 60.0, 5.0, 60.0, 100.0]
        return [configuration_id, design_id, field_id, *coordinates, "file", cloned]

    def set(self, model: str, key: str, *value: Any):
        """Updates a keyword with the time of the simulated clock."""

        set_key(self.actor, model, key, *value)
        self.actor.models[model][key].last_seen = self.clock.now

    def set_guider(self, status: int):
        """Sets the status of the guider without waiting for the callback."""

        cherno = self.actor.helpers.cherno
        cherno.status = type(cherno.status)(status)

    def set_rms(self, rms: float):
        """Sets the RMS measured by the guider."""

        self.set("cherno", "guide_rms", 1, rms, rms, rms)

    def messages(self, keyword: str):
        """Returns the values of a keyword output by the actor."""

        replies = self.actor.mock_replies
        return [rep[keyword] for rep in replies if keyword in rep]


class SimulatedAPO(SimulatedObservatory):
    """Simulates the keywords and the response of the actors at APO."""

    LAMPS: ClassVar[list[str]] = ["ff", "HgCd", "Ne"]

    def __init__(self, actor: MockedActor, sent_commands: SentCommands, clock: Clock):
        super().__init__(actor, sent_commands, clock)

        self.sent.durations["boss exposure readout"] = 10

        self.set("boss", "exposureState", "IDLE", 0.0, 0.0)
        self.set("hartmann", "sp1Residuals", 0, 0.0, "OK")

        self.set("mcp", "semaphoreOwner", "TCC:0:0")
        self.set("tcc", "axisBadStatusMask", 0xFF)
        self.set("tcc", "axePos", 121.0, 60.0, 0.0)
        self.set("tcc", "axisCmdState", "Tracking", "Tracking", "Tracking")
        self.set("tcc", "axisErrCode", "OK", "OK", "OK")
        for axis in ["az", "alt", "rot"]:
            self.set("tcc", f"{axis}Stat", 0.0, 0.0, 0.0, 0)

        actor.helpers.apogee.gang_helper.flag = type(
            actor.helpers.apogee.gang_helper.flag
        )(18)

        self.set_ffs("01")
        self.sent.on("mcp ffs.open", lambda: self.set_ffs("10"))
        self.sent.on("mcp ffs.close", lambda: self.set_ffs("01"))

        for lamp in self.LAMPS:
            self.set_lamp(lamp, False, elapsed=1000)
            for state in [True, False]:
                self.sent.on(
                    f"mcp {lamp.lower()}_{'on' if state else 'off'}",
                    lambda lamp=lamp, state=state: self.set_lamp(lamp, state),
                )

    def set_ffs(self, status: str):
        """Sets the status of all the petals of the FFS."""

        self.set("mcp", "ffsStatus", *[status] * 8)

    def set_lamp(
        self,
        lamp: str,
        commanded: bool,
        on: bool | None = None,
        elapsed: float = 0,
    ):
        """Sets the status of a lamp that changed ``elapsed`` seconds ago."""

        on = commanded if on is None else on

        self.set("mcp", f"{lamp}LampCommandedOn", commanded)
        self.set("mcp", f"{lamp}Lamp", *[on] * 4)
        self.actor.models["mcp"][f"{lamp}Lamp"].last_seen = self.clock.now - elapsed


class SimulatedLCO(SimulatedObservatory):
    """Simulates the keywords and the response of the actors at LCO."""

    LAMPS: ClassVar[list[str]] = ["TCS_FF", "HeAr", "Ne"]

    def __init__(self, actor: MockedActor, sent_commands: SentCommands, clock: Clock):
        super().__init__(actor, sent_commands, clock)

        self.sent.durations["yao read"] = 10

        self.set("yao", "sp2_status_names", "IDLE")
        self.set("hartmann", "sp2Residuals", 0, 0.0, "OK")

        for lamp in self.LAMPS:
            self.set_lamp(lamp, "OFF")
            for state in ["ON", "OFF"]:
                self.sent.on(
                    f"lcolamps {state.lower()} {lamp}",
                    lambda lamp=lamp, state=state: self.set_lamp(lamp, state),
                )

    def set_lamp(self, lamp: str, state: str):
        """Sets the status of a lamp."""

        self.set("lcolamps", lamp, state)
