#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_command_script.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING

import pytest


if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

    from hal.helpers.scripts import Scripts

    from ..simulation import MockedActor


@pytest.fixture
def scripts(actor: MockedActor, tmp_path: Path):
    scripts = actor.helpers.scripts
    scripts.path = tmp_path
    (tmp_path / "good.inp").write_text("10.0 mcp ff.on\napogee status\n")

    yield scripts


async def test_script_list(actor: MockedActor, scripts: Scripts):
    cmd = await actor.invoke_mock_command("script list")
    assert cmd.status.did_succeed
    assert cmd.replies.get("available_scripts") == ["good"]


async def test_script_get_steps(actor: MockedActor, scripts: Scripts):
    cmd = await actor.invoke_mock_command("script get-steps good")
    assert cmd.status.did_succeed

    replies = [rep.message["text"] for rep in cmd.replies if "text" in rep.message]
    assert replies == ["10.0 mcp ff.on", "apogee status"]

    cmd = await actor.invoke_mock_command("script get-steps bad")
    assert cmd.status.did_fail


@pytest.mark.parametrize("result", [True, False])
async def test_script_run(
    actor: MockedActor, scripts: Scripts, mocker: MockerFixture, result: bool
):
    run = mocker.patch.object(scripts, "run", return_value=result)

    cmd = await actor.invoke_mock_command("script run good")
    assert cmd.status.did_succeed is result
    run.assert_called_once_with("good", cmd)


async def test_script_run_fails(actor: MockedActor, scripts: Scripts):
    cmd = await actor.invoke_mock_command("script run bad")
    assert cmd.status.did_fail

    actor.helpers.macros["expose"]._running = True
    cmd = await actor.invoke_mock_command("script run good")
    assert cmd.status.did_fail
    assert "A macro is already running." in cmd.replies.get("error")


async def test_script_running_and_cancel(actor: MockedActor, scripts: Scripts):
    task = asyncio.create_task(asyncio.Event().wait())
    scripts.running["good"] = task

    cmd = await actor.invoke_mock_command("script running")
    assert cmd.replies.get("running_scripts") == ["good"]

    cmd = await actor.invoke_mock_command("script cancel good")
    assert cmd.status.did_succeed
    await asyncio.sleep(0)
    assert task.cancelled()

    cmd = await actor.invoke_mock_command("script cancel bad")
    assert cmd.status.did_fail
