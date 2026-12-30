#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2024-05-21
# @Filename: test_boss_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING

import pytest
import pytest_mock

from clu import Command

from hal.exceptions import HALError


if TYPE_CHECKING:
    from typing import Any

    from ..simulation import (
        MockedActor,
        SimulatedAPO,
        SimulatedLCO,
        SimulatedObservatory,
    )


async def sleeper(*args: Any, **kwargs: Any):
    await asyncio.sleep(1)


class MockKey:
    def __init__(self, value: Any):
        self.value = value if isinstance(value, (list, tuple)) else [value]


async def test_is_exposing(actor: MockedActor, monkeypatch: pytest.MonkeyPatch):
    boss_helper = actor.helpers.boss

    monkeypatch.setitem(actor.models["boss"], "exposureState", MockKey("idle"))

    assert not boss_helper.is_exposing()
    assert not boss_helper.readout_pending


async def test_time_remaining(
    actor: MockedActor,
    monkeypatch: pytest.MonkeyPatch,
    mocker: pytest_mock.MockerFixture,
):
    boss_helper = actor.helpers.boss

    mocker.patch.object(boss_helper, "_expose_boss_icc", side_effect=sleeper)

    monkeypatch.setitem(actor.models["boss"], "exposureState", MockKey("idle"))

    command = Command("", actor=actor)
    expose_task = asyncio.create_task(boss_helper.expose(command, 1))

    await asyncio.sleep(0.2)
    monkeypatch.setitem(actor.models["boss"], "exposureState", MockKey("exposing"))

    assert (
        boss_helper.exposure_time_remaining > 0
        and boss_helper.exposure_time_remaining < 1
    )

    await expose_task
    assert boss_helper.exposure_time_remaining == 0


@pytest.mark.parametrize(
    "state,reading_ok,is_exposing,is_reading",
    [
        ("IDLE", True, False, False),
        ("ABORTED", True, False, False),
        ("INTEGRATING", True, True, False),
        ("READING", True, False, True),
        ("READING", False, True, True),
        ("PREREADING", True, False, True),
    ],
)
async def test_exposure_state_apo(
    apo: SimulatedAPO, state: str, reading_ok: bool, is_exposing: bool, is_reading: bool
):
    boss = apo.actor.helpers.boss
    apo.set("boss", "exposureState", state, 0.0, 0.0)

    assert boss.is_exposing(reading_ok=reading_ok) is is_exposing
    assert boss.is_reading() is is_reading


@pytest.mark.parametrize(
    "state,reading_ok,is_exposing",
    [
        (["IDLE"], True, False),
        (["IDLE"], False, False),
        (["EXPOSING", "READOUT_PENDING"], True, True),
        (["IDLE", "READOUT_PENDING"], True, True),
        (["READING"], True, False),
        (["READING"], False, True),
        (["FETCHING"], True, False),
        (["FETCHING"], False, True),
    ],
)
async def test_is_exposing_lco(
    lco: SimulatedLCO, state: list[str], reading_ok: bool, is_exposing: bool
):
    lco.set("yao", "sp2_status_names", *state)
    assert lco.actor.helpers.boss.is_exposing(reading_ok=reading_ok) is is_exposing


async def test_is_reading_lco(lco: SimulatedLCO):
    boss = lco.actor.helpers.boss

    for state in ["READING", "FETCHING"]:
        lco.set("yao", "sp2_status_names", state)
        assert boss.is_reading()

    lco.set("yao", "sp2_status_names", "IDLE", "READOUT_PENDING")
    assert not boss.is_reading()


@pytest.mark.parametrize("state", ["IDLE", "EXPOSING"])
async def test_is_reading_lco_not_reading(lco: SimulatedLCO, state: str):
    lco.set("yao", "sp2_status_names", state)
    assert not lco.actor.helpers.boss.is_reading()


async def test_exposure_state_unknown(observatory: SimulatedObservatory):
    boss = observatory.actor.helpers.boss
    if observatory.actor.observatory == "APO":
        observatory.set("boss", "exposureState", None, None, None)
    else:
        observatory.set("yao", "sp2_status_names", None)

    with pytest.raises(ValueError, match="Unknown BOSS exposure state"):
        boss.is_exposing()


@pytest.mark.parametrize(
    "kwargs,expected,time_limit",
    [
        ({"exp_time": 10}, "exposure science itime=10", 142),
        ({"exp_type": "bias"}, "exposure bias", 132),
        (
            {"exp_time": 10, "exp_type": "arc", "readout": False},
            "exposure arc itime=10 noreadout",
            60,
        ),
    ],
)
async def test_expose_apo(
    apo: SimulatedAPO, kwargs: dict[str, Any], expected: str, time_limit: int
):
    await apo.actor.helpers.boss.expose(apo.command, **kwargs)

    assert apo.sent == [f"boss {expected}"]
    assert apo.sent.kwargs[0]["time_limit"] == time_limit


@pytest.mark.parametrize(
    "kwargs,expected,time_limit",
    [
        ({"exp_time": 10}, "expose --object 10", 70),
        ({"exp_type": "bias"}, "expose --bias", 60),
        (
            {"exp_time": 10, "exp_type": "arc", "readout": False},
            "expose --arc 10 --no-readout",
            35,
        ),
    ],
)
async def test_expose_lco(
    lco: SimulatedLCO, kwargs: dict[str, Any], expected: str, time_limit: int
):
    await lco.actor.helpers.boss.expose(lco.command, **kwargs)

    assert lco.sent == [f"yao {expected}"]
    assert lco.sent.kwargs[0]["time_limit"] == time_limit


async def test_expose_read_async(observatory: SimulatedObservatory):
    boss = observatory.actor.helpers.boss

    is_apo = observatory.actor.observatory == "APO"
    readout = "boss exposure readout" if is_apo else "yao read"
    readout_event = observatory.sent.block(readout)

    await boss.expose(observatory.command, 10, read_async=True)
    assert boss.readout_pending

    # Cannot expose until the readout is complete.
    with pytest.raises(HALError, match="a readout is pending"):
        await boss.expose(observatory.command, 10)

    readout_event.set()
    await boss.readout(observatory.command)
    assert not boss.readout_pending

    if is_apo:
        exposure = "boss exposure science itime=10 noreadout"
    else:
        exposure = "yao expose --object 10 --no-readout"
    assert observatory.sent == [exposure, readout]


async def test_expose_already_exposing(apo: SimulatedAPO):
    apo.set("boss", "exposureState", "INTEGRATING", 100.0, 50.0)

    with pytest.raises(HALError, match="The camera is exposing"):
        await apo.actor.helpers.boss.expose(apo.command, 10)


async def test_expose_while_reading_lco(lco: SimulatedLCO):
    """The controller rejects exposures while reading."""

    lco.set("yao", "sp2_status_names", "READING")

    with pytest.raises(HALError, match="The camera is exposing"):
        await lco.actor.helpers.boss.expose(lco.command, 10)
    assert lco.sent == []


async def test_abort_while_reading_lco(lco: SimulatedLCO):
    """Aborting while reading would lose the exposure."""

    lco.set("yao", "sp2_status_names", "READING")

    assert await lco.actor.helpers.boss.abort(lco.command) is True
    assert lco.sent == []


async def test_readout_nothing_pending(apo: SimulatedAPO):
    boss = apo.actor.helpers.boss
    await boss.expose(apo.command, 10)

    with pytest.raises(HALError, match="No pending readout"):
        await boss.readout(apo.command)


async def test_clear_readout(apo: SimulatedAPO):
    boss = apo.actor.helpers.boss
    apo.sent.block("boss exposure readout")

    await boss.expose(apo.command, 10, read_async=True)
    assert boss.readout_pending

    boss.clear_readout()
    assert not boss.readout_pending


@pytest.mark.parametrize("previous_async", [False, True])
async def test_readout_after_expose_without_readout(
    observatory: SimulatedObservatory, previous_async: bool
):
    boss = observatory.actor.helpers.boss

    if previous_async:
        await boss.expose(observatory.command, 10, read_async=True)
        await boss.readout(observatory.command)

    observatory.sent.clear()
    await boss.expose(observatory.command, 10, readout=False)
    assert boss.readout_pending is True

    # Cannot expose again until the exposure has been read.
    with pytest.raises(HALError, match="a readout is pending"):
        await boss.expose(observatory.command, 10)

    await boss.readout(observatory.command)
    assert boss.readout_pending is False

    is_apo = observatory.actor.observatory == "APO"
    assert len(observatory.sent) == 2
    assert observatory.sent[-1] == ("boss exposure readout" if is_apo else "yao read")
    assert observatory.sent.kwargs[-1]["time_limit"] == (107 if is_apo else 60)


async def test_expose_fails_stops_timer(apo: SimulatedAPO):
    boss = apo.actor.helpers.boss

    apo.sent.fail("boss exposure")
    with pytest.raises(HALError):
        await boss.expose(apo.command, 1000)

    timer = boss._exposure_time_remaining_timer
    assert timer is None or timer.done()

    apo.set("boss", "exposureState", "INTEGRATING", 100.0, 50.0)
    assert boss.exposure_time_remaining == 0


@pytest.mark.parametrize("fails", [True, False])
async def test_async_readout_failure_is_reported(
    observatory: SimulatedObservatory, fails: bool
):
    boss = observatory.actor.helpers.boss
    is_apo = observatory.actor.observatory == "APO"
    readout = "boss exposure readout" if is_apo else "yao read"
    if fails:
        observatory.sent.fail(readout)

    await boss.expose(observatory.command, 10, read_async=True)
    for _ in range(20):
        await observatory.clock.settle()
    assert readout in observatory.sent
    assert not boss.readout_pending

    errors = observatory.messages("error")
    assert len(errors) == int(fails)
    if fails:
        assert "BOSS readout failed" in errors[0]


async def test_async_readout_cancelled(apo: SimulatedAPO):
    boss = apo.actor.helpers.boss
    apo.sent.block("boss exposure readout")
    await boss.expose(apo.command, 10, read_async=True)

    task = asyncio.create_task(boss.readout(apo.command))
    await apo.clock.settle()
    task.cancel()
    await apo.clock.settle()

    assert not boss.readout_pending
    assert apo.messages("error") == []


async def test_abort(observatory: SimulatedObservatory):
    boss = observatory.actor.helpers.boss

    assert await boss.abort(observatory.command) is True
    assert observatory.sent == []
    assert "No BOSS exposure to abort." in observatory.actor.mock_replies

    if observatory.actor.observatory == "APO":
        observatory.set("boss", "exposureState", "INTEGRATING", 100.0, 50.0)
        expected = ["boss exposure abort", "boss clearExposure"]
    else:
        observatory.set("yao", "sp2_status_names", "EXPOSING")
        expected = ["yao abort --reset", "yao mech close shutter"]

    assert await boss.abort(observatory.command) is True
    assert observatory.sent == expected


def set_exposing(observatory: SimulatedObservatory):
    """Sets the keywords to exposing."""

    if observatory.actor.observatory == "APO":
        observatory.set("boss", "exposureState", "INTEGRATING", 900.0, 450.0)
    else:
        observatory.set("yao", "sp2_status_names", "EXPOSING", "READOUT_PENDING")


def set_unread(observatory: SimulatedObservatory):
    """Sets the keywords to an exposure that has finished but has not been read."""

    if observatory.actor.observatory == "APO":
        observatory.set("boss", "exposureState", "LEGIBLE", 0.0, 0.0)
    else:
        observatory.set("yao", "sp2_status_names", "IDLE", "READOUT_PENDING")


def get_commands(observatory: SimulatedObservatory):
    """Returns the prefix of the exposure command and the readout command."""

    if observatory.actor.observatory == "APO":
        return "boss exposure science", "boss exposure readout"
    return "yao expose", "yao read"


async def cancel_exposure(observatory: SimulatedObservatory):
    """Starts an exposure and cancels it. Returns the event that finishes it."""

    boss = observatory.actor.helpers.boss
    finish = observatory.sent.block(get_commands(observatory)[0])

    task = asyncio.create_task(boss.expose(observatory.command, 900, read_async=True))
    await observatory.clock.settle()
    set_exposing(observatory)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    return finish


async def test_cancelled_exposure_is_read(observatory: SimulatedObservatory):
    boss = observatory.actor.helpers.boss
    readout = get_commands(observatory)[1]
    read = observatory.sent.block(readout)

    finish = await cancel_exposure(observatory)
    await observatory.clock.settle()

    assert boss.will_read_when_done
    assert not boss.readout_pending
    assert readout not in observatory.sent
    assert any("will be read" in text for text in observatory.messages("text"))

    with pytest.raises(HALError, match="The camera is exposing"):
        await boss.expose(observatory.command, 10)

    # The keyword can change before the command finishes. Do not suggest discarding an
    # exposure that is about to be read.
    set_unread(observatory)
    assert not boss.is_unread()

    finish.set()
    await observatory.clock.settle()

    assert not boss.will_read_when_done
    assert boss.readout_pending
    assert not boss.is_unread()
    assert observatory.sent.count(readout) == 1

    read.set()
    await boss.readout(observatory.command)
    assert not boss.readout_pending
    assert observatory.sent.count(readout) == 1


async def test_exposure_cancelled_when_starting(observatory: SimulatedObservatory):
    """The exposure is read even if it is cancelled as soon as it is commanded."""

    boss = observatory.actor.helpers.boss
    exposure, readout = get_commands(observatory)
    finish = observatory.sent.block(exposure)

    task = asyncio.create_task(boss.expose(observatory.command, 900, read_async=True))
    asyncio.get_running_loop().call_soon(task.cancel)
    with pytest.raises(asyncio.CancelledError):
        await task

    finish.set()
    await observatory.clock.settle()
    assert len(observatory.sent) == 2
    assert observatory.sent[0].startswith(exposure)
    assert observatory.sent[1] == readout


async def test_cancelled_exposure_fails(observatory: SimulatedObservatory):
    observatory.sent.fail(get_commands(observatory)[0])

    finish = await cancel_exposure(observatory)
    finish.set()
    await observatory.clock.settle()

    assert get_commands(observatory)[1] not in observatory.sent
    assert not observatory.actor.helpers.boss.will_read_when_done
    texts = observatory.messages("text")
    assert any("Not reading the BOSS exposure" in text for text in texts)


async def test_cancelled_exposure_readout_fails(observatory: SimulatedObservatory):
    observatory.sent.fail(get_commands(observatory)[1])

    finish = await cancel_exposure(observatory)
    finish.set()
    for _ in range(20):
        await observatory.clock.settle()

    assert "BOSS readout failed" in observatory.messages("error")[0]
    assert not observatory.actor.helpers.boss.readout_pending


@pytest.mark.parametrize("exposure_fails", [True, False])
async def test_cancelled_exposure_aborted(
    observatory: SimulatedObservatory, exposure_fails: bool
):
    """An aborted exposure is not read, whatever the status of its command is."""

    boss = observatory.actor.helpers.boss
    exposure, readout = get_commands(observatory)
    if exposure_fails:
        observatory.sent.fail(exposure)

    finish = await cancel_exposure(observatory)
    assert await boss.abort(observatory.command) is True
    finish.set()
    await observatory.clock.settle()

    assert readout not in observatory.sent
    assert not boss.will_read_when_done
    texts = observatory.messages("text")
    assert not any("Not reading" in text for text in texts)


async def test_cancelled_exposure_abort_fails(observatory: SimulatedObservatory):
    """The exposure continues if the abort fails, so it has to be read."""

    is_apo = observatory.actor.observatory == "APO"
    observatory.sent.fail("boss exposure abort" if is_apo else "yao abort")

    finish = await cancel_exposure(observatory)
    with pytest.raises(HALError):
        await observatory.actor.helpers.boss.abort(observatory.command)
    finish.set()
    await observatory.clock.settle()

    assert get_commands(observatory)[1] in observatory.sent


async def test_expose_unread(observatory: SimulatedObservatory):
    boss = observatory.actor.helpers.boss
    assert not boss.is_unread()

    set_unread(observatory)
    assert boss.is_unread()

    is_apo = observatory.actor.observatory == "APO"
    discard = "boss clearExposure" if is_apo else "yao reset"
    with pytest.raises(HALError, match=f"has not been read.*{discard}"):
        await boss.expose(observatory.command, 10)
    assert observatory.sent == []


async def test_is_unread_while_exposing(observatory: SimulatedObservatory):
    """The keywords change before the exposure command finishes."""

    boss = observatory.actor.helpers.boss
    finish = observatory.sent.block(get_commands(observatory)[0])

    task = asyncio.create_task(boss.expose(observatory.command, 900, read_async=True))
    await observatory.clock.settle()

    set_unread(observatory)
    assert not boss.is_unread()

    finish.set()
    await task
