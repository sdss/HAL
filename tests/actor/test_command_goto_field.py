#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_command_goto_field.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import pytest


@pytest.fixture
def macro(apo, mocker):
    """The goto-field macro, without running it."""

    macro = apo.actor.helpers.macros["goto_field"]
    mocker.patch.object(macro, "run", return_value=True)

    yield macro


async def test_goto_field_stages(apo, macro):
    cmd = await apo.actor.invoke_mock_command("goto-field -s guide,slew")

    assert cmd.status.did_succeed
    assert macro.stages == ["prepare", "slew", "guide", "cleanup"]
    macro.run.assert_called_once()


async def test_goto_field_invalid_stage(apo, macro):
    cmd = await apo.actor.invoke_mock_command("goto-field -s slew,bad")

    assert cmd.status.did_fail
    macro.run.assert_not_called()


async def test_goto_field_list_stages(apo, macro):
    cmd = await apo.actor.invoke_mock_command("goto-field --list-stages")

    assert cmd.status.did_succeed
    assert "fvc" in cmd.replies.get("all_stages")
    macro.run.assert_not_called()


async def test_goto_field_fails(apo, macro):
    macro.run.return_value = False
    cmd = await apo.actor.invoke_mock_command("goto-field -s guide")
    assert cmd.status.did_fail


async def test_goto_field_auto_with_stages(apo, macro):
    cmd = await apo.actor.invoke_mock_command("goto-field --auto -s slew")
    assert cmd.status.did_fail
    assert "--auto cannot be used with custom stages" in cmd.replies.get("error")


async def test_goto_field_auto_no_configuration(apo, macro):
    apo.actor.helpers.jaeger.configuration = None

    cmd = await apo.actor.invoke_mock_command("goto-field --auto")
    assert cmd.status.did_fail
    assert "No configuration loaded" in cmd.replies.get("error")


async def test_goto_field_auto_cloned(apo, macro):
    apo.actor.helpers.jaeger.configuration.cloned = True

    cmd = await apo.actor.invoke_mock_command("goto-field --auto")
    assert cmd.status.did_succeed
    macro.run.assert_not_called()


async def test_goto_field_macro_running(apo, macro):
    apo.actor.helpers.macros["expose"]._running = True

    cmd = await apo.actor.invoke_mock_command("goto-field --auto")
    assert cmd.status.did_fail
    assert "A macro is already running." in cmd.replies.get("error")
    macro.run.assert_not_called()


async def test_goto_field_all_stages(apo, macro):
    """All the stages run if neither --auto nor --stages are used."""

    cmd = await apo.actor.invoke_mock_command("goto-field")

    assert cmd.status.did_succeed
    assert macro.stages == ["prepare", *macro.__STAGES__, "cleanup"]
    macro.run.assert_called_once()


async def test_goto_field_with_hartmann(apo, macro):
    """The Hartmann stage is added without modifying the original stages."""

    configuration = apo.actor.helpers.jaeger.configuration
    stages = configuration.get_goto_field_stages()
    assert "boss_hartmann" not in stages

    cmd = await apo.actor.invoke_mock_command("goto-field --auto --with-hartmann")

    assert cmd.status.did_succeed
    assert "boss_hartmann" in macro.flat_stages
    assert configuration.get_goto_field_stages() == stages


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="BUG: --alt, --az, and --rot are ignored and the telescope is slewed to the "
    "position in the configuration file.",
)
async def test_goto_field_fixed_position(apo):
    cmd = await apo.actor.invoke_mock_command(
        "goto-field -s slew --fixed-rot --fixed-altaz --alt 50 --az 100 --rot 20"
    )

    assert cmd.status.did_succeed
    assert "tcc track 100.0, 50.0 mount /rota=20.0 /rottype=mount" in apo.sent
