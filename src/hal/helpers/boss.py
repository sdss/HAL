#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2021-12-20
# @Filename: boss.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from functools import partial

from typing import TYPE_CHECKING

from hal import config
from hal.exceptions import HALError

from . import SpectrographHelper


if TYPE_CHECKING:
    from hal.actor import HALActor, HALCommandType


__all__ = ["BOSSHelper"]


class BOSSHelper(SpectrographHelper):
    """Control for BOSS spectrograph."""

    __readout_pending: bool = False
    __readout_task: asyncio.Task | None = None

    # The last exposure commanded with read_async=True, which HAL reads when it is done.
    __exposure_task: asyncio.Task | None = None

    # Waits for an exposure that HAL is no longer following and then reads it.
    __read_when_done_task: asyncio.Task | None = None
    __aborted: bool = False

    name = "boss"

    def __init__(self, actor: HALActor):
        super().__init__(actor)

        #: Error of the last asynchronous readout that failed. It is not cleared by new
        #: exposures or readouts.
        self.readout_error: str | None = None

        self._on_readout_failed: Callable[[], None] | None = None

    @property
    def readout_pending(self) -> bool:
        """True if an exposure readout is pending."""

        if not self.__readout_pending:
            return False

        # The exposure was taken without readout and nobody has started reading it.
        if self.__readout_task is None:
            return True

        return not self.__readout_task.done()

    def clear_readout(self):
        """Clears any pending readouts."""

        self.__readout_pending = False

    def get_exposure_state(self):
        """Returns the exposure state."""

        if self.actor.observatory == "APO":
            exposure_state = self.actor.models["boss"]["exposureState"]

            if exposure_state is None or None in exposure_state.value:
                raise ValueError("Unknown BOSS exposure state.")

            return exposure_state.value[0].lower()

        else:
            exposure_state = self.actor.models["yao"]["sp2_status_names"]

            if exposure_state is None or None in exposure_state.value:
                raise ValueError("Unknown BOSS exposure state.")

            return exposure_state

    def is_exposing(self, reading_ok: bool = True):
        """Returns `True` if the BOSS spectrograph is currently exposing.

        If ``reading_ok=True``, reading the detector does not count as exposing.

        """

        state = self.get_exposure_state()

        if self.actor.observatory == "APO":
            if state in ["idle", "aborted"]:
                return False
            if reading_ok and state in ["reading", "prereading"]:
                return False
        else:
            if "IDLE" in state.value and "READOUT_PENDING" not in state.value:
                return False
            if reading_ok and self.is_reading():
                return False

        return True

    def is_reading(self):
        """Returns `True` if the camera is reading."""

        state = self.get_exposure_state()

        if self.actor.observatory == "APO":
            if state in ["reading", "prereading"]:
                return True
        else:
            # After reading the detector the controller fetches the buffer.
            if "READING" in state.value or "FETCHING" in state.value:
                return True

        return False

    @property
    def will_read_when_done(self) -> bool:
        """True if a cancelled exposure is still running and will be read after it."""

        task = self.__read_when_done_task

        return task is not None and not task.done()

    def is_unread(self) -> bool:
        """Returns `True` if there is a finished exposure that nobody is going to read.

        The spectrograph rejects new exposures until it is read or discarded.

        """

        if self.readout_pending or self.will_read_when_done:
            return False

        # The keywords can change a few seconds before the exposure command finishes.
        if self.__exposure_task and not self.__exposure_task.done():
            return False

        state = self.get_exposure_state()

        if self.actor.observatory == "APO":
            return state == "legible"

        return "IDLE" in state.value and "READOUT_PENDING" in state.value

    def get_unread_message(self) -> str:
        """Returns an error message that explains how to clear an unread exposure."""

        if self.actor.observatory == "APO":
            read, discard = "boss exposure readout", "boss clearExposure"
        else:
            read, discard = "yao read", "yao reset"

        return (
            "BOSS has a finished exposure that has not been read. "
            f"If it is not about to be read, use '{read}' to read it "
            f"or '{discard}' to discard it."
        )

    async def expose(
        self,
        command: HALCommandType,
        exp_time: float = 0.0,
        exp_type: str = "science",
        readout: bool = True,
        read_async: bool = False,
        on_readout_failed: Callable[[], None] | None = None,
    ):
        """Exposes BOSS. If ``readout=False``, does not read the exposure.

        ``on_readout_failed`` is called if ``read_async=True`` and the readout fails.

        If ``read_async=True`` and this coroutine is cancelled, the spectrograph keeps
        exposing and the exposure is read in the background when it finishes, unless
        it is aborted with `.abort`.

        """

        if self.is_unread():
            raise HALError(self.get_unread_message())

        # At LCO the controller rejects new exposures while it is reading.
        reading_ok = self.actor.observatory == "APO"

        if self.readout_pending or self.is_exposing(reading_ok=reading_ok):
            raise HALError(
                "Cannot expose. The camera is exposing or a readout is pending."
            )

        # Forget the readout of the previous exposure.
        self.__readout_task = None
        self._on_readout_failed = on_readout_failed

        self._start_timer(exp_time)

        try:
            if self.actor.observatory == "APO":
                await self._expose_boss_icc(
                    command,
                    exp_time=exp_time,
                    exp_type=exp_type,
                    readout=readout,
                    read_async=read_async,
                )
            else:
                await self._expose_yao(
                    command,
                    exp_time=exp_time,
                    exp_type=exp_type,
                    readout=readout,
                    read_async=read_async,
                )
        finally:
            await self._stop_timer()

    async def _expose_boss_icc(
        self,
        command: HALCommandType,
        exp_time: float = 0.0,
        exp_type: str = "science",
        readout: bool = True,
        read_async: bool = False,
    ):
        """Expose using ``bossICC``."""

        timeout = (
            exp_time
            + config["timeouts"]["expose"]
            + config["timeouts"]["boss_icc_flushing"]
        )

        command_parts = [f"exposure {exp_type}"]

        if exp_type != "bias":
            command_parts.append(f"itime={round(exp_time, 1)}")

        if readout is False or read_async is True:
            command_parts.append("noreadout")
        else:
            timeout += config["timeouts"]["boss_icc_readout"]

        command_string = " ".join(command_parts)

        exposure = self._send_command(
            command,
            "boss",
            command_string,
            time_limit=timeout,
        )

        if readout is True and read_async is True:
            await self._wait_exposure(command, exposure)
            self._start_readout(command, self._on_readout_failed)
            return

        await exposure

        self.__readout_pending = not readout

    async def _expose_yao(
        self,
        command: HALCommandType,
        exp_time: float = 0.0,
        exp_type: str = "science",
        readout: bool = True,
        read_async: bool = False,
    ):
        """Expose using ``yao``."""

        timeout = exp_time + config["timeouts"]["expose"]

        if exp_type == "science":
            exp_type = "object"

        command_parts = [f"expose --{exp_type}"]

        if exp_type != "bias":
            command_parts.append(f"{round(exp_time, 1)}")

        if readout is False or read_async is True:
            command_parts.append("--no-readout")
        else:
            timeout += config["timeouts"]["boss_yao_readout"]

        command_string = " ".join(command_parts)

        exposure = self._send_command(
            command,
            "yao",
            command_string,
            time_limit=timeout,
        )

        if readout is True and read_async is True:
            await self._wait_exposure(command, exposure)
            self._start_readout(command, self._on_readout_failed)
            return

        await exposure

        self.__readout_pending = not readout

    async def _wait_exposure(self, command: HALCommandType, exposure: Coroutine):
        """Waits for an exposure that needs to be read by HAL.

        Cancelling the command does not stop the spectrograph, which then waits for a
        readout and rejects new exposures. In that case, keep waiting for the exposure
        in the background and read it.

        """

        self.__aborted = False

        # Start the task now, and not in the next iteration of the event loop, so that
        # it cannot be cancelled before the exposure has been commanded.
        exposure_task = asyncio.Task(
            exposure,
            loop=asyncio.get_running_loop(),
            eager_start=True,
        )
        self.__exposure_task = exposure_task

        try:
            await asyncio.shield(exposure_task)
        except asyncio.CancelledError:
            self.__read_when_done_task = asyncio.create_task(
                self._read_when_done(command, exposure_task)
            )
            command.warning(
                "BOSS is still exposing. It will be read when it finishes. "
                "Use abort-exposures to discard the exposure."
            )
            raise

    async def _read_when_done(self, command: HALCommandType, exposure: asyncio.Task):
        """Waits until a cancelled exposure finishes and reads it."""

        # The command that started the exposure may be done, so report using the actor.
        try:
            await exposure
        except Exception as err:
            if not self.__aborted:
                self.actor.write("w", text=f"Not reading the BOSS exposure: {err}")
            return

        if self.__aborted:
            return

        self.actor.write("i", text="BOSS exposure finished. Reading it.")

        # Do not use the failure callback. The design was not marked as observed.
        self._start_readout(command, None)

    def _start_readout(
        self,
        command: HALCommandType,
        on_readout_failed: Callable[[], None] | None,
    ):
        """Starts reading the exposure in the background."""

        self.__readout_pending = True

        # We use a _send_command because readout cannot await on itself.
        self.__readout_task = asyncio.create_task(self._send_readout(command))
        self.__readout_task.add_done_callback(
            partial(self._report_readout_failure, on_readout_failed)
        )

    async def _send_readout(self, command: HALCommandType):
        """Commands the spectrograph to read the current exposure."""

        if self.actor.observatory == "APO":
            target, command_string, timeout = (
                "boss",
                "exposure readout",
                "boss_icc_readout",
            )
        else:
            target, command_string, timeout = "yao", "read", "boss_yao_readout"

        return await self._send_command(
            command,
            target,
            command_string,
            time_limit=25.0 + config["timeouts"][timeout],
        )

    def _report_readout_failure(
        self,
        on_readout_failed: Callable[[], None] | None,
        task: asyncio.Task,
    ):
        """Reports if an asynchronous readout has failed.

        The readout may not be awaited, and the command that started it can be done by
        the time it fails, so the error is output by the actor.

        """

        if not task.cancelled() and (error := task.exception()):
            self.readout_error = str(error)
            self.actor.write("e", error=f"BOSS readout failed: {error}")

            if on_readout_failed:
                on_readout_failed()

    async def readout(self, command: HALCommandType):
        """Reads a pending readout."""

        if not self.readout_pending:
            raise HALError("No pending readout.")

        command.debug("Reading pending BOSS exposure.")

        if self.__readout_task:
            await self.__readout_task
        else:
            await self._send_readout(command)

        self.clear_readout()

    async def abort(self, command: HALCommandType):
        """Aborts the ongoing exposure."""

        if not self.is_exposing():
            command.warning("No BOSS exposure to abort.")
            return True

        # Do not read the exposure if it had been cancelled.
        self.__aborted = True

        try:
            await self._send_abort(command)
        except Exception:
            # The exposure may still be running.
            self.__aborted = False
            raise

        return True

    async def _send_abort(self, command: HALCommandType):
        """Commands the spectrograph to abort and discard the exposure."""

        if self.actor.observatory == "LCO":
            await self._send_command(command, "yao", "abort --reset", time_limit=60)
            await self._send_command(
                command,
                "yao",
                "mech close shutter",
                time_limit=20,
            )
        else:
            await self._send_command(command, "boss", "exposure abort", time_limit=60)
            await self._send_command(command, "boss", "clearExposure", time_limit=30)
