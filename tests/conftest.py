#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2021-03-24
# @Filename: conftest.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

import os

from typing import ClassVar

import pytest
from pytest_mock import MockerFixture

from clu import Command
from clu.testing import setup_test_actor
from sdsstools import read_yaml_file

import hal
from hal.actor import HALActor
from hal.helpers import HALHelper, overhead
from hal.macros import Macro
from hal.macros.macro import StageType


config_path = os.path.join(os.path.dirname(hal.__file__), "etc/hal.yml")


@pytest.fixture(autouse=True)
def mock_send_command(mocker):
    command = Command()
    command.set_status("done")

    HALHelper._send_command = mocker.AsyncMock(return_value=command)
    Macro.send_command = mocker.AsyncMock(return_value=command)


@pytest.fixture(autouse=True)
def mock_overhead_table(mocker: MockerFixture):
    mocker.patch.object(overhead, "Overhead", autospec=True)
    mocker.patch.object(overhead, "database")
    mocker.patch.object(overhead.OverheadHelper, "get_next_macro_id", return_value=1)


@pytest.fixture
async def actor():
    config = read_yaml_file(config_path)

    hal_actor = HALActor.from_config(config)
    hal_actor = await setup_test_actor(hal_actor)

    yield hal_actor

    # Clear replies in preparation for next test.
    hal_actor.mock_replies.clear()


@pytest.fixture
def command(actor):
    yield Command(actor=actor)


@pytest.fixture
def macro(actor: HALActor, command: Command[HALActor]):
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
