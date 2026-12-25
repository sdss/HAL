#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_hal_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

import pytest

from clu import Command, CommandStatus

from hal.exceptions import HALError
from hal.helpers import HALHelper, SpectrographHelper, get_default_exposure_time


# The method is mocked in all the tests. This is the original one.
_send_command = HALHelper._send_command


@pytest.fixture
def tron(actor, mocker):
    """Mocks the connection to Tron."""

    actor.tron = mocker.MagicMock()
    actor.tron.connected.return_value = True

    yield actor.tron


def _mock_result(command, mocker, status: CommandStatus):
    result = Command()
    result.set_status(status)

    return mocker.patch.object(
        command,
        "send_command",
        new=mocker.AsyncMock(return_value=result),
    )


async def test_send_command(actor, command, tron, mocker):
    mock = _mock_result(command, mocker, CommandStatus.DONE)

    helper = actor.helpers.ffs
    result = await _send_command(helper, command, "mcp", "ffs.open", time_limit=5)

    assert result.status.did_succeed
    mock.assert_called_once_with("mcp", "ffs.open", time_limit=5)


@pytest.mark.parametrize(
    "status,message",
    [(CommandStatus.FAILED, "failed"), (CommandStatus.TIMEDOUT, "timed out")],
)
async def test_send_command_fails(actor, command, tron, mocker, status, message):
    _mock_result(command, mocker, status)
    helper = actor.helpers.ffs

    with pytest.raises(HALError, match=f"'mcp ffs.open' {message}"):
        await _send_command(helper, command, "mcp", "ffs.open")

    result = await _send_command(
        helper,
        command,
        "mcp",
        "ffs.open",
        raise_on_fail=False,
    )
    assert result.status.did_fail


async def test_send_command_not_connected(actor, command, tron):
    tron.connected.return_value = False

    with pytest.raises(HALError, match="Not connected to Tron"):
        await _send_command(actor.helpers.ffs, command, "mcp", "ffs.open")


@pytest.mark.parametrize("bypass", ["ffs", "all"])
async def test_send_command_bypassed(actor, command, tron, mocker, bypass):
    mock = _mock_result(command, mocker, CommandStatus.FAILED)
    actor.helpers.bypasses.add(bypass)

    result = await _send_command(actor.helpers.ffs, command, "mcp", "ffs.open")

    assert result.status.did_succeed
    mock.assert_not_called()


async def test_spectrograph_helper_is_exposing_not_implemented(actor):
    with pytest.raises(NotImplementedError):
        SpectrographHelper(actor).is_exposing()


async def test_spectrograph_timer_cancelled(actor):
    helper = SpectrographHelper(actor)
    helper._exposure_time_remaining = 100

    task = asyncio.create_task(helper._timer())
    await asyncio.sleep(0.01)
    task.cancel()
    await task

    assert helper._exposure_time_remaining == 0


@pytest.mark.parametrize(
    "observatory,design_mode,expected",
    [
        ("APO", None, 900),
        ("APO", "dark_time", 900),
        ("APO", "bright_time", 730),
        ("lco", "bright_time", 900),
    ],
)
def test_get_default_exposure_time(observatory, design_mode, expected):
    assert get_default_exposure_time(observatory, design_mode) == expected
