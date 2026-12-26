#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_lamps_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING

import pytest

from hal import config
from hal.exceptions import HALError


if TYPE_CHECKING:
    from hal.helpers.lamps import LampsHelperAPO, LampsHelperLCO

    from ..simulation import SimulatedAPO, SimulatedLCO, SimulatedObservatory


@pytest.fixture
def lamps(apo: SimulatedAPO):
    yield apo.actor.helpers.lamps


async def test_list_status(apo: SimulatedAPO, lamps: LampsHelperAPO):
    apo.set_lamp("ff", True, elapsed=5)
    apo.set_lamp("HgCd", True, elapsed=5)
    apo.set("mcp", "NeLampCommandedOn", True)
    apo.set("mcp", "NeLamp", True, False, False, True)

    status = lamps.list_status()

    assert status["ff"][:2] == (True, True)
    assert status["ff"][2] == pytest.approx(5)
    assert status["ff"][3] is True

    assert status["HgCd"][:2] == (True, True)
    assert status["HgCd"][3] is False  # Not warmed up yet

    assert status["Ne"][:2] == (True, False)


async def test_list_status_not_on_yet(apo: SimulatedAPO, lamps: LampsHelperAPO):
    """A lamp that is not on is not warmed up, even if it changed a long time ago."""

    apo.set_lamp("HgCd", True, on=False, elapsed=1000)

    status = lamps.list_status()
    assert status["HgCd"][:2] == (True, False)
    assert status["HgCd"][3] is False


async def test_list_status_unknown(apo: SimulatedAPO, lamps: LampsHelperAPO):
    apo.set("mcp", "NeLamp", None, None, None, None)
    with pytest.raises(HALError, match="Failed getting NeLamp"):
        lamps.list_status()

    apo.set("mcp", "NeLampCommandedOn", None)
    with pytest.raises(HALError, match="Failed getting NeLampCommandedOn"):
        lamps.list_status()


async def test_turn_lamp_on_waits_for_warm_up(apo: SimulatedAPO, lamps: LampsHelperAPO):
    start = apo.clock.now
    await lamps.turn_lamp(apo.command, ["HgCd", "Ne"], True)

    assert apo.sent == ["mcp hgcd_on", "mcp ne_on"]
    assert apo.clock.now - start >= lamps.WARMUP["HgCd"]
    assert "Lamps HgCd,Ne are on and warmed up." in apo.actor.mock_replies


async def test_turn_one_lamp_on(apo: SimulatedAPO, lamps: LampsHelperAPO):
    await lamps.turn_lamp(apo.command, "Ne", True)
    assert "Lamp Ne is on and warmed up." in apo.actor.mock_replies


async def test_turn_two_lamps_off(apo: SimulatedAPO, lamps: LampsHelperAPO):
    for lamp in ["HgCd", "Ne"]:
        apo.set_lamp(lamp, True, elapsed=100)

    await lamps.turn_lamp(apo.command, ["HgCd", "Ne"], False)
    assert "Lamps HgCd,Ne are off." in apo.actor.mock_replies


async def test_turn_lamp_already_on(apo: SimulatedAPO, lamps: LampsHelperAPO):
    apo.set_lamp("Ne", True, elapsed=100)

    await lamps.turn_lamp(apo.command, "Ne", True)
    assert apo.sent == []

    await lamps.turn_lamp(apo.command, "Ne", True, force=True)
    assert apo.sent == ["mcp ne_on"]


async def test_turn_lamp_turn_off_others(apo: SimulatedAPO, lamps: LampsHelperAPO):
    apo.set_lamp("Ne", True, elapsed=100)

    await lamps.turn_lamp(apo.command, "ff", True, turn_off_others=True, delay=10)

    assert apo.sent == ["mcp ne_off", "mcp ff_on"]
    assert apo.clock.sleeps[0] == 10


async def test_turn_lamp_off(apo: SimulatedAPO, lamps: LampsHelperAPO):
    apo.set_lamp("Ne", True, elapsed=100)

    await lamps.turn_lamp(apo.command, "Ne", False)

    assert apo.sent == ["mcp ne_off"]
    assert "Lamp Ne is off." in apo.actor.mock_replies


async def test_turn_lamp_invalid(observatory: SimulatedObservatory):
    with pytest.raises(HALError, match="Invalid lamp bad"):
        await observatory.actor.helpers.lamps.turn_lamp(
            observatory.command,
            "bad",
            True,
        )


async def test_all_off(apo: SimulatedAPO, lamps: LampsHelperAPO):
    apo.set_lamp("Ne", True, elapsed=100)
    apo.set_lamp("HgCd", True, elapsed=100)

    await lamps.all_off(apo.command)

    assert {"mcp ne_off", "mcp hgcd_off"} <= set(apo.sent)
    assert not any(lamp[0] for lamp in lamps.list_status().values())


async def test_all_off_already_off(apo: SimulatedAPO, lamps: LampsHelperAPO):
    await lamps.all_off(apo.command)
    assert apo.sent == []

    await lamps.turn_lamp(apo.command, "Ne", False)
    assert apo.sent == []

    await lamps.all_off(apo.command, force=True)
    assert set(apo.sent) == {"mcp ff_off", "mcp hgcd_off", "mcp ne_off"}


@pytest.mark.parametrize("commanded,on", [(True, False), (False, True)])
async def test_all_off_changing_state(
    apo: SimulatedAPO, lamps: LampsHelperAPO, commanded: bool, on: bool
):
    """Lamps that are turning on or off are commanded off."""

    apo.set_lamp("Ne", commanded, on=on)

    await lamps.all_off(apo.command)
    assert apo.sent == ["mcp ne_off"]


async def test_turn_lamp_on_delayed_status(apo: SimulatedAPO, lamps: LampsHelperAPO):
    # The lamp has been off for a long time. The status is updated after 3 seconds.
    apo.sent.on("mcp hgcd_on", lambda: None)

    start = apo.clock.now
    task = asyncio.create_task(lamps.turn_lamp(apo.command, "HgCd", True))
    while apo.clock.now - start < 3:
        await apo.clock.settle()
    apo.set_lamp("HgCd", True)
    on_time = apo.clock.now

    await task
    assert apo.clock.now - on_time >= lamps.WARMUP["HgCd"]


@pytest.mark.parametrize("state", [True, False])
async def test_turn_lamp_does_not_change_state(
    apo: SimulatedAPO, lamps: LampsHelperAPO, state: bool
):
    """Fails if one of the lamps does not turn on or off."""

    state_str = "on" if state else "off"

    for lamp in ["HgCd", "Ne"]:
        apo.set_lamp(lamp, not state, elapsed=200)
    apo.sent.on(f"mcp ne_{state_str}", lambda: None)

    start = apo.clock.now
    task = asyncio.create_task(lamps.turn_lamp(apo.command, ["HgCd", "Ne"], state))
    for _ in range(100):
        await apo.clock.settle()

    done = task.done()
    if not done:
        task.cancel()
    assert done

    with pytest.raises(HALError, match=f"Lamps Ne did not turn {state_str}"):
        await task
    assert 60 <= apo.clock.now - start <= 65
    assert f"Lamps Ne did not turn {state_str} after 60 seconds." in (
        apo.actor.mock_replies
    )


async def test_turn_lamp_warm_up_longer_than_timeout(
    apo: SimulatedAPO, lamps: LampsHelperAPO
):
    """The time limit does not include the warm-up."""

    assert lamps.WARMUP["HgCd"] > config["timeouts"]["lamps_state"]

    start = apo.clock.now
    await lamps.turn_lamp(apo.command, "HgCd", True)
    assert apo.clock.now - start >= lamps.WARMUP["HgCd"]


@pytest.fixture
def lco_lamps(lco: SimulatedLCO):
    yield lco.actor.helpers.lamps


async def test_lco_list_status(lco: SimulatedLCO, lco_lamps: LampsHelperLCO):
    lco.set_lamp("HeAr", "ON")
    lco.set_lamp("Ne", "WARMING")

    assert lco_lamps.list_status() == {
        "TCS_FF": (False, False),
        "HeAr": (True, True),
        "Ne": (True, False),
    }

    lco.set_lamp("Ne", "?")
    with pytest.raises(HALError, match="Failed getting status for lamp Ne"):
        lco_lamps.list_status()


async def test_lco_turn_lamp(lco: SimulatedLCO, lco_lamps: LampsHelperLCO):
    lco.set_lamp("TCS_FF", "ON")
    lco.set_lamp("Ne", "ON")

    await lco_lamps.turn_lamp(
        lco.command,
        ["HeAr", "Ne"],
        True,
        turn_off_others=True,
        delay=5,
    )

    assert lco.sent == ["lcolamps off TCS_FF", "lcolamps on HeAr"]
    assert lco.clock.sleeps == [5]


async def test_lco_turn_lamp_retries(lco: SimulatedLCO, lco_lamps: LampsHelperLCO):
    lco.sent.fail("lcolamps on Ne")

    with pytest.raises(HALError):
        await lco_lamps.turn_lamp(lco.command, "Ne", True)

    assert lco.sent == ["lcolamps on Ne"] * 2
    assert "Retrying lamps." in lco.actor.mock_replies


async def test_lco_all_off(lco: SimulatedLCO, lco_lamps: LampsHelperLCO):
    await lco_lamps.all_off(lco.command)
    assert lco.sent == ["lcolamps off"]
