#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2022-12-25
# @Filename: jaeger.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass

from typing import TYPE_CHECKING

from sdssdb.peewee.sdss5db import targetdb

from hal import config
from hal.exceptions import HALError
from hal.helpers import HALHelper


if TYPE_CHECKING:
    from hal.actor import HALActor, HALCommandType


__all__ = ["JaegerHelper"]


@dataclass
class Configuration:
    """Stores information about a configuration."""

    actor: HALActor
    design_id: int
    configuration_id: int | None = None
    field_id: int | None = None
    cloned: bool = False
    # Whether the robots can move from the previous design without being folded. It is
    # only set when the design is preloaded and reset once it has been executed.
    offset: bool = False
    preloaded: bool = False
    loaded: bool = False
    is_rm_field: bool = False
    new_field: bool = True
    observed: bool = False
    readout_failed: bool = False
    goto_complete: bool = False
    design_mode: str | None = None

    def __post_init__(self):
        if self.design_id is None or self.design_id < 0:
            return

        if self.check_db():
            self.set_field_id()

        assert self.loaded or self.preloaded

    def warn(self, message: str):
        """Warns users."""

        assert self.actor
        self.actor.write("w", error=message)

    def mark_observed(self):
        """Marks the configuration as observed, unless a BOSS readout has failed."""

        self.observed = not self.readout_failed

    def mark_readout_failed(self):
        """Marks the configuration as not observed because a BOSS readout failed."""

        self.readout_failed = True
        self.observed = False

        self.actor.write(
            "w",
            text=f"Design {self.design_id} (configuration {self.configuration_id}) "
            "is not marked as observed because the BOSS readout failed.",
        )

    def check_db(self):
        """Checks the database connection or tries to recreate it."""

        if targetdb.database.connected is False:
            self.warn("Cannot connect to database. Reconnecting.")

            if not targetdb.database.connect():
                self.warn(
                    "Cannot connect to database. Field information may be incomplete.",
                )
                return False

        return True

    def set_field_id(self):
        """Finds the field_id for a design and whether it's RM/AQMES."""

        if self.field_id is None:
            try:
                self.field_id = targetdb.Design.get_by_id(self.design_id).field.field_id
            except Exception as err:
                self.warn(f"Failed getting field_id: {err}")
                return

        # Determine if a field is RM/AQMES. Worst case, just assume it is not.
        self.is_rm_field = False
        rm_modes = ["dark_rm", "dark_monit"]

        try:
            self.design_mode = (
                targetdb.Design.select(targetdb.Design.design_mode)
                .where(targetdb.Design.design_id == self.design_id)
                .scalar()
            )
            if self.design_mode is None:
                self.warn(f"Cannot find design_mode_label for design {self.design_id}")
            elif any(self.design_mode.startswith(mode) for mode in rm_modes):
                self.is_rm_field = True
        except Exception as err:
            self.warn(f"Failed determining RM/AQMES: {err}")

        return

    def get_goto_field_stages(self, folded: bool = False):
        """Returns the list of goto-field stages depending on the design mode.

        If ``folded=True`` the robots are not at the positions of the previous design,
        so a cloned configuration also needs to be reconfigured.

        """

        observatory = self.actor.observatory
        goto_auto_mode_stages = config["macros"]["goto_field"]["auto_mode"]

        if self.cloned is True and not folded:
            stages = goto_auto_mode_stages["cloned_stages"][observatory]
        elif self.new_field is False:
            stages = goto_auto_mode_stages["repeat_field_stages"][observatory]
        elif self.is_rm_field is True:
            stages = goto_auto_mode_stages["rm_field_stages"][observatory]
        else:
            stages = goto_auto_mode_stages["new_field_stages"][observatory]

        return list(stages)


class JaegerHelper(HALHelper):
    """Helper to interact with jaeger."""

    name = "jaeger"

    def __init__(self, actor: HALActor):
        super().__init__(actor)

        # A queue of previously loaded configurations. Really we
        # only care about the last one, but who knows?
        self._previous: deque[Configuration] = deque(maxlen=10)

        self.configuration: Configuration | None = None
        self.preloaded: Configuration | None = None

        # Whether the robots have been folded after an exposure, without waiting for
        # goto-field, and the task that does it.
        self._folded_early: bool = False
        self._fold_task: asyncio.Task[bool] | None = None

        self.model = self.actor.models["jaeger"]
        self.model["configuration_loaded"].register_callback(self._configuration_loaded)
        self.model["design_preloaded"].register_callback(self._design_preloaded)

    def warn(self, message: str):
        """Warns users."""

        self.actor.write("w", error=message)

    async def is_folded(self, command: HALCommandType):
        """Checks whether the FPS is folded."""

        cmd = await self._send_command(
            command,
            "jaeger",
            "unwind --status",
            raise_on_fail=True,
        )

        # There are no replies if jaeger is bypassed. Do not guess the state of the FPS.
        try:
            return cmd.replies.get("folded")[0]
        except KeyError:
            raise HALError("Cannot determine if the FPS is folded.")

    async def unwind(self, command: HALCommandType):
        """Unwinds the FPS."""

        cmd = await self._send_command(
            command,
            "jaeger",
            "unwind",
            raise_on_fail=False,
        )

        if cmd.status.did_fail:
            self.warn("Failed unwinding the FPS.")
            return False

        return True

    def start_folding(self, command: HALCommandType):
        """Starts folding the robots in the background.

        Until the robots are reconfigured they are not at the positions of any
        configuration, see `.was_folded`.

        """

        if self._fold_task is not None and not self._fold_task.done():
            return

        self._folded_early = True
        self._fold_task = asyncio.create_task(self._fold(command))

    async def _fold(self, command: HALCommandType) -> bool:
        """Reverses the current configuration. Returns `False` if it fails."""

        try:
            await self._send_command(command, "jaeger", "configuration reverse")
        except Exception as err:
            self.warn(f"Failed folding the robots after the exposure: {err}")
            return False

        return True

    async def wait_folded(self) -> bool:
        """Waits for `.start_folding` to finish. Returns `False` if it failed."""

        if self._fold_task is None:
            return True

        # jaeger continues moving the robots even if whoever is waiting is cancelled.
        return await asyncio.shield(self._fold_task)

    def mark_reconfigured(self):
        """Indicates that the robots are at the positions of the configuration."""

        self._folded_early = False
        self._fold_task = None

    async def was_folded(self, command: HALCommandType) -> bool:
        """Returns `True` if the robots were folded early and not reconfigured since.

        If jaeger is bypassed the state of the robots is not checked.

        """

        if not self._folded_early or self.bypassed:
            return False

        # The robots may have been reconfigured without using goto-field. If folding
        # them failed they can be anywhere, so they must be reconfigured.
        if await self.wait_folded() and not await self.is_folded(command):
            self.mark_reconfigured()

        return self._folded_early

    async def load_from_queue(
        self,
        command: HALCommandType,
        preload: bool = False,
        extra_epoch_delay: float = 0.0,
    ):
        """(Pre-)Loads a design from the queue."""

        verb = "preload" if preload else "load"

        extra_epoch_delay = max(extra_epoch_delay, 0)

        cmd = await self._send_command(
            command,
            "jaeger",
            f"configuration {verb} --extra-epoch-delay {extra_epoch_delay}",
            raise_on_fail=False,
        )

        if cmd.status.did_fail:
            self.warn("Failed loading design from the queue.")
            return False

        return True

    async def from_preloaded(self, command: HALCommandType):
        """Loads a preloaded design."""

        if self.preloaded is None:
            self.warn(
                "No active preloaded design. Will try to load a "
                "preloaded design but it will likely fail.",
            )

        await self._send_command(
            command,
            "jaeger",
            "configuration load --from-preloaded",
        )

    async def _configuration_loaded(self, key):
        """Processes a new configuration loaded."""

        current = self.configuration

        configuration_id = key.value[0]
        design_id = key.value[1]
        field_id = key.value[2]
        is_cloned = key.value[9]

        # First check if we had already preloaded this design.
        if self.preloaded and self.preloaded.design_id == design_id:
            new = self.preloaded

            new.preloaded = False
            new.loaded = True
            new.configuration_id = configuration_id
            new.cloned = is_cloned

            # The field is unknown if the database failed when the design was preloaded.
            if new.field_id is None:
                new.field_id = field_id
        else:
            new = Configuration(
                self.actor,
                design_id,
                configuration_id=configuration_id,
                field_id=field_id,
                cloned=is_cloned,
                preloaded=False,
                loaded=True,
            )

        user_message = f"New configuration: design_id={design_id}, field_id={field_id}."

        if current:
            # Two unknown fields are not the same field.
            same_field = new.field_id is not None and current.field_id == new.field_id
            if current.goto_complete and same_field:
                new.new_field = False
                user_message += " This is a repeat field design."

            self._previous.append(current)

        self.configuration = new
        self.preloaded = None

        self.actor.write("d", text=user_message)

    async def _design_preloaded(self, key):
        """Processes a new preloaded design."""

        design_id = key[0]

        # design_preloaded=-999 is output when the design is actually loaded.
        if design_id < 0:
            self.preloaded = None
            return

        # Wait for a tiny bit since the preloaded_is_cloned key is emitted at the
        # same time as design_preloaded and we want to be sure it has updated.
        # Worst case, it's not critical because when the real configuration is loaded
        # that will be updated.
        await asyncio.sleep(0.5)

        cloned = self.model["preloaded_is_cloned"].value[0]

        # Older versions of jaeger or actorkeys do not have this keyword. In that case,
        # or if it has not been output, fold the robots as usual.
        offset = False
        if "preloaded_is_offset" in self.model:
            offset = self.model["preloaded_is_offset"].value[0] is True

        self.preloaded = Configuration(
            self.actor,
            design_id,
            cloned=cloned,
            offset=offset,
            preloaded=True,
        )
