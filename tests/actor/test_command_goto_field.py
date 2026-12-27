#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_command_goto_field.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ..simulation import as_mock


if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from hal.macros.goto_field import GotoFieldAPOMacro

    from ..simulation import SimulatedAPO


@pytest.fixture
def macro(apo: SimulatedAPO, mocker: MockerFixture):
    """The goto-field macro, without running it."""

    macro = apo.actor.helpers.macros["goto_field"]
    mocker.patch.object(macro, "run", return_value=True)

    yield macro


async def test_goto_field_stages(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    cmd = await apo.actor.invoke_mock_command("goto-field -s guide,slew")

    assert cmd.status.did_succeed
    assert macro.stages == ["prepare", "slew", "guide", "cleanup"]
    as_mock(macro.run).assert_called_once()


async def test_goto_field_invalid_stage(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    cmd = await apo.actor.invoke_mock_command("goto-field -s slew,bad")

    assert cmd.status.did_fail
    as_mock(macro.run).assert_not_called()


async def test_goto_field_list_stages(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    cmd = await apo.actor.invoke_mock_command("goto-field --list-stages")

    assert cmd.status.did_succeed
    assert "fvc" in cmd.replies.get("all_stages")
    as_mock(macro.run).assert_not_called()


async def test_goto_field_fails(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    as_mock(macro.run).return_value = False
    cmd = await apo.actor.invoke_mock_command("goto-field -s guide")
    assert cmd.status.did_fail


async def test_goto_field_auto_with_stages(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    cmd = await apo.actor.invoke_mock_command("goto-field --auto -s slew")
    assert cmd.status.did_fail
    assert "--auto cannot be used with custom stages" in cmd.replies.get("error")


async def test_goto_field_auto_no_configuration(
    apo: SimulatedAPO, macro: GotoFieldAPOMacro
):
    apo.actor.helpers.jaeger.configuration = None

    cmd = await apo.actor.invoke_mock_command("goto-field --auto")
    assert cmd.status.did_fail
    assert "No configuration loaded" in cmd.replies.get("error")


async def test_goto_field_auto_cloned(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    apo.configuration.cloned = True

    cmd = await apo.actor.invoke_mock_command("goto-field --auto")
    assert cmd.status.did_succeed
    as_mock(macro.run).assert_not_called()


async def test_goto_field_macro_running(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    apo.actor.helpers.macros["expose"]._running = True

    cmd = await apo.actor.invoke_mock_command("goto-field --auto")
    assert cmd.status.did_fail
    assert "A macro is already running." in cmd.replies.get("error")
    as_mock(macro.run).assert_not_called()


async def test_goto_field_all_stages(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    """All the stages run if neither --auto nor --stages are used."""

    cmd = await apo.actor.invoke_mock_command("goto-field")

    assert cmd.status.did_succeed
    assert macro.stages == ["prepare", *macro.__STAGES__, "cleanup"]
    as_mock(macro.run).assert_called_once()


async def test_goto_field_auto_folded(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    """A cloned design is reconfigured if the robots were folded by the auto-pilot."""

    apo.configuration.cloned = True
    cmd = await apo.actor.invoke_mock_command("goto-field --auto")
    assert cmd.status.did_succeed
    as_mock(macro.run).assert_not_called()

    await apo.clock.settle()  # Let the first command finish.
    apo.actor.helpers.jaeger.start_folding(apo.command)
    cmd = await apo.actor.invoke_mock_command("goto-field --auto")
    assert cmd.status.did_succeed
    assert "reconfigure" in macro.flat_stages


async def test_goto_field_with_hartmann(apo: SimulatedAPO, macro: GotoFieldAPOMacro):
    """The Hartmann stage is added without modifying the original stages."""

    configuration = apo.configuration
    stages = configuration.get_goto_field_stages()
    assert "boss_hartmann" not in stages

    cmd = await apo.actor.invoke_mock_command("goto-field --auto --with-hartmann")

    assert cmd.status.did_succeed
    assert "boss_hartmann" in macro.flat_stages
    assert configuration.get_goto_field_stages() == stages


@pytest.mark.parametrize(
    "options,expected",
    [
        (
            "--fixed-rot --fixed-altaz --alt 50 --az 100 --rot 20",
            "track 100.0, 50.0 mount /rota=20.0 /rottype=mount",
        ),
        # Zero is a valid value. The others are read from the configuration file.
        (
            "--fixed-rot --fixed-altaz --az 0",
            "track 0.0, 70 mount /rota=190 /rottype=mount",
        ),
        (
            "--fixed-rot --rot 0 --alt 50 --az 100",
            "track 10.0, 60.0 icrs /rota=0.0 /rottype=mount",
        ),
    ],
)
async def test_goto_field_fixed_position(
    apo: SimulatedAPO, options: str, expected: str
):
    cmd = await apo.actor.invoke_mock_command(f"goto-field -s slew {options}")

    assert cmd.status.did_succeed
    assert apo.sent.to("tcc")[-2:] == [expected, "axis stop rot"]


async def test_goto_field_fixed_position_is_reset(apo: SimulatedAPO):
    """The options only apply to one run."""

    options = "-s slew --fixed-rot --fixed-altaz"
    for overrides in [" --alt 50 --rot 20", ""]:
        cmd = await apo.actor.invoke_mock_command(f"goto-field {options}{overrides}")
        assert cmd.status.did_succeed

        # Let the actor clear the command before sending the next one.
        await apo.clock.settle()

    assert apo.sent.to("tcc") == [
        "track 121, 50.0 mount /rota=20.0 /rottype=mount",
        "axis stop rot",
        "track 121, 70 mount /rota=190 /rottype=mount",
        "axis stop rot",
    ]
