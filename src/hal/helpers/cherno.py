#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2022-12-25
# @Filename: cherno.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
from enum import Flag
from time import time

from typing import TYPE_CHECKING

from clu.legacy.tron import TronKey

from hal.helpers import HALHelper


if TYPE_CHECKING:
    from hal.actor import HALActor, HALCommandType


__all__ = ["ChernoHelper", "GuiderStatus"]


class GuiderStatus(Flag):
    """Maskbits with the guider status."""

    IDLE = 1 << 0
    EXPOSING = 1 << 1
    PROCESSING = 1 << 2
    CORRECTING = 1 << 3
    STOPPING = 1 << 4
    FAILED = 1 << 5
    WAITING = 1 << 6
    UNKNOWN = 1 << 10

    NON_IDLE = EXPOSING | PROCESSING | CORRECTING | STOPPING | WAITING


class ChernoHelper(HALHelper):
    """Helper to interact with cherno."""

    name = "cherno"

    def __init__(self, actor: HALActor):
        super().__init__(actor)

        self.status = GuiderStatus.UNKNOWN

        # Keep a reference to the tasks so that they are not garbage collected.
        self._background_tasks: set[asyncio.Task] = set()

        self.model = actor.models["cherno"]
        self.model["guider_status"].register_callback(self._guider_status)

    async def _guider_status(self, key: TronKey):
        """Updates the internal guider status."""

        self.status = GuiderStatus(int(key.value[0], 16))

        if self.status.value == 0:
            self.status = GuiderStatus.UNKNOWN

    def is_guiding(self):
        """Returns `True` if the guider is not idle. An unknown status is not guiding."""

        return bool(self.status & GuiderStatus.NON_IDLE)

    def guiding_at_rms(
        self,
        rms: float,
        max_age: float = 120,
        allow_not_guiding: bool = False,
    ):
        """Checks that the guider has reached a given RMS."""

        if not self.is_guiding() and allow_not_guiding is False:
            return False

        guide_rms = self.model["guide_rms"]

        if guide_rms and guide_rms.value and guide_rms.value[3]:
            last_seen = guide_rms.last_seen
            age = time() - last_seen
            if age > max_age:
                return False

            return guide_rms.value[3] <= rms
        else:
            return False

    async def wait_until_guiding(self, max_wait: float) -> bool:
        """Waits until the guider is active, up to ``max_wait`` seconds."""

        interval = 0.5

        elapsed = 0.0
        while not self.is_guiding():
            if elapsed >= max_wait:
                return False
            await asyncio.sleep(interval)
            elapsed += interval

        return True

    async def wait_for_rms(self, rms: float, max_wait: float | None = None):
        """Blocks until a given RMS is reached."""

        interval = 0.5

        elapsed = 0.0
        while True:
            if self.guiding_at_rms(rms):
                return True
            await asyncio.sleep(interval)
            elapsed += interval
            if max_wait and elapsed > max_wait:
                raise TimeoutError()

    async def acquire(
        self,
        command: HALCommandType,
        exposure_time: float = 15,
        max_exposure_time: float = 30,
        dynamic_exposure_time: bool = True,
        target_rms: float | None = None,
        wait: bool | None = None,
        max_iterations: int | None = None,
        wait_time: float | None = None,
    ):
        """Runs the acquisition command.

        Parameters
        ----------
        command
            The command to use to send the acquisition command.
        exposure_time
            The exposure time to use.
        max_exposure_time
            Maximum exposure time if ``dynamic_exposure_time`` is set to True.
        dynamic_exposure_time
            Whether to adjust the exposure time dynamically if the guider fails
            to solve the field.
        target_rms
            The RMS to be reached by the acquisition command. If not specified,
            acquisition will be run in continuous mode.
        wait
            Whether to wait for the acquisition to be complete. If `None`, it will
            block only if ``target_rms`` has been defined.
        max_iterations
            Maximum number of iterations before failing.
        wait_time
            Time to wait between iterations, for example to let the telescope
            settle.

        """

        block = bool((target_rms and wait is None) or wait is True)

        command_str = "acquire -c" if target_rms is None else f"acquire -r {target_rms}"
        command_str += f" -t {exposure_time}"

        if max_iterations:
            command_str += f" -x {max_iterations}"

        if wait_time:
            command_str += f" -w {wait_time}"

        if max_exposure_time:
            command_str += f" --max-exposure-time {max_exposure_time}"

        if dynamic_exposure_time:
            command_str += " --dynamic-exposure-time"

        if block:
            await self._send_command(command, "cherno", command_str)
        else:
            self._send_in_background(command, command_str)

    async def guide(
        self,
        command: HALCommandType,
        exposure_time: float = 15,
        max_exposure_time: float = 30,
        dynamic_exposure_time: bool = True,
        wait_time: float | None = None,
        wait: bool = False,
    ):
        """Start the guide loop.

        Parameters
        ----------
        command
            The command to use to send the acquisition command.
        exposure_time
            The exposure time to use.
        max_exposure_time
            Maximum exposure time if ``dynamic_exposure_time`` is set to True.
        dynamic_exposure_time
            Whether to adjust the exposure time dynamically if the guider fails
            to solve the field.
        wait_time
            Time to wait between iterations, for example to let the telescope
            settle.
        wait
            Whether to wait for the acquisition to be complete. If `None`, it will
            block only if ``target_rms`` has been defined.

        """

        command_str = f"guide -t {exposure_time}"

        if wait_time:
            command_str += f" -w {wait_time}"

        if max_exposure_time:
            command_str += f" --max-exposure-time {max_exposure_time}"

        if dynamic_exposure_time:
            command_str += " --dynamic-exposure-time"

        if wait:
            await self._send_command(command, "cherno", command_str)
        else:
            self._send_in_background(command, command_str)

    def _send_in_background(self, command: HALCommandType, command_str: str):
        """Sends a command without waiting for it, and reports if it fails.

        The command that started it can be done by the time it fails, so the warning
        is output by the actor.

        """

        def done(task: asyncio.Task):
            self._background_tasks.discard(task)
            if not task.cancelled() and (error := task.exception()):
                self.actor.write("w", error=f"Guider stopped unexpectedly: {error}")

        task = asyncio.create_task(self._send_command(command, "cherno", command_str))
        self._background_tasks.add(task)
        task.add_done_callback(done)

    async def stop_guiding(self, command: HALCommandType):
        """Stops the guide loop."""

        await self._send_command(command, "cherno", "stop")

    async def reset_offsets(self, command: HALCommandType):
        """Resets the cherno offsets."""

        await self._send_command(command, "cherno", "offset")
