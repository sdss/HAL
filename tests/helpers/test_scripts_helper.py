#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_scripts_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

import pytest

from clu import Command, CommandStatus


def _done(status: CommandStatus = CommandStatus.DONE):
    """Returns a command that has finished."""

    command = Command()
    command.set_status(status)

    return command


@pytest.fixture
def scripts(apo, tmp_path):
    scripts = apo.actor.helpers.scripts
    scripts.path = tmp_path

    (tmp_path / "good.inp").write_text("# Comment\n10.0 mcp ff.on\napogee status\n")
    (tmp_path / "sleep.inp").write_text("sleep 5\nmcp ff.off\n")

    yield scripts


@pytest.fixture
def mock_command(apo, mocker):
    send_command = mocker.AsyncMock(return_value=_done())
    mocker.patch.object(apo.command, "send_command", new=send_command)
    yield apo.command


async def test_installed_scripts(observatory):
    """All the scripts must have an actor and a command in each step."""

    scripts = observatory.actor.helpers.scripts

    names = scripts.list_scripts()
    assert {"cartchange", "eveningcals", "morningcals", "skyflats"} <= set(names)

    for name in names:
        steps = scripts.get_steps(name)
        assert len(steps) > 0
        for actor, command_string, timeout in steps:
            assert actor.isalpha()
            assert command_string != ""
            assert timeout is None or timeout > 0


async def test_get_steps(scripts):
    assert scripts.get_steps("good") == [
        ("mcp", "ff.on", 10.0),
        ("apogee", "status", None),
    ]

    with pytest.raises(ValueError, match="Cannot find script bad"):
        scripts.get_steps("bad")


async def test_get_steps_blank_lines(scripts):
    (scripts.path / "blank.inp").write_text("\nmcp ff.on\n\n  \t\nmcp ff.off\n\n")
    assert scripts.get_steps("blank") == [
        ("mcp", "ff.on", None),
        ("mcp", "ff.off", None),
    ]


async def test_run(scripts, apo, mock_command, mocker):
    assert await scripts.run("good", mock_command) is True

    assert mock_command.send_command.call_args_list == [
        mocker.call("mcp", "ff.on"),
        mocker.call("apogee", "status"),
    ]
    assert scripts.running == {}
    assert apo.messages("script_step") == [
        'good,"mcp ff.on",1,2',
        'good,"apogee status",2,2',
    ]


async def test_run_without_command(scripts, apo, mocker):
    send_command = mocker.patch.object(
        apo.actor,
        "send_command",
        new=mocker.AsyncMock(return_value=_done()),
    )

    assert await scripts.run("good") is True
    assert send_command.call_count == 2


async def test_run_sleep(scripts, apo, mock_command):
    assert await scripts.run("sleep", mock_command) is True
    assert 5 in apo.clock.sleeps


async def test_run_timeout(scripts, apo, mock_command):
    mock_command.send_command.side_effect = TimeoutError

    assert await scripts.run("good", mock_command) is False
    assert scripts.running == {}
    assert mock_command.send_command.call_count == 1


async def test_run_error(scripts, mock_command):
    mock_command.send_command.side_effect = RuntimeError("bad")

    with pytest.raises(RuntimeError, match="bad"):
        await scripts.run("good", mock_command)
    assert scripts.running == {}


async def test_cancel(scripts, apo, mock_command):
    never = asyncio.Event()

    # Accept the arguments of send_command.
    async def wait(*_):
        await never.wait()

    mock_command.send_command.side_effect = wait

    task = asyncio.create_task(scripts.run("good", mock_command))
    await apo.clock.settle()

    assert list(scripts.running) == ["good"]
    with pytest.raises(RuntimeError, match="already running"):
        await scripts.run("good", mock_command)

    scripts._emit_running(mock_command)
    assert apo.messages("running_scripts")[-1] == "good"

    await scripts.cancel("good")
    assert await task is False
    assert scripts.running == {}

    with pytest.raises(RuntimeError, match="is not running"):
        await scripts.cancel("good")


async def test_run_step_fails(scripts, apo, mock_command):
    """The script continues, but it is reported as failed."""

    failed = _done(CommandStatus.FAILED)
    mock_command.send_command.side_effect = [failed, _done()]

    assert await scripts.run("good", mock_command) is False
    assert mock_command.send_command.call_count == 2
    assert scripts.running == {}

    errors = apo.messages("error")
    assert len(errors) == 2
    assert "step 1 (mcp ff.on) failed. Continuing." in errors[0]
    assert "1 of 2 steps failed (1)." in errors[1]


async def test_run_step_fails_without_command(scripts, apo, mocker):
    send_command = mocker.AsyncMock(return_value=_done(CommandStatus.FAILED))
    mocker.patch.object(apo.actor, "send_command", new=send_command)

    assert await scripts.run("good") is False
    assert send_command.call_count == 2
