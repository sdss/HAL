#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_command_status.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import json
import pathlib

from typing import TYPE_CHECKING

import pytest

import hal


if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from ..simulation import Clock, MockedActor, SimulatedLCO, SimulatedObservatory


async def test_status(observatory: SimulatedObservatory):
    actor = observatory.actor
    actor.helpers.macros["expose"]._running = True
    actor.helpers.bypasses.add("jaeger")

    cmd = await actor.invoke_mock_command("status")
    assert cmd.status.did_succeed

    assert cmd.replies.get("running_macros") == ["expose"]
    assert cmd.replies.get("bypasses") == ["jaeger"]
    assert "available_scripts" in actor.mock_replies[1]


async def test_status_full(observatory: SimulatedObservatory):
    actor = observatory.actor

    cmd = await actor.invoke_mock_command("status --full")
    assert cmd.status.did_succeed

    macros = cmd.replies.get("macros")
    assert macros == sorted(actor.helpers.macros)

    status = [rep.message for rep in cmd.replies if "stage_status" in rep.message]
    assert len(status) == len(macros)


@pytest.mark.parametrize("result", [True, False])
@pytest.mark.parametrize(
    "command,name",
    [("test", "test"), ("calibrations apogee-dome-flat", "apogee_dome_flat")],
)
async def test_run_macro_commands(
    actor: MockedActor, mocker: MockerFixture, command: str, name: str, result: bool
):
    """Commands that only run a macro."""

    run = mocker.patch.object(actor.helpers.macros[name], "run", return_value=result)

    cmd = await actor.invoke_mock_command(command)
    assert cmd.status.did_succeed is result
    run.assert_called_once()


async def test_command_test(actor: MockedActor, clock: Clock):
    """Actually runs the test macro."""

    cmd = await actor.invoke_mock_command("test")

    assert cmd.status.did_succeed
    assert not actor.helpers.macros["test"].running


async def test_apogee_dome_flat_lco(lco: SimulatedLCO):
    """The dome flat needs the FFS, which are only available at APO."""

    cmd = await lco.actor.invoke_mock_command("calibrations apogee-dome-flat")

    assert cmd.status.did_fail
    assert not any("expose" in cmd for cmd in lco.sent)


def test_schema_additional_properties():
    path = pathlib.Path(hal.__file__).parent / "etc/schema.json"
    schema = json.loads(path.read_text())

    assert schema.get("additionalProperties") is False
    assert "additionalProperties" not in schema["properties"]


async def test_unknown_keyword_is_rejected(actor: MockedActor):
    actor.write("i", bad_keyword=1)
    assert "Failed validating the reply" in actor.mock_replies[-1]["error"]
