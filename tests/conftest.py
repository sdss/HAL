#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2021-03-24
# @Filename: conftest.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
import os

from typing import TYPE_CHECKING, ClassVar

import pytest
from pytest_mock import MockerFixture

from clu import Command
from clu.testing import setup_test_actor
from sdsstools import read_yaml_file

import hal
from hal.actor import HALActor
from hal.helpers import HALHelper, overhead
from hal.macros import Macro, all_macros
from hal.macros.expose import ExposeMacro
from hal.macros.macro import StageType

from .simulation import Clock, MockedActor, SentCommands, SimulatedAPO, SimulatedLCO


if TYPE_CHECKING:
    from collections.abc import Callable
    from unittest.mock import MagicMock

    from typing import Any


config_path = os.path.join(os.path.dirname(hal.__file__), "etc/hal.yml")


@pytest.fixture(autouse=True)
def mock_send_command(mocker: MockerFixture):
    """Prevents sending commands to other actors. By default they all succeed."""

    command = Command()
    command.set_status("done")

    mocker.patch.object(HALHelper, "_send_command", return_value=command)
    mocker.patch.object(Macro, "send_command", return_value=command)


@pytest.fixture(autouse=True)
def mock_overhead_table(mocker: MockerFixture):
    mocker.patch.object(overhead, "Overhead", autospec=True)
    mocker.patch.object(overhead, "database")
    mocker.patch.object(overhead, "PostgresqlDatabase")

    # Do not use a thread, since the simulated clock does not wait for it.
    async def to_thread(func: Callable, *args: Any):
        return func(*args)

    mocker.patch("asyncio.to_thread", side_effect=to_thread)
    mocker.patch.object(overhead.OverheadHelper, "get_next_macro_id", return_value=1)


@pytest.fixture(autouse=True)
def reset_macros(mock_overhead_table: None, mocker: MockerFixture):
    """Reinitialises the macros, which are created only once when imported."""

    mocker.patch.object(ExposeMacro, "_pause_event", asyncio.Event())

    Macro.__RUNNING__.clear()
    for macro in all_macros:
        macro.__dict__.clear()
        macro.__init__()


@pytest.fixture
def sent_commands(mock_send_command: None):
    """Records the commands sent to other actors and controls their result."""

    yield SentCommands()


@pytest.fixture
def clock(mocker: MockerFixture):
    """Replaces ``asyncio.sleep`` with a simulated clock that does not wait."""

    yield Clock(mocker)


@pytest.fixture
async def actor():
    config = read_yaml_file(config_path)

    hal_actor = HALActor.from_config(config)
    hal_actor = await setup_test_actor(hal_actor)

    yield hal_actor

    # Clear replies in preparation for next test.
    hal_actor.mock_replies.clear()


@pytest.fixture
async def lco_actor(monkeypatch: pytest.MonkeyPatch):
    """An actor running at LCO."""

    monkeypatch.setenv("OBSERVATORY", "LCO")

    hal_actor = HALActor.from_config(read_yaml_file(config_path))
    yield await setup_test_actor(hal_actor)


@pytest.fixture
def lco_command(lco_actor: MockedActor):
    yield Command(actor=lco_actor)


@pytest.fixture
def mock_targetdb(mocker: MockerFixture):
    """Mocks the ``targetdb`` queries used to get the field and design mode."""

    targetdb = mocker.patch("hal.helpers.jaeger.targetdb")
    targetdb.database.connected = True
    targetdb.Design.get_by_id.return_value.field.field_id = 12345

    design_mode = targetdb.Design.select.return_value.where.return_value.scalar
    design_mode.return_value = "dark_time"

    yield targetdb


@pytest.fixture
async def apo(
    mock_targetdb: MagicMock,
    actor: MockedActor,
    sent_commands: SentCommands,
    clock: Clock,
):
    """A simulated APO, idle and ready to observe."""

    simulation = SimulatedAPO(actor, sent_commands, clock)
    await simulation.start()

    yield simulation


@pytest.fixture
async def lco(
    mock_targetdb: MagicMock,
    lco_actor: MockedActor,
    sent_commands: SentCommands,
    clock: Clock,
):
    """A simulated LCO, idle and ready to observe."""

    simulation = SimulatedLCO(lco_actor, sent_commands, clock)
    await simulation.start()

    yield simulation


@pytest.fixture(params=["apo", "lco"])
def observatory(request: pytest.FixtureRequest):
    """Runs the test with the two simulated observatories."""

    yield request.getfixturevalue(request.param)


@pytest.fixture
def command(actor: MockedActor):
    yield Command(actor=actor)


@pytest.fixture
def macro(actor: MockedActor, command: Command[HALActor]):
    class MacroTest(Macro):
        name = "macro_test"

        __STAGES__: ClassVar[list[StageType]] = ["stage1", "stage2"]
        __CLEANUP__: ClassVar[list[StageType]] = ["cleanup"]

        async def stage1(self):
            pass

        async def stage2(self):
            pass

        async def cleanup(self):
            pass

    actor.helpers.macros["macro_test"] = MacroTest()
    actor.helpers.macros["macro_test"].reset(command=command)

    yield actor.helpers.macros["macro_test"]
