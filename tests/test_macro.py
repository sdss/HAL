#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2021-12-20
# @Filename: test_macro.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING

import pytest

from clu import Command, CommandStatus

from hal.exceptions import MacroError
from hal.macros import Macro
from hal.macros.macro import StageStatus


if TYPE_CHECKING:
    from typing import Any

    from pytest_mock import MockerFixture

    from hal.actor import HALCommandType
    from hal.macros.macro import StageType

    from .simulation import MockedActor


# The method is mocked in all the tests. This is the original one.
_send_command = Macro.send_command


def _macro_class(**attributes: Any):
    """Returns a macro with two concurrent stages followed by another one."""

    async def stage(self: Macro):
        return None

    defaults = {
        "name": "macro_test",
        "__PRECONDITIONS__": ["prepare"],
        "__STAGES__": [("stage1", "stage2"), "stage3"],
        "__CLEANUP__": ["cleanup"],
        **dict.fromkeys(["prepare", "stage1", "stage2", "stage3", "cleanup"], stage),
    }

    return type("MacroTest", (Macro,), {**defaults, **attributes})


@pytest.fixture
def concurrent_macro(command: HALCommandType):
    macro = _macro_class()()
    macro.reset(command)

    yield macro


async def test_macro(actor: MockedActor, macro: Macro, command: HALCommandType):
    await macro.run()

    assert len(actor.mock_replies) == 14

    # This checks the first stage_duration
    assert command.replies.get("stage_duration") == ["macro_test", "stage1", 0.0]


async def test_macro_stage_fails(
    actor: MockedActor, macro: Macro, mocker: MockerFixture
):
    stage2 = mocker.patch.object(macro, "stage2", side_effect=MacroError)
    cleanup = mocker.patch.object(macro, "cleanup")

    await macro.run()

    assert macro.running is False

    last_stage_status = actor.mock_replies[-3]["stage_status"]
    assert "stage2,failed" in last_stage_status
    assert "cleanup,finished" in last_stage_status

    last_stage_duration = actor.mock_replies[-1]["stage_duration"]
    assert 'macro_test,"",' in last_stage_duration

    stage2.assert_called()
    cleanup.assert_called()


@pytest.mark.parametrize(
    "attributes,message",
    [
        ({"__PRECONDITIONS__": [("prepare", "stage1")]}, "cannot run in parallel"),
        ({"__CLEANUP__": ["stage3"]}, "cannot be a selectable stage"),
        ({"__STAGES__": ["stage1", "stage1"]}, "Duplicate stages found"),
    ],
)
async def test_macro_bad_stages(attributes: dict[str, Any], message: str):
    with pytest.raises(MacroError, match=message):
        _macro_class(**attributes)()


async def test_macro_no_stages():
    with pytest.raises(MacroError, match="Must override __STAGES__"):
        Macro()


@pytest.mark.parametrize(
    "stages,force,expected",
    [
        (None, False, ["prepare", ("stage1", "stage2"), "stage3", "cleanup"]),
        (["stage3", "stage1"], False, ["prepare", "stage1", "stage3", "cleanup"]),
        (["stage2", "stage1"], False, ["prepare", ("stage1", "stage2"), "cleanup"]),
        (["stage3", "stage1"], True, ["prepare", "stage3", "stage1", "cleanup"]),
        ([("stage3", "stage1")], False, ["prepare", ("stage3", "stage1"), "cleanup"]),
    ],
)
async def test_reset_stages(
    concurrent_macro: Macro,
    command: HALCommandType,
    stages: list[StageType] | None,
    force: bool,
    expected: list[StageType],
):
    concurrent_macro.reset(command, stages, force=force)
    assert concurrent_macro.stages == expected


async def test_reset_fails(concurrent_macro: Macro, command: HALCommandType):
    with pytest.raises(MacroError, match="A new command must be passed"):
        # This is not allowed by the type.
        concurrent_macro.reset(None)  # ty: ignore[invalid-argument-type]

    with pytest.raises(MacroError, match="Unknown stage bad"):
        concurrent_macro.reset(command, ["bad"], force=True)

    with pytest.raises(MacroError, match="No stages found"):
        _macro_class(__PRECONDITIONS__=[], __CLEANUP__=[])().reset(command, [])

    with pytest.raises(MacroError, match="Cannot find method for stage 'stage3'"):
        _macro_class(stage3=None)().reset(command)


async def test_reset_config(concurrent_macro: Macro, command: HALCommandType):
    concurrent_macro._base_config = {"option1": 1, "option2": 2}

    # None does not override the value in the configuration.
    concurrent_macro.reset(command, option1=10, option2=None, option3=None)
    assert concurrent_macro.config == {"option1": 10, "option2": 2, "option3": None}

    concurrent_macro.reset(command, reset_config=False)
    assert concurrent_macro.config["option1"] == 10

    concurrent_macro.reset(command)
    assert concurrent_macro.config["option1"] == 1


async def test_repr(concurrent_macro: Macro):
    assert "name='macro_test'" in repr(concurrent_macro)


async def test_run_not_ready(concurrent_macro: Macro, command: HALCommandType):
    concurrent_macro._running = True
    with pytest.raises(MacroError, match="already running"):
        await concurrent_macro.run()
    concurrent_macro._running = False

    command.finish()
    with pytest.raises(MacroError, match="The command is done"):
        await concurrent_macro.run()

    with pytest.raises(MacroError, match="without an active command"):
        await _macro_class()().run()


async def test_run_all_stages(concurrent_macro: Macro):
    assert await concurrent_macro.run() is True

    assert all(map(concurrent_macro.is_stage_done, concurrent_macro.flat_stages))
    assert not concurrent_macro.failed
    assert Macro.__RUNNING__ == []


async def test_run_stage_is_not_coroutine(command: HALCommandType):
    macro = _macro_class(stage3=lambda self: None)()
    macro.reset(command)

    result = await macro.run()

    assert macro.failed
    assert result is False


async def test_concurrent_stage_fails(command: HALCommandType):
    """If one of the concurrent stages fails the other one is cancelled."""

    cancelled = asyncio.Event()

    async def fail(self: Macro):
        raise MacroError("stage failed")

    async def wait(self: Macro):
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    macro = _macro_class(stage1=fail, stage2=wait)()
    macro.reset(command)

    assert await macro.run() is False
    assert cancelled.is_set()

    assert macro.failed
    assert macro.stage_status["stage1"] == StageStatus.FAILED
    assert macro.stage_status["stage2"] == StageStatus.FAILED
    assert macro.stage_status["cleanup"] == StageStatus.FINISHED
    assert not macro.is_stage_done("stage3")


async def test_stage_fails_cancels_next_stages(command: HALCommandType):
    async def fail(self: Macro):
        raise MacroError("stage failed")

    macro = _macro_class(stage1=fail)()
    macro.reset(command)
    assert await macro.run() is False

    assert macro.stage_status == {
        "prepare": StageStatus.FINISHED,
        "stage1": StageStatus.FAILED,
        "stage2": StageStatus.FAILED,
        "stage3": StageStatus.CANCELLED,
        "cleanup": StageStatus.FINISHED,
    }
    assert not macro.cancelled


async def test_precondition_fails_cancels_all_stages(command: HALCommandType):
    async def fail(self: Macro):
        raise MacroError("prepare failed")

    macro = _macro_class(prepare=fail)()
    macro.reset(command)
    assert await macro.run() is False

    assert macro.stage_status["prepare"] == StageStatus.FAILED
    for stage in ["stage1", "stage2", "stage3"]:
        assert macro.stage_status[stage] == StageStatus.CANCELLED
    assert macro.stage_status["cleanup"] == StageStatus.FINISHED


async def test_cleanup_fails_after_error(command: HALCommandType):
    async def fail(self: Macro):
        raise MacroError("it failed")

    macro = _macro_class(stage3=fail, cleanup=fail)()
    macro.reset(command)

    assert await macro.run() is False
    assert macro.stage_status["cleanup"] == StageStatus.FAILED
    assert not macro.running


async def test_cleanup_fails(command: HALCommandType):
    async def fail(self: Macro):
        raise MacroError("it failed")

    macro = _macro_class(cleanup=fail)()
    macro.reset(command)

    result = await macro.run()

    assert macro.stage_status["cleanup"] == StageStatus.FAILED
    assert result is False


async def test_cancel_during_cleanup(command: HALCommandType):
    """Cancelling is not a failure, but the cleanup is not reported as finished."""

    started = asyncio.Event()

    async def wait(self: Macro):
        started.set()
        await asyncio.Event().wait()

    macro = _macro_class(cleanup=wait)()
    macro.reset(command)

    task = asyncio.create_task(macro.run())
    await started.wait()
    macro.cancel()

    assert await task is True
    assert macro.cancelled
    assert macro.stage_status["cleanup"] == StageStatus.CANCELLED


@pytest.fixture
async def running_macro(command: HALCommandType):
    """A macro in which ``stage3`` is running and waiting for an event."""

    event = asyncio.Event()

    async def wait(self: Macro):
        await event.wait()

    macro = _macro_class(__STAGES__=["stage3", "stage1"], stage3=wait)()
    macro.reset(command)

    task = asyncio.create_task(macro.run())
    while macro.get_active_stages() != ["stage3"]:
        await asyncio.sleep(0)

    yield macro, event, task

    event.set()
    await task


async def test_cancel_now(running_macro: tuple[Macro, asyncio.Event, asyncio.Task]):
    macro, _, task = running_macro
    assert Macro.__RUNNING__ == ["macro_test"]

    macro.cancel(now=True)
    assert await task is True  # Cancelling a macro is not a failure.

    assert macro.cancelled
    assert not macro.running
    assert macro.stage_status["stage3"] == StageStatus.CANCELLED
    assert macro.stage_status["stage1"] == StageStatus.CANCELLED
    assert macro.stage_status["cleanup"] == StageStatus.FINISHED


async def test_cancel_after_stage(
    running_macro: tuple[Macro, asyncio.Event, asyncio.Task],
):
    macro, event, task = running_macro

    macro.cancel(now=False)
    assert macro.is_cancelling()
    assert not task.done()

    event.set()
    await task

    assert macro.cancelled
    assert not macro.is_cancelling()
    assert macro.is_stage_done("stage3")
    assert macro.stage_status["stage1"] == StageStatus.CANCELLED
    assert macro.is_stage_done("cleanup")


async def test_cancel_command(running_macro: tuple[Macro, asyncio.Event, asyncio.Task]):
    """Cancelling the task that runs the macro also runs the cleanup."""

    macro, _, task = running_macro

    task.cancel()
    await task

    assert macro.cancelled
    assert not macro.running
    assert macro.is_stage_done("cleanup")


async def test_cancel_not_running(concurrent_macro: Macro):
    with pytest.raises(MacroError, match="not running"):
        concurrent_macro.cancel()


async def test_wait_until_complete(
    running_macro: tuple[Macro, asyncio.Event, asyncio.Task],
):
    macro, event, _ = running_macro

    waiter = asyncio.create_task(macro.wait_until_complete())
    await asyncio.sleep(0.01)
    assert not waiter.done()

    event.set()
    await waiter
    assert not macro.running


@pytest.mark.parametrize("failed", [True, False])
async def test_wait_until_complete_result(concurrent_macro: Macro, failed: bool):
    concurrent_macro.failed = failed
    assert await concurrent_macro.wait_until_complete() is not failed


async def test_set_stage_status_unknown(concurrent_macro: Macro):
    concurrent_macro.set_stage_status("bad", StageStatus.ACTIVE)
    assert "bad" not in concurrent_macro.stage_status


@pytest.mark.parametrize(
    "status,message",
    [(CommandStatus.FAILED, "failed"), (CommandStatus.TIMEDOUT, "timed out")],
)
async def test_send_command_fails(
    concurrent_macro: Macro,
    command: HALCommandType,
    mocker: MockerFixture,
    status: CommandStatus,
    message: str,
):
    result = Command()
    result.set_status(status)
    send_command = mocker.AsyncMock(return_value=result)
    mocker.patch.object(command, "send_command", new=send_command)

    with pytest.raises(MacroError, match=f"mcp ff.on {message}"):
        await _send_command(concurrent_macro, "mcp", "ff.on", time_limit=5)
    send_command.assert_called_once_with("mcp", "ff.on", time_limit=5)

    assert await _send_command(concurrent_macro, "mcp", "ff.on", False) is result


async def test_send_command_no_command(concurrent_macro: Macro):
    # This is not allowed by the type.
    concurrent_macro.command = None  # ty: ignore[invalid-assignment]
    with pytest.raises(MacroError, match="A command is required"):
        await _send_command(concurrent_macro, "mcp", "ff.on")


@pytest.mark.parametrize("bypass", ["jaeger", "all"])
async def test_send_command_bypassed(
    actor: MockedActor,
    concurrent_macro: Macro,
    command: HALCommandType,
    mocker: MockerFixture,
    bypass: str,
):
    result = Command()
    result.set_status(CommandStatus.DONE)
    send_command = mocker.AsyncMock(return_value=result)
    mocker.patch.object(command, "send_command", new=send_command)

    actor.helpers.bypasses.add(bypass)
    cmd = await _send_command(concurrent_macro, "jaeger", "configuration execute")

    assert cmd.status.did_succeed
    send_command.assert_not_called()
    assert "Bypassing command 'jaeger configuration execute'" in actor.mock_replies

    # The tcc bypass is the only one with a different name.
    await _send_command(concurrent_macro, "lcotcc", "target")
    assert send_command.call_count == (0 if bypass == "all" else 1)
    command.actor.helpers.bypasses.add("tcc")
    send_command.reset_mock()
    await _send_command(concurrent_macro, "lcotcc", "target")
    send_command.assert_not_called()

    # Other actors are only bypassed with "all".
    await _send_command(concurrent_macro, "cherno", "offset")
    assert send_command.call_count == (0 if bypass == "all" else 1)
