#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2024-05-30
# @Filename: test_command_auto_pilot.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING

import pytest

from clu import Command

from hal.helpers.jaeger import Configuration
from hal.macros.auto_pilot import AutoPilotMacro
from hal.macros.expose import ExposeMacro
from hal.macros.macro import StageStatus


if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from ..simulation import MockedActor


def _auto_pilot_run_once(macro: AutoPilotMacro):
    async def run_once():
        result = await AutoPilotMacro.run(macro)
        macro.cancelled = True
        return result

    return run_once


@pytest.fixture()
def mock_auto_pilot(actor: MockedActor, mocker: MockerFixture):
    macro = actor.helpers.macros["auto_pilot"]
    assert isinstance(macro, AutoPilotMacro)

    mocker.patch.object(actor.helpers.apogee, "get_exposure_state", return_value="idle")
    mocker.patch.object(actor.helpers.boss, "get_exposure_state", return_value="idle")
    mocker.patch.object(macro.system_state, "exposure_time_remaining", 0.0)

    mocker.patch.object(
        actor.helpers.jaeger,
        "configuration",
        Configuration(
            actor=actor,
            design_id=1,
            configuration_id=1,
            loaded=True,
        ),
    )

    goto_field_macro = actor.helpers.macros["goto_field"]
    mocker.patch.object(goto_field_macro, "run")

    mocker.patch.object(actor.helpers.cherno, "is_guiding", return_value=True)
    mocker.patch.object(actor.helpers.cherno, "guiding_at_rms", return_value=True)

    expose_macro = actor.helpers.macros["expose"]
    mocker.patch.object(expose_macro, "run")

    mocker.patch.object(macro, "run", side_effect=_auto_pilot_run_once(macro))

    yield

    macro._preload_task = None


@pytest.fixture()
def block_load(actor: MockedActor, mock_auto_pilot: None, mocker: MockerFixture):
    """Holds the auto-pilot in the ``load`` stage until the event is set."""

    macro = actor.helpers.macros["auto_pilot"]
    assert isinstance(macro, AutoPilotMacro)

    event = asyncio.Event()
    original_load = macro.load

    async def load():
        await event.wait()
        await original_load()

    mocker.patch.object(macro, "load", load)

    yield event


async def _wait_until_loading(actor: MockedActor):
    """Waits until the auto-pilot is in the ``load`` stage."""

    macro = actor.helpers.macros["auto_pilot"]
    async with asyncio.timeout(5):
        while macro.stage_status["load"] != StageStatus.ACTIVE:
            await asyncio.sleep(0.01)


async def test_command_auto_pilot(actor: MockedActor, mock_auto_pilot: None):
    cmd = await actor.invoke_mock_command("auto-pilot")
    assert cmd.status.did_succeed


async def test_command_auto_pilot_ignores_previous_readout_error(
    actor: MockedActor,
    mock_auto_pilot: None,
):
    actor.helpers.boss.readout_error = "previous error"

    cmd = await actor.invoke_mock_command("auto-pilot")
    assert cmd.status.did_succeed
    assert actor.helpers.boss.readout_error is None


async def test_command_auto_pilot_add_hartmann(
    actor: MockedActor,
    mock_auto_pilot: None,
    mocker: MockerFixture,
):
    mock_goto_reset = mocker.patch.object(actor.helpers.macros["goto_field"], "reset")

    cmd = await actor.invoke_mock_command("auto-pilot --add-hartmann")
    assert cmd.status.did_succeed

    auto_pilot = actor.helpers.macros["auto_pilot"]
    assert isinstance(auto_pilot, AutoPilotMacro)

    assert not auto_pilot.hartmann
    mock_goto_reset.assert_called_with(
        cmd,
        [
            "slew",
            "reconfigure",
            "fvc",
            "reslew",
            "lamps",
            "boss_arcs",
            "acquire",
            "guide",
            "boss_hartmann",
        ],
        open_apogee_shutter=True,
    )

    auto_pilot_hartmann = []
    for reply in cmd.replies:
        if "auto_pilot_hartmann" in reply.message:
            auto_pilot_hartmann.append(reply.message["auto_pilot_hartmann"])
    assert auto_pilot_hartmann == [True, False]


async def test_command_auto_pilot_add_hartmann_while_running(
    actor: MockedActor,
    block_load: asyncio.Event,
    mocker: MockerFixture,
):
    mock_goto_reset = mocker.patch.object(actor.helpers.macros["goto_field"], "reset")

    cmd = actor.invoke_mock_command("auto-pilot")

    await _wait_until_loading(actor)
    await actor.invoke_mock_command("auto-pilot --add-hartmann")
    block_load.set()

    await cmd
    assert cmd.status.did_succeed

    auto_pilot = actor.helpers.macros["auto_pilot"]
    assert isinstance(auto_pilot, AutoPilotMacro)

    assert not auto_pilot.hartmann
    mock_goto_reset.assert_called_with(
        mocker.ANY,
        [
            "slew",
            "reconfigure",
            "fvc",
            "reslew",
            "lamps",
            "boss_arcs",
            "acquire",
            "guide",
            "boss_hartmann",
        ],
        open_apogee_shutter=True,
    )


async def test_command_auto_pilot_add_then_removehartmann_while_running(
    actor: MockedActor,
    block_load: asyncio.Event,
    mocker: MockerFixture,
):
    mock_goto_reset = mocker.patch.object(actor.helpers.macros["goto_field"], "reset")

    cmd = actor.invoke_mock_command("auto-pilot")

    await _wait_until_loading(actor)
    await actor.invoke_mock_command("auto-pilot --add-hartmann")
    await actor.invoke_mock_command("auto-pilot --remove-hartmann")
    block_load.set()

    await cmd
    assert cmd.status.did_succeed

    auto_pilot = actor.helpers.macros["auto_pilot"]
    assert isinstance(auto_pilot, AutoPilotMacro)

    assert not auto_pilot.hartmann
    mock_goto_reset.assert_called_with(
        mocker.ANY,
        [
            "slew",
            "reconfigure",
            "fvc",
            "reslew",
            "lamps",
            "boss_arcs",
            "acquire",
            "guide",
        ],
        open_apogee_shutter=True,
    )


async def test_command_auto_pilot_goto_running(
    actor: MockedActor,
    mock_auto_pilot: None,
    mocker: MockerFixture,
):
    goto = actor.helpers.macros["goto_field"]
    mocker.patch.object(goto, "_running", True)

    wait_until_complete_mock = mocker.patch.object(
        goto,
        "wait_until_complete",
        return_value=True,
    )

    cmd = actor.invoke_mock_command("auto-pilot")
    await cmd

    assert cmd.status.did_succeed

    wait_until_complete_mock.assert_called()


async def test_command_auto_pilot_goto_running_fails(
    actor: MockedActor,
    mock_auto_pilot: None,
    mocker: MockerFixture,
):
    goto = actor.helpers.macros["goto_field"]
    mocker.patch.object(goto, "_running", True)

    wait_until_complete_mock = mocker.patch.object(
        goto,
        "wait_until_complete",
        return_value=False,
    )

    cmd = actor.invoke_mock_command("auto-pilot")
    await cmd

    assert cmd.status.did_fail

    wait_until_complete_mock.assert_called()


@pytest.mark.parametrize("option", ["--stop", "--modify", "--pause", "--resume"])
async def test_command_auto_pilot_not_running(actor: MockedActor, option: str):
    cmd = await actor.invoke_mock_command(f"auto-pilot {option}")

    assert cmd.status.did_fail
    assert "The auto pilot mode is not running" in cmd.replies.get("error")


async def test_command_auto_pilot_running(actor: MockedActor, mocker: MockerFixture):
    """Tests the options that control an auto-pilot that is already running."""

    macro = actor.helpers.macros["auto_pilot"]
    expose = actor.helpers.macros["expose"]
    assert isinstance(expose, ExposeMacro)

    for running in [macro, expose]:
        running.reset(Command(actor=actor))
        mocker.patch.object(running, "_running", True)
    cancel = mocker.patch.object(macro, "cancel")

    cmd = await actor.invoke_mock_command("auto-pilot --pause")
    assert cmd.status.did_succeed
    assert not expose._pause_event.is_set()

    cmd = await actor.invoke_mock_command("auto-pilot --resume")
    assert cmd.status.did_succeed
    assert expose._pause_event.is_set()

    cmd = await actor.invoke_mock_command("auto-pilot --resume --pause")
    assert cmd.status.did_fail

    cmd = await actor.invoke_mock_command("auto-pilot --modify --count 3")
    assert cmd.status.did_succeed
    assert macro.config["count"] == 3
    assert len(expose.expose_helper.boss_exps) == 3

    await actor.invoke_mock_command("auto-pilot --stop")
    cancel.assert_called_with(now=False)
    await actor.invoke_mock_command("auto-pilot --stop --now")
    cancel.assert_called_with(now=True)

    cmd = await actor.invoke_mock_command("auto-pilot")
    assert cmd.status.did_fail
    assert "already running" in cmd.replies.get("error")
