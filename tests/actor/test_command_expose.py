#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2023-01-02
# @Filename: test_command_expose.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
import unittest.mock

from typing import TYPE_CHECKING

import pytest
from pytest_mock import MockerFixture

from clu import Command

from hal import config
from hal.helpers.apogee import APOGEEHelper
from hal.helpers.boss import BOSSHelper
from hal.macros.expose import ExposeMacro
from hal.macros.macro import StageStatus

from ..simulation import as_mock


if TYPE_CHECKING:
    from typing import Any

    from ..simulation import MockedActor


@pytest.fixture
def mock_expose_macro(mocker: MockerFixture, actor: MockedActor):
    macro = actor.helpers.macros["expose"]
    orig_run = macro.run

    macro.run = mocker.AsyncMock()

    yield

    macro.run = orig_run


@pytest.fixture
def macro(mock_expose_macro: None, actor: MockedActor):
    yield actor.helpers.macros["expose"]


@pytest.fixture
def mock_run(actor: MockedActor, mocker: MockerFixture):
    helpers = actor.helpers

    helpers.apogee = mocker.AsyncMock(autospec=APOGEEHelper)
    helpers.apogee.is_exposing = mocker.MagicMock(return_value=False)
    helpers.apogee.get_dither_position = mocker.MagicMock(return_value="A")

    helpers.boss = mocker.AsyncMock(autospec=BOSSHelper)
    helpers.boss.is_exposing = mocker.MagicMock(return_value=False)
    helpers.boss.is_unread = mocker.MagicMock(return_value=False)

    helpers.lamps.list_status = mocker.MagicMock(return_value={})

    yield


async def test_command_expose(actor: MockedActor, macro: ExposeMacro):
    cmd = actor.invoke_mock_command("expose")
    await cmd

    assert cmd.status.did_succeed
    as_mock(macro.run).assert_called()

    assert macro.expose_helper.params.count_boss == 1
    assert macro.expose_helper.params.count_apogee == 1

    assert len(macro.expose_helper.boss_exps) == 1
    assert len(macro.expose_helper.apogee_exps) == 2


async def test_command_expose_count_2(actor: MockedActor, macro: ExposeMacro):
    await actor.invoke_mock_command("expose -c 2")

    assert len(macro.expose_helper.boss_exps) == 2
    assert len(macro.expose_helper.apogee_exps) == 4


async def test_command_expose_count_2_no_pairs(actor: MockedActor, macro: ExposeMacro):
    await actor.invoke_mock_command("expose -c 2 --no-pairs")

    assert len(macro.expose_helper.boss_exps) == 2
    assert len(macro.expose_helper.apogee_exps) == 2

    assert macro.expose_helper.boss_exps[0].exptime == 900
    assert macro.expose_helper.boss_exps[1].exptime == 900
    assert macro.expose_helper.apogee_exps[0].exptime == 980
    assert macro.expose_helper.apogee_exps[1].exptime == 917


async def test_command_expose_count_2_exptime(actor: MockedActor, macro: ExposeMacro):
    await actor.invoke_mock_command("expose -c 2 -b 400")

    assert len(macro.expose_helper.boss_exps) == 2
    assert len(macro.expose_helper.apogee_exps) == 4

    assert macro.expose_helper.boss_exps[0].exptime == 400
    assert macro.expose_helper.apogee_exps[0].exptime == 240
    assert macro.expose_helper.apogee_exps[2].exptime == 209


async def test_command_expose_apogee_exptime(actor: MockedActor, macro: ExposeMacro):
    await actor.invoke_mock_command("expose -a 1000")

    assert len(macro.expose_helper.boss_exps) == 1
    assert len(macro.expose_helper.apogee_exps) == 2

    assert macro.expose_helper.params.readout_matching is False

    assert macro.expose_helper.boss_exps[0].exptime == 1000
    assert macro.expose_helper.apogee_exps[0].exptime == 1000
    assert macro.expose_helper.apogee_exps[1].exptime == 1000


async def test_command_expose_count_apogee_boss(actor: MockedActor, macro: ExposeMacro):
    await actor.invoke_mock_command("expose --count-apogee 2 --count-boss 1")

    assert len(macro.expose_helper.boss_exps) == 1
    assert len(macro.expose_helper.apogee_exps) == 4

    assert macro.expose_helper.params.readout_matching is False

    assert macro.expose_helper.boss_exps[0].exptime == 900
    assert macro.expose_helper.apogee_exps[0].exptime == 900


@pytest.mark.parametrize("instrument", ["boss", "apogee"])
@pytest.mark.parametrize("options", ["", " --no-pairs", " -b 400", " -a 500"])
async def test_command_expose_count_one(
    actor: MockedActor, macro: ExposeMacro, instrument: str, options: str
):
    """With only one of the counts the exposures are the same as with --count."""

    exposures = []
    for count in ["--count 3", f"--count-{instrument} 3"]:
        cmd = await actor.invoke_mock_command(f"expose {count}{options}")
        assert cmd.status.did_succeed

        helper = macro.expose_helper
        exposures.append(
            (
                [exp.exptime for exp in helper.boss_exps],
                [exp.exptime for exp in helper.apogee_exps],
                helper.params.readout_matching,
            )
        )

    assert exposures[0] == exposures[1]
    assert len(exposures[1][0]) == 3
    assert len(exposures[1][1]) == (3 if "no-pairs" in options else 6)


@pytest.mark.parametrize(
    "options,n_boss,n_apogee",
    [
        ("--count-boss 3 --no-apogee", 3, 0),
        ("--count-boss 3 --count-apogee 0", 3, 0),
        ("--count-apogee 3 --no-boss", 0, 6),
        ("--count-apogee 3 --count-boss 0", 0, 6),
    ],
)
async def test_command_expose_count_one_instrument(
    actor: MockedActor, macro: ExposeMacro, options: str, n_boss: int, n_apogee: int
):
    cmd = await actor.invoke_mock_command(f"expose {options}")
    assert cmd.status.did_succeed

    assert len(macro.expose_helper.boss_exps) == n_boss
    assert len(macro.expose_helper.apogee_exps) == n_apogee


async def test_command_expose_fails_exposure_time(
    actor: MockedActor, macro: ExposeMacro
):
    cmd = actor.invoke_mock_command("expose -t 900 -b 400")
    await cmd

    assert cmd.status.did_fail
    as_mock(macro.run).assert_not_called()


async def test_command_expose_fails_count(actor: MockedActor, macro: ExposeMacro):
    cmd = actor.invoke_mock_command("expose -c 2 --count-apogee 3")
    await cmd

    assert cmd.status.did_fail
    as_mock(macro.run).assert_not_called()


async def test_command_expose_fails_reads(actor: MockedActor, macro: ExposeMacro):
    cmd = actor.invoke_mock_command("expose --reads 40 -a 500")
    await cmd

    assert cmd.status.did_fail
    as_mock(macro.run).assert_not_called()


async def test_command_expose_no_boss(actor: MockedActor, macro: ExposeMacro):
    cmd = actor.invoke_mock_command("expose -B")
    await cmd

    assert cmd.status.did_succeed
    as_mock(macro.run).assert_called()

    assert "expose_boss" not in macro.flat_stages
    assert macro.expose_helper.params.readout_matching is False


async def test_command_expose_no_apogee(actor: MockedActor, macro: ExposeMacro):
    cmd = actor.invoke_mock_command("expose -A")
    await cmd

    assert cmd.status.did_succeed
    as_mock(macro.run).assert_called()

    assert "expose_apogee" not in macro.flat_stages
    assert macro.expose_helper.params.readout_matching is False


async def test_command_expose_with_run(actor: MockedActor, mock_run: None):
    helpers = actor.helpers

    expose_macro = helpers.macros["expose"]
    assert isinstance(expose_macro, ExposeMacro)

    cmd = actor.invoke_mock_command("expose -c 2")
    await cmd

    assert cmd.status.did_succeed
    assert expose_macro.expose_helper.running is False

    assert isinstance(helpers.boss.expose, unittest.mock.AsyncMock)
    assert isinstance(helpers.apogee.expose, unittest.mock.AsyncMock)

    assert helpers.boss.expose.call_count == 2
    assert helpers.apogee.expose.call_count == 4


@pytest.mark.parametrize("count", ["-c 2", "--count-boss 2", "--count-apogee 2"])
async def test_command_expose_modify(
    actor: MockedActor, mock_run: None, mocker: MockerFixture, count: str
):
    started = asyncio.Event()
    release = asyncio.Event()

    async def expose(*args: Any, **kwargs: Any):
        started.set()
        await release.wait()

    helpers = actor.helpers

    expose_macro = helpers.macros["expose"]
    assert isinstance(expose_macro, ExposeMacro)

    helpers.apogee.expose = mocker.AsyncMock(side_effect=expose)
    helpers.boss.expose = mocker.AsyncMock(side_effect=expose)

    cmd = actor.invoke_mock_command("expose")
    await asyncio.wait_for(started.wait(), timeout=10)

    assert len(expose_macro.expose_helper.boss_exps) == 1
    assert len(expose_macro.expose_helper.apogee_exps) == 2

    # Modify the macro while the first exposures are running.
    modify_cmd = await actor.invoke_mock_command(f"expose -m {count}")
    assert modify_cmd.status.did_succeed

    release.set()
    await cmd
    assert cmd.status.did_succeed

    assert len(expose_macro.expose_helper.boss_exps) == 2
    assert len(expose_macro.expose_helper.apogee_exps) == 4

    assert helpers.boss.expose.call_count == 2
    assert helpers.apogee.expose.call_count == 4


async def test_command_expose_bright_design(
    actor: MockedActor,
    mocker: MockerFixture,
    macro: ExposeMacro,
):
    actor.helpers.jaeger.configuration = mocker.MagicMock()
    actor.helpers.jaeger.configuration.design_mode = "bright_time"

    await actor.invoke_mock_command("expose")

    assert macro.expose_helper.boss_exps[0].exptime == 730
    assert macro.expose_helper.apogee_exps[0].exptime == 374.0


async def test_command_expose_macro_is_running(
    actor: MockedActor,
    mocker: MockerFixture,
    macro: ExposeMacro,
):
    auto = actor.helpers.macros["auto_pilot"]

    mocker.patch.object(auto, "_running", True)

    cmd = await actor.invoke_mock_command("expose")
    assert cmd.status.did_fail
    assert "A macro is already running." in cmd.replies.get("error")


async def test_command_expose_goto_field_is_running(
    actor: MockedActor,
    mocker: MockerFixture,
    macro: ExposeMacro,
):
    goto = actor.helpers.macros["goto_field"]

    mocker.patch.object(goto, "_running", True)

    cmd = await actor.invoke_mock_command("expose")
    assert cmd.status.did_fail
    assert (
        "The goto-field macro is running but has not reached the acquire"
        in cmd.replies.get("error")
    )


async def test_command_expose_goto_field_is_acquiring(
    actor: MockedActor,
    mocker: MockerFixture,
    macro: ExposeMacro,
):
    goto = actor.helpers.macros["goto_field"]

    mocker.patch.object(goto, "_running", True)
    goto.stage_status["acquire"] = StageStatus.ACTIVE

    cmd = await actor.invoke_mock_command("expose")
    assert cmd.status.did_succeed
    assert (
        "The goto-field macro is running but has reached the acquire"
        in cmd.replies.get("text")
    )


async def test_command_expose_hge_design(
    actor: MockedActor,
    mocker: MockerFixture,
    macro: ExposeMacro,
):
    actor.helpers.jaeger.configuration = mocker.MagicMock()
    actor.helpers.jaeger.configuration.design_mode = "bright_time"

    await actor.invoke_mock_command("expose --reads 70 --count-boss 1 --count-apogee 1")

    assert macro.expose_helper.boss_exps[0].exptime == 742
    assert macro.expose_helper.apogee_exps[0].exptime == 742


async def test_command_expose_goto_field_does_not_expose(
    actor: MockedActor,
    mocker: MockerFixture,
    macro: ExposeMacro,
):
    goto = actor.helpers.macros["goto_field"]
    mocker.patch.object(goto, "_running", True)

    cmd = await actor.invoke_mock_command("expose")
    await asyncio.sleep(0.05)

    assert cmd.status.did_fail
    as_mock(macro.run).assert_not_called()


async def test_command_expose_goto_field_without_acquire(
    actor: MockedActor, macro: ExposeMacro
):
    goto = actor.helpers.macros["goto_field"]
    goto.reset(Command(actor=actor), ["slew"])
    goto._running = True

    cmd = await actor.invoke_mock_command("expose")

    assert cmd.status.did_fail
    assert "goto-field macro is running" in str(cmd.replies.get("error"))


@pytest.mark.parametrize("option", ["--stop", "--modify", "--pause", "--resume"])
async def test_command_expose_not_running(
    actor: MockedActor, macro: ExposeMacro, option: str
):
    cmd = await actor.invoke_mock_command(f"expose {option}")

    assert cmd.status.did_fail
    assert cmd.replies.get("error") == "No expose macro currently running."


async def test_command_expose_running(
    actor: MockedActor, macro: ExposeMacro, mocker: MockerFixture
):
    """Tests the options that control a macro that is already running."""

    macro.reset(Command(actor=actor))
    mocker.patch.object(macro, "_running", True)
    cancel = mocker.patch.object(macro, "cancel")

    cmd = await actor.invoke_mock_command("expose --pause")
    assert cmd.status.did_succeed
    assert not macro._pause_event.is_set()

    cmd = await actor.invoke_mock_command("expose --resume")
    assert cmd.status.did_succeed
    assert macro._pause_event.is_set()

    cmd = await actor.invoke_mock_command("expose --resume --pause")
    assert cmd.status.did_fail

    cmd = await actor.invoke_mock_command("expose --stop")
    assert cmd.status.did_succeed
    cancel.assert_called_once()

    cmd = await actor.invoke_mock_command("expose")
    assert cmd.status.did_fail


async def test_command_expose_run_fails(actor: MockedActor, macro: ExposeMacro):
    as_mock(macro.run).return_value = False
    cmd = await actor.invoke_mock_command("expose")
    assert cmd.status.did_fail


@pytest.mark.parametrize("instrument", ["boss", "apogee"])
async def test_command_expose_enabled_instruments(
    actor: MockedActor,
    macro: ExposeMacro,
    mocker: MockerFixture,
    instrument: str,
):
    mocker.patch.dict(config, {"enabled_instruments": [instrument]})

    await actor.invoke_mock_command("expose")
    assert macro.flat_stages == ["prepare", f"expose_{instrument}", "cleanup"]
