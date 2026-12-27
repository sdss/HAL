#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2021-12-16
# @Filename: apogee.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
import enum
from time import time

from typing import TYPE_CHECKING

from hal import config
from hal.exceptions import HALError

from . import SpectrographHelper
from .lamps import LampsHelperAPO


if TYPE_CHECKING:
    from hal.actor import HALActor, HALCommandType


__all__ = ["APOGEEHelper"]


class APOGEEHelper(SpectrographHelper):
    """APOGEE instrument helper."""

    name = "apogee"

    def __init__(self, actor: HALActor):
        super().__init__(actor)

        self.gang_helper = APOGEEGangHelper(actor)

        # Task that closes the shutter when the current exposure finishes.
        self._close_shutter_task: asyncio.Task | None = None

        # Task that opens the shutter before the expose macro starts.
        self._open_shutter_task: asyncio.Task | None = None

        # Prevents sending a command to the cold shutter while it is moving.
        self._shutter_lock = asyncio.Lock()

    async def shutter(
        self,
        command: HALCommandType,
        open: bool = True,
        shutter: str = "apogee",
        force: bool = False,
    ):
        """Opens/closes the shutter.

        Commanding the cold shutter cancels a close scheduled by
        `.close_shutter_when_done`. Closing it also cancels `.open_shutter_early`.

        Parameters
        ----------
        command
            The command instance to use to command the shutter.
        open
            If `True`, opens the shutter, otherwise closes it.
        shutter
            The shutter to query. Can be ``apogee``, ``calbox``, or ``fpi``.
        force
            If `True`, sends the command to the shutter even if it reports to
            already be in that position.

        Returns
        -------
        shutter_command
            The command sent to the shutter after been awaited for completion or
            `None` if the shutter is already at that position.

        """

        if shutter != "apogee":
            return await self._command_shutter(command, open, shutter, force)

        # Do not let the shutter open after closing it. If the command to open it has
        # already been sent we do not know the position of the shutter.
        if open is False and self._cancel_early_open():
            force = True

        # Do not trust the position if the scheduled task may be closing the shutter.
        if self._cancel_scheduled_close():
            force = True

        async with self._shutter_lock:
            return await self._command_shutter(command, open, shutter, force)

    async def _command_shutter(
        self,
        command: HALCommandType,
        open: bool,
        shutter: str,
        force: bool,
    ):
        """Sends the command to the shutter. See `.shutter`."""

        position = "open" if open is True else "close"

        if force is False:
            current_position = self.get_shutter_position(shutter)
            if current_position is not None and current_position == open:
                return None

        if shutter == "apogee":
            if self.actor.observatory != "APO":
                return True

            shutter_command = await self._send_command(
                command,
                "apogee",
                f"shutter {position}",
                time_limit=config["timeouts"]["apogee_shutter"],
            )

        elif shutter == "fpi":
            shutter_command = await self._send_command(
                command,
                "apogeefpi",
                position,
                time_limit=config["timeouts"]["apogee_shutter"],
            )

        elif shutter == "calbox":
            shutter_command = await self._send_command(
                command,
                "apogeecal",
                "shutterOpen" if open else "shutterClose",
                time_limit=config["timeouts"]["apogee_shutter"],
            )

        else:
            raise ValueError(f"Invalid shutter {shutter}.")

        return shutter_command

    def open_shutter_early(self, command: HALCommandType):
        """Opens the cold shutter in the background, if it is safe to do so.

        Meant to be used before the expose macro starts. If the shutter cannot be
        opened this only reports why, since the expose macro does the same checks and
        opens the shutter if it is still closed. The caller must close the shutter if
        the exposures do not start.

        """

        if self.actor.observatory != "APO":
            return

        if self._open_shutter_task is None or self._open_shutter_task.done():
            self._open_shutter_task = asyncio.create_task(
                self._open_shutter_if_safe(command)
            )

    async def _open_shutter_if_safe(self, command: HALCommandType):
        """Opens the cold shutter after checking the lamps, LEDs, and gang connector."""

        try:
            if self.get_shutter_position("apogee") is True:
                return

            await self._check_safe_to_open(command)

            command.info("Opening the APOGEE shutter before exposing.")
            await self.shutter(command, open=True, shutter="apogee")
        except Exception as err:
            # The command may be done by now.
            self.actor.write("w", text=f"APOGEE shutter not opened early: {err}")

    async def _check_safe_to_open(self, command: HALCommandType):
        """Raises an error if light other than the sky can reach the detectors."""

        led_command = await self._send_command(command, "jaeger", "ieb status")
        try:
            fbi_leds = [float(led) for led in led_command.replies.get("fbi_led")[:2]]
        except (KeyError, TypeError, ValueError):
            raise HALError("the state of the FBI LEDs is unknown.")

        if any(led > 0.1 for led in fbi_leds):
            raise HALError("the FBI LEDs are not off.")

        # The lamps may still be turning off after the calibrations.
        lamps = self.actor.helpers.lamps
        assert isinstance(lamps, LampsHelperAPO)

        start_time = time()
        while not lamps.are_all_off():
            if time() - start_time >= config["timeouts"]["lamps_state"]:
                raise HALError("some lamps are on.")
            await asyncio.sleep(1)

        # Do not wait between these and opening the shutter.
        if self.is_exposing():
            raise HALError("APOGEE is exposing.")

        if not self.gang_helper.at_cartridge():
            raise HALError("the APOGEE gang connector is not at the cart.")

    def _cancel_early_open(self) -> bool:
        """Cancels `.open_shutter_early`. Returns `True` if it was running."""

        task = self._open_shutter_task
        if task is None or task.done():
            return False

        task.cancel()
        self._open_shutter_task = None

        return True

    async def close_shutter_when_done(self, command: HALCommandType):
        """Closes the cold shutter, after the current exposure if there is one.

        If APOGEE is exposing this method returns immediately and the shutter is closed
        in the background when the exposure finishes.

        """

        if self.actor.observatory != "APO" or not self._is_exposing_or_false():
            command.info("Closing APOGEE shutter.")
            await self.shutter(command, open=False, shutter="apogee", force=True)
            return

        command.warning(
            "APOGEE is still exposing. The shutter will be closed when it finishes."
        )

        self._cancel_scheduled_close()
        self._close_shutter_task = asyncio.create_task(
            self._close_shutter_after_exposure(command)
        )

    async def _close_shutter_after_exposure(self, command: HALCommandType):
        """Waits until APOGEE is not exposing and closes the cold shutter."""

        while self._is_exposing_or_false():
            await asyncio.sleep(1)

        # The command that scheduled this may be done, so report using the actor.
        self.actor.write("i", text="APOGEE exposure finished. Closing shutter.")

        try:
            await self.shutter(command, open=False, shutter="apogee", force=True)
        except Exception as err:
            self.actor.write("e", error=f"Failed closing APOGEE shutter: {err}")

    def _is_exposing_or_false(self) -> bool:
        """Like `.is_exposing` but returns `False` if the state is unknown."""

        try:
            return self.is_exposing()
        except ValueError:
            return False

    def _cancel_scheduled_close(self) -> bool:
        """Cancels a scheduled shutter close. Returns `True` if there was one."""

        task = self._close_shutter_task

        # The task itself also calls shutter().
        if task is None or task.done() or task is asyncio.current_task():
            return False

        task.cancel()
        self._close_shutter_task = None

        return True

    def get_shutter_position(self, shutter: str = "apogee") -> bool | None:
        """Returns the shutter status.

        Parameters
        ----------
        shutter
            The shutter to query. Can be ``apogee``, ``calbox``, or ``fpi``.

        Returns
        -------
        shutter_status
            `True` if the shutter is open, `False` if closed, `None` if unknown.

        """

        shutter = shutter.lower()

        if shutter == "apogee":
            limit_switch = self.actor.models["apogee"]["shutterLimitSwitch"]
            if limit_switch is None or None in limit_switch.value:
                return None
            if limit_switch.value[0] is False and limit_switch.value[1] is True:
                return False
            elif limit_switch.value[1] is False and limit_switch.value[0] is True:
                return True
            else:
                return None

        elif shutter == "fpi":
            shutter_position = self.actor.models["apogeefpi"]["shutter_position"]

            if (
                shutter_position is None
                or shutter_position.value[0] is None
                or shutter_position.value[0] == "?"
            ):
                return None
            elif shutter_position.value[0].lower() == "closed":
                return False
            elif shutter_position.value[0].lower() == "open":
                return True
            else:
                return None

        elif shutter == "calbox":
            shutter_position = self.actor.models["apogeecal"]["calShutter"]

            if (
                shutter_position is None
                or shutter_position.value[0] is None
                or shutter_position.value[0] == "?"
            ):
                return None
            else:
                return shutter_position.value[0]
        else:
            raise ValueError(f"Invalid shutter {shutter}.")

    def get_dither_position(self) -> str | None:
        """Returns the dither position or `None` if unknown."""

        position = self.actor.models["apogee"]["ditherPosition"]
        if position is None or None in position.value:
            return None

        # The keyword is "?" if the mechanism is not at a named position.
        return position.value[1] if position.value[1] in ["A", "B"] else None

    async def set_dither_position(
        self,
        command: HALCommandType,
        position: str,
        force: bool = False,
    ):
        """Sets the dither mechanism to the commanded position."""

        position = position.upper()
        if position not in ["A", "B"]:
            raise HALError(f"Invalid dither position {position}.")

        current_position = self.get_dither_position()
        if current_position is None:
            command.warning("Current dither position is unknown.")

        if current_position == position and force is False:
            return None

        dither_command = await self._send_command(
            command,
            "apogee",
            f"dither namedpos={position}",
            time_limit=config["timeouts"]["apogee_dither"],
        )

        return dither_command

    def is_exposing(self):
        """Returns `True` if APOGEE is exposing or stopping."""

        state = self.get_exposure_state()

        return state in ["exposing", "stopping"]

    def get_exposure_state(self) -> str | None:
        exposure_state = self.actor.models["apogee"]["exposureState"]

        if exposure_state.value is None or None in exposure_state.value:
            raise ValueError("Unknown APOGEE exposure state.")

        return exposure_state.value[0].lower()

    async def expose(
        self,
        command: HALCommandType,
        exp_time: float,
        exp_type: str = "object",
        dither_position: str | None = None,
    ):
        """Exposes APOGEE.

        Parameters
        ----------
        command
            The command used to interact with the APOGEE actor.
        exp_time
            The exposure time.
        exp_type
            The exposure type. Valid values are ``object``, ``dark``, ``flat``,
            and ``DomeFlat``.
        dither_position
            The dither position. If `None`, uses the current position.

        """

        if exp_type.lower() not in ["object", "dark", "flat", "domeflat"]:
            raise HALError(f"Invalid exposure type {exp_type}.")

        if dither_position:
            await self.set_dither_position(command, dither_position)

        expose_command = await self._send_command(
            command,
            "apogee",
            f"expose time={exp_time:.1f} object={exp_type.lower()}",
            time_limit=exp_time + config["timeouts"]["expose"],
        )

        return expose_command

    async def expose_dither_pair(
        self,
        command: HALCommandType,
        exp_time: float,
        dither_sequence: str | None = None,
        exp_type: str = "object",
    ):
        """Takes an APOGEE dither set.

        Parameters
        ----------
        command
            The command used to interact with the APOGEE actor.
        exp_time
            The exposure time for each exposure in the dither sequence.
        exp_type
            The exposure type. Valid values are ``object``, ``dark``, and ``flat``.
        dither_sequence
            The dither sequence. If `None` the first dither will be taken at the
            current position and the mechanism will be switched after it.
            Alternatively, a string ``"AB"``, ``"BA"``, etc.

        """

        if dither_sequence is None:
            current = self.get_dither_position()
            if current is None:
                raise HALError("Cannot determine current APOGEE dither position.")
            dither_sequence = current.upper()
            dither_sequence = "AB" if dither_sequence == "A" else "BA"
        else:
            dither_sequence = dither_sequence.upper()
            if dither_sequence not in ["AB", "BA", "AA", "BB"]:
                raise HALError(f"Invalid dither sequence {dither_sequence}.")

        self._start_timer(exp_time * len(dither_sequence))

        try:
            for dither_position in dither_sequence:
                await self.expose(
                    command,
                    exp_time,
                    exp_type=exp_type,
                    dither_position=dither_position,
                )
        finally:
            await self._stop_timer()

    async def abort(self, command: HALCommandType):
        """Aborts the ongoing exposure."""

        if not self.is_exposing():
            return True

        await self._send_command(command, "apogee", "expose stop", time_limit=60)

        # Always command the shutter, even if it is reported as closed.
        await self.shutter(command, open=False, shutter="apogee", force=True)

        return True


class APOGEEGangHelper:
    """Helper for the APOGEE gang connector."""

    def __init__(self, actor: HALActor):
        self.actor = actor
        self.flag: APOGEEGang = APOGEEGang.UNKNWON

        if self.actor.observatory == "APO":
            actor.models["mcp"]["apogeeGang"].register_callback(self._update_flag)

    async def _update_flag(self, value: list):
        """Callback to update the gang connector flag."""

        value = value or [0]
        self.flag = APOGEEGang(int(value[0]))

    def get_position(self) -> APOGEEGang:
        """Return the position of the gang connector."""

        return self.flag

    def at_podium(self):
        """Return True if the gang connector is on the podium."""

        ok = (self.get_position() & APOGEEGang.AT_PODIUM).value > 0
        return ok

    def at_cartridge(self):
        """Returns True if the gang connector is at the cartridge (the FPS)."""

        return self.get_position() == APOGEEGang.AT_FPS_FPI


class APOGEEGang(enum.Flag):
    """Flags for the ``mcp.apogeeGang`` keyword."""

    UNKNWON = 0
    DISCONNECTED = 1
    AT_CART = 2
    AT_PODIUM = 4
    PODIUM_DENSE = 12
    DISCONNECTED_FPI = 17
    AT_FPS_FPI = 18
    AT_PODIUM_SPARSE = 20
    AT_PODIUM_DENSE_FPI = 28
    AT_PODIUM_ONEM = 36
    AT_PODIUM_ONEM_FPI = 52
