#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2024-05-21
# @Filename: auto_pilot.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from typing import TYPE_CHECKING, ClassVar

from sdsstools.utils import cancel_task

from hal import config
from hal.exceptions import MacroError
from hal.helpers import get_default_exposure_time
from hal.macros.expose import ExposeMacro
from hal.macros.macro import Macro


if TYPE_CHECKING:
    from hal.helpers.jaeger import Configuration
    from hal.macros.macro import StageType


__all__ = ["AutoPilotMacro"]


@dataclass
class SystemState:
    """Stores the state of the system."""

    macro: AutoPilotMacro

    apogee_exposure_state: str | None = None
    boss_exposure_state: str | None = None

    apogee_exposure_time_remaining: float = 0
    boss_exposure_time_remaining: float = 0
    exposure_time_remaining: float = 0

    def update_exposure_state(self):
        """Updates the exposure state for the current exposures."""

        try:
            self.apogee_exposure_state = self.macro.helpers.apogee.get_exposure_state()
        except ValueError:
            self.apogee_exposure_state = None

        try:
            self.boss_exposure_state = self.macro.helpers.boss.get_exposure_state()
        except ValueError:
            self.boss_exposure_state = None

    def update_time_remaining(self):
        """Updates the remaining time for the current exposures."""

        self.apogee_time_remaining = self.macro.helpers.apogee.exposure_time_remaining
        self.boss_time_remaining = self.macro.helpers.boss.exposure_time_remaining

        self.exposure_time_remaining = max(
            self.apogee_time_remaining,
            self.boss_time_remaining,
        )

    async def wait_integration_done(self, wait_readout_done: bool = False):
        """Blocks until the spectrographs are not exposing."""

        while True:
            apogee_exposing = self.macro.helpers.apogee.is_exposing()
            boss_exposing = self.macro.helpers.boss.is_exposing()

            if apogee_exposing or boss_exposing:
                await asyncio.sleep(1)
                continue

            if wait_readout_done and self.macro.helpers.boss.readout_pending:
                self.macro._auto_pilot_message("Waiting for BOSS to read out")
                await self.macro.helpers.boss.readout(self.macro.command)

            break


class AutoPilotMacro(Macro):
    """Auto pilot macro."""

    name = "auto_pilot"

    __PRECONDITIONS__: ClassVar[list[StageType]] = ["prepare"]
    __STAGES__: ClassVar[list[StageType]] = ["load", "goto_field", "expose"]
    __CLEANUP__: ClassVar[list[StageType]] = ["cleanup"]

    def __init__(self):
        super().__init__()

        self.system_state = SystemState(self)

        self._hartmann: bool = False
        self._preload_task: asyncio.Task | None = None

        # Whether we may have opened the APOGEE shutter before the exposures started.
        self._shutter_opened_early: bool = False

    @property
    def hartmann(self):
        """Returns whether a Hartmann is scheduled."""

        return self._hartmann

    @hartmann.setter
    def hartmann(self, value: bool):
        """Sets whether a Hartmann is to be scheduled."""

        self._hartmann = value

        if self.command:
            self.command.debug(auto_pilot_hartmann=value)

    async def prepare(self):
        """Prepares the auto pilot."""

        # Update spectrograph states.
        self.system_state.update_exposure_state()
        self.system_state.update_time_remaining()

        # If we don't know about the spec states, fail.
        if self.system_state.apogee_exposure_state is None:
            raise MacroError("Cannot determine APOGEE exposure state.")
        if self.system_state.boss_exposure_state is None:
            raise MacroError("Cannot determine BOSS exposure state.")

        # Is there a configuration loaded and has it been observed?
        configuration = self.helpers.jaeger.configuration
        observed = configuration and configuration.observed

        if self.system_state.exposure_time_remaining > 0:
            # We are exposing.
            if self.helpers.jaeger.preloaded or not observed:
                # There is already a preloaded configuration. Just wait
                # until the exposure is done.
                self._auto_pilot_message("Waiting for exposure before loading design")

            else:
                # We need to preload a design.
                await self._preload_design()

            # Now wait until the exposure is done.
            await self.system_state.wait_integration_done()

    async def load(self):
        """Loads a new design."""

        self._check_readout()

        configuration = self.helpers.jaeger.configuration

        if self.helpers.jaeger.preloaded:
            self._auto_pilot_message("Loading preloaded configuration")

            try:
                await self.helpers.jaeger.from_preloaded(self.command)
            except Exception as ee:
                # This mostly can happen if jaeger is restarted after preloading a
                # configuration that HAL had tracked but after the restart does not
                # exist anymore.

                self._auto_pilot_message(f"Preloaded configuration failed: {ee}.", "w")

                self.helpers.jaeger.preloaded = None
                if configuration:
                    configuration.observed = True

                await self.load()
                return

            await self._wait_new_configuration(configuration)

        elif configuration and not configuration.observed:
            self._auto_pilot_message("Found unobserved configuration")

        else:
            self._auto_pilot_message("Loading new design from the queue")
            if not await self.helpers.jaeger.load_from_queue(self.command):
                raise MacroError("Failed loading design")

            await self._wait_new_configuration(configuration)

        if not self.helpers.jaeger.configuration:
            raise MacroError("Failed loading design. No active configuration.")

        c_id = self.helpers.jaeger.configuration.configuration_id
        d_id = self.helpers.jaeger.configuration.design_id
        self._auto_pilot_message(f"Processing configuration {c_id} ({d_id})")

    async def goto_field(self):
        """Runs the go-to field procedure."""

        self._check_readout()

        goto_macro = self.helpers.macros["goto_field"]
        if goto_macro.running:
            self._auto_pilot_message("Waiting for goto-field macro to complete", "w")
            if not await goto_macro.wait_until_complete():
                raise MacroError("Background goto-field failed. Cancelling auto mode.")

        configuration = self.helpers.jaeger.configuration
        if configuration is None:
            raise MacroError("No configuration loaded.")

        # The robots may have been folded without loading a new design, for example if
        # the auto-pilot was stopped. Do not check it for other configurations since
        # that waits until the robots are folded, and we want to start slewing.
        folded = False
        if configuration.goto_complete or configuration.cloned:
            folded = await self.helpers.jaeger.was_folded(self.command)

        if configuration.goto_complete and not folded:
            self._auto_pilot_message("Goto-field already complete")
            return

        stages = configuration.get_goto_field_stages(folded=folded)

        if len(stages) == 0:  # For cloned designs.
            self._auto_pilot_message("Skipping goto-field")
            return

        if self.hartmann and "boss_hartmann" not in stages:
            stages.append("boss_hartmann")

        self._auto_pilot_message("Running goto-field")
        open_shutter = self._can_open_shutter_early()
        self._shutter_opened_early = open_shutter
        goto_macro.reset(self.command, stages, open_apogee_shutter=open_shutter)

        result = await goto_macro.run()

        if self.hartmann and "boss_hartmann" in stages:
            self.hartmann = False

        if not result:
            raise MacroError("Goto-field failed during auto pilot mode.")

    async def expose(self):
        """Exposes the cameras."""

        expose_macro = self.helpers.macros["expose"]
        if expose_macro.running:
            # This should not generally happen because in prepare we waited until any
            # previous exposure was done and reading.
            self._auto_pilot_message("Waiting for expose macro to complete", "w")
            if not await expose_macro.wait_until_complete():
                raise MacroError("Background expose failed. Cancelling auto mode.")

        # If goto-field has already done this, or is doing it, this has no effect.
        if self._can_open_shutter_early():
            self._shutter_opened_early = True
            self.helpers.apogee.open_shutter_early(self.command)

        # Wait until previous exposures are done and read.
        self._auto_pilot_message("Waiting for previous exposures to finish")
        await self.system_state.wait_integration_done(wait_readout_done=True)
        self._check_readout()

        # Make sure guiding is good enough to start exposing.
        # The guide loop starts in the background so it may not be active yet.
        guider_timeout = config["timeouts"]["guider_start"]
        if not await self.helpers.cherno.wait_until_guiding(guider_timeout):
            raise MacroError("Guider is not running. Cannot expose.")

        min_rms = self.config["min_rms"]
        if not self.helpers.cherno.guiding_at_rms(min_rms):
            self._auto_pilot_message("Waiting for guider to converge")
            try:
                await self.helpers.cherno.wait_for_rms(min_rms, max_wait=180)
            except TimeoutError:
                raise MacroError("Timed out waiting for guider to converge.")

        # Calculate expose time and schedule preloading a design.
        # The exposure time depends on the design mode.
        design_mode: str | None = None
        if self.helpers.jaeger.configuration:
            design_mode = self.helpers.jaeger.configuration.design_mode
        exptime = get_default_exposure_time(self.actor.observatory, design_mode)

        count = self.config["count"]
        flushing = config["durations"]["boss"][self.actor.observatory]["flushing"]
        readout = config["durations"]["boss"][self.actor.observatory]["readout"]
        total_time = (exptime + flushing + readout) * count - readout

        # Only expose the enabled instruments.
        enabled_instruments = config["enabled_instruments"]
        expose_stages: list[StageType] = [
            f"expose_{instrument}"
            for instrument in ["boss", "apogee"]
            if instrument in enabled_instruments
        ]
        if len(expose_stages) == 0:
            raise MacroError("No instruments are enabled. Cannot expose.")

        # Without BOSS there are no exposures to match, so split the time that the BOSS
        # exposures would take between all the APOGEE exposures. This gives the same
        # depth as when both instruments are enabled.
        apogee_exptime = exptime
        if "expose_boss" not in expose_stages:
            apogee_exptime = total_time / (2 * count)  # We always take dither pairs.

        # Reset the exposure macro to update ETR but do not start the exposures yet.
        expose_macro.reset(
            self.command,
            expose_stages,
            count_boss=count,
            count_apogee=count,
            boss_exptime=exptime,
            apogee_exptime=apogee_exptime,
            initial_apogee_dither=self.helpers.apogee.get_dither_position() or "A",
        )

        # Calculate the time to preload the next design and schedule it. This may
        # change if the count changes and the ETR does too.
        preload_ahead = self.config["preload_ahead_time"]
        wait_design_load = int(total_time - preload_ahead)
        self._auto_pilot_message(f"Scheduling preload in {wait_design_load} s")

        await self._cancel_preload_task()
        self._preload_task = asyncio.create_task(self._schedule_preload(preload_ahead))

        expose_macro.on_exposed = self._fold_robots

        self._auto_pilot_message("Exposing cameras")
        exposed_ok = await expose_macro.run()

        # From here the cleanup of the expose macro has closed the shutter.
        self._shutter_opened_early = False

        if not exposed_ok:
            raise MacroError("Expose failed during auto mode.")

        # Cancelled macros do not fail. Do not continue with the next design.
        if expose_macro.cancelled:
            self._auto_pilot_message("Expose was cancelled. Stopping auto-pilot.", "w")
            self.cancel(now=False)

    async def cleanup(self):
        """Cleans up after the auto pilot."""

        if self.cancelled or self.failed:
            await self._cancel_preload_task()

            if self._shutter_opened_early:
                self._shutter_opened_early = False
                await self.helpers.apogee.close_shutter_when_done(self.command)

    def _can_open_shutter_early(self) -> bool:
        """Checks if the APOGEE shutter can be opened before the expose macro starts."""

        if "apogee" not in config["enabled_instruments"]:
            return False

        try:
            if self.helpers.apogee.is_exposing():
                return False
        except ValueError:  # Unknown state
            return False

        return self._is_enabled("open_apogee_shutter_early")

    def _is_enabled(self, option: str) -> bool:
        """Returns the value of an option that depends on the observatory."""

        return bool((self.config[option] or {}).get(self.observatory))

    def _fold_robots(self):
        """Starts folding the robots if the next design needs a reconfiguration.

        Called when the exposures finish, while the APOGEE shutter is closing. The
        ``reconfigure`` stage of goto-field waits until the robots are folded.

        """

        if not self._is_enabled("fold_after_expose"):
            return

        # Do not move the robots unless we are going to continue with the next design.
        if self.is_cancelling() or self.cancelled or self.failed:
            return
        if self.helpers.boss.readout_error:
            return

        # If there is nothing preloaded, or if we are not sure that it is not cloned,
        # wait until the design is loaded.
        jaeger = self.helpers.jaeger
        if jaeger.bypassed or not jaeger.preloaded:
            return
        if jaeger.preloaded.cloned is not False:
            return
        # The robots go directly to the new positions, but not if they are folded.
        if jaeger.preloaded.offset:
            return
        if "reconfigure" not in jaeger.preloaded.get_goto_field_stages():
            return

        if self.helpers.apogee.is_exposing() or self.helpers.boss.is_exposing():
            self._auto_pilot_message("Still exposing. Not folding the robots", "w")
            return

        self._auto_pilot_message("Folding the robots for the next design")
        jaeger.start_folding(self.command)

    async def _wait_new_configuration(self, previous: Configuration | None):
        """Waits until the configuration that was just loaded has been processed."""

        max_wait = config["timeouts"]["configuration_loaded"]
        interval = 0.1

        elapsed = 0.0
        while self.helpers.jaeger.configuration is previous:
            if elapsed >= max_wait:
                self._auto_pilot_message("No new configuration was received", "w")
                return

            await asyncio.sleep(interval)
            elapsed += interval

    def _check_readout(self):
        """Fails if a BOSS readout has failed since the auto-pilot started."""

        if error := self.helpers.boss.readout_error:
            raise MacroError(f"BOSS readout failed. Stopping auto-pilot: {error}")

    def _auto_pilot_message(self, message: str, level: str = "i"):
        """Emits a message using the ``auto_pilot_message`` keyword."""

        self.command.write(level, auto_pilot_message=message)

    async def _schedule_preload(self, preload_ahead: float):
        """Preloads the next design after a delay."""

        expose_macro = self.helpers.macros["expose"]
        assert isinstance(expose_macro, ExposeMacro)

        while True:
            await asyncio.sleep(1)

            if not expose_macro.running:
                continue

            if expose_macro.expose_helper.etr <= preload_ahead:
                break

        if self.is_cancelling() or self.cancelled or self.failed:
            self._auto_pilot_message("Auto-pilot was cancelled. Not preloading design.")
            return

        self._auto_pilot_message("Preloading design from the queue")
        preloaded = await self._preload_design(now=True)

        # At this point we consider this configuration has been observed.
        if self.helpers.jaeger.configuration:
            self.helpers.jaeger.configuration.mark_observed()

        # If the preload failed try again, but only if there is time to finish before
        # the exposure ends. After that the next design is loaded from the queue.
        attempt = 1
        while not preloaded and attempt < self.config["preload_max_attempts"]:
            await asyncio.sleep(self.config["preload_retry_delay"])

            if self.is_cancelling() or self.cancelled or self.failed:
                return

            etr = expose_macro.expose_helper.etr
            if not expose_macro.running or etr < self.config["preload_retry_min_etr"]:
                return

            attempt += 1
            self._auto_pilot_message(f"Preload failed. Trying again ({attempt})", "w")
            preloaded = await self._preload_design(now=True)

    async def _preload_design(
        self,
        now: bool = False,
        ahead_time: float | None = None,
    ) -> bool:
        """Preloads a design. Returns `False` if it failed.

        If ``now=True`` or the spectrographs are idle, the design is preloaded
        immediately, otherwise waits until ``ahead_time`` seconds remain in the
        exposure. If ``ahead_time`` is ``None``, defaults to the macro
        configuration ``preload_ahead_time`` value.

        """

        self.system_state.update_time_remaining()

        if now is False and self.system_state.exposure_time_remaining > 0:
            if ahead_time is None:
                ahead_time = self.config["preload_ahead_time"]

            assert ahead_time is not None and ahead_time >= 0
            ahead_time = round(ahead_time, 1)

            self._auto_pilot_message(f"Waiting {ahead_time} s before preloading design")
            while True:
                self.system_state.update_time_remaining()
                if self.system_state.exposure_time_remaining <= ahead_time:
                    break

                await asyncio.sleep(1)

        # Assume that we are exposing BOSS and account for the readout
        # time that is not included in exposure_time_remaining.
        boss_readout = config["durations"]["boss"][self.observatory]["readout"]
        extra_epoch_delay = self.system_state.exposure_time_remaining + boss_readout
        self._auto_pilot_message(f"Preloading with delay {extra_epoch_delay:.1f} s")

        return await self.helpers.jaeger.load_from_queue(
            self.command,
            preload=True,
            extra_epoch_delay=extra_epoch_delay,
        )

    async def _cancel_preload_task(self):
        """Cancels an existing preload task."""

        await cancel_task(self._preload_task)
        self._preload_task = None
