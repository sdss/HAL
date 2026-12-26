#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2023-12-05
# @Filename: test_overhead_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
import threading
import time

from typing import TYPE_CHECKING

import pytest
from pytest_mock import MockerFixture

from hal.helpers import overhead
from hal.helpers.overhead import OverheadHelper


if TYPE_CHECKING:
    from hal.actor import HALCommandType
    from hal.macros.macro import Macro


@pytest.fixture()
def overhead_helper(macro: Macro):
    """Returns an ``OverheadHelper`` instance."""

    stage = "stage1"

    yield OverheadHelper(macro, stage, macro_id=macro.macro_id)


async def test_overhead_helper(
    overhead_helper: OverheadHelper,
    command: HALCommandType,
):
    assert isinstance(overhead_helper, OverheadHelper)

    assert overhead_helper.macro.macro_id == 1
    assert overhead_helper.macro_id == 1
    assert overhead_helper.macro is not None
    assert overhead_helper.elapsed is None

    async with overhead_helper:
        await asyncio.sleep(0.5)

    assert overhead_helper.elapsed is not None and overhead_helper.elapsed > 0.4
    assert overhead_helper.start_time is not None
    assert overhead_helper.end_time is not None
    assert overhead_helper.success is True

    assert len(command.replies) == 3
    assert command.replies[-1].message["stage_duration"][0] == "macro_test"


async def test_overhead_helper_timer_not_started(
    overhead_helper: OverheadHelper,
    mocker: MockerFixture,
):
    mocker.patch.object(time, "time", return_value=None)

    with pytest.raises(ValueError):
        async with overhead_helper:
            await asyncio.sleep(0.1)


async def test_overhead_helper_inner_fails(overhead_helper: OverheadHelper):
    with pytest.raises(RuntimeError):
        async with overhead_helper:
            await asyncio.sleep(0.1)
            raise RuntimeError("test error")

    assert overhead_helper.success is False


async def test_overhead_helper_emit_elapsed_none(overhead_helper: OverheadHelper):
    overhead_helper.elapsed = None
    await overhead_helper.emit_keywords()

    command = overhead_helper.macro.command

    assert command.replies[-1].message_code == "w"
    assert "Overhead was not recorded" in command.replies[-1].message["text"]


async def test_overhead_helper_update_database_connect_fails(
    overhead_helper: OverheadHelper,
    mocker: MockerFixture,
):
    db = mocker.patch.object(overhead, "database")
    type(db).connected = mocker.PropertyMock(return_value=False)

    await overhead_helper.update_database()

    command = overhead_helper.macro.command
    assert "Failed connecting to DB" in command.replies[-1].message["text"]


async def test_overhead_helper_update_database_insert_fails(
    overhead_helper: OverheadHelper,
    mocker: MockerFixture,
):
    mocker.patch.object(
        overhead.Overhead,
        "insert",
        side_effect=RuntimeError,
    )

    await overhead_helper.update_database()

    command = overhead_helper.macro.command
    assert "Failed creating overhead record" in command.replies[-1].message["text"]


async def test_overhead_helper_macro_fails(overhead_helper: OverheadHelper):
    async with overhead_helper:
        await overhead_helper.macro.fail_macro("An error was raised.")
        await asyncio.sleep(0.1)

    assert overhead_helper.success is False


async def test_overhead_helper_macro_cancelled(overhead_helper: OverheadHelper):
    async with overhead_helper:
        overhead_helper.macro.cancelled = True
        await asyncio.sleep(0.1)

    assert overhead_helper.success is False


async def test_overhead_database_connection_lost(macro: Macro, mocker: MockerFixture):
    """The macro does not fail if the overheads cannot be recorded."""

    mocker.patch.object(
        overhead.database,
        "atomic",
        side_effect=RuntimeError("connection lost"),
    )

    assert await macro.run() is True
    assert not macro.failed
    assert (
        "Failed creating overhead record: connection lost" in macro.actor.mock_replies
    )


@pytest.mark.parametrize("fails", [True, False])
async def test_overhead_insert(
    overhead_helper: OverheadHelper,
    mocker: MockerFixture,
    fails: bool,
):
    """The connection opened to insert the record is always closed."""

    insert = mocker.patch.object(overhead.Overhead, "insert")
    insert.return_value.execute.side_effect = RuntimeError if fails else None
    postgres = mocker.patch.object(overhead, "PostgresqlDatabase")

    async with overhead_helper:
        pass

    record = insert.call_args.kwargs
    assert record["macro_id"] == 1
    assert record["macro"] == "macro_test"
    assert record["stage"] == "stage1"
    assert record["success"] is True
    assert record["configuration_id"] is None

    postgres.connect.assert_called_once_with(overhead.database)
    postgres.close.assert_called_once_with(overhead.database)


async def test_overhead_does_not_block(
    overhead_helper: OverheadHelper,
    mocker: MockerFixture,
):
    """The event loop runs while the record is being inserted."""

    mocker.stopall()
    mocker.patch.object(overhead, "database")

    inserted = threading.Event()
    results: list[bool] = []
    mocker.patch.object(
        overhead,
        "insert_overhead",
        side_effect=lambda _: results.append(inserted.wait(5)),
    )

    task = asyncio.create_task(overhead_helper.update_database())
    await asyncio.sleep(0.05)
    assert not task.done()

    # This is only reached before the timeout if the loop is not blocked.
    inserted.set()
    await task
    assert results == [True]
