#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_apogee_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING

import pytest

from hal.exceptions import HALError
from hal.helpers.apogee import APOGEEGang


if TYPE_CHECKING:
    from hal.helpers.apogee import APOGEEHelper

    from ..simulation import SimulatedAPO, SimulatedLCO, SimulatedObservatory


@pytest.fixture
def apogee(apo: SimulatedAPO):
    yield apo.actor.helpers.apogee


@pytest.mark.parametrize(
    "shutter,is_open,expected",
    [
        ("apogee", True, "apogee shutter open"),
        ("apogee", False, "apogee shutter close"),
        ("fpi", True, "apogeefpi open"),
        ("fpi", False, "apogeefpi close"),
        ("calbox", True, "apogeecal shutterOpen"),
        ("calbox", False, "apogeecal shutterClose"),
    ],
)
async def test_shutter(
    apo: SimulatedAPO, apogee: APOGEEHelper, shutter: str, is_open: bool, expected: str
):
    await apogee.shutter(apo.command, open=is_open, shutter=shutter)

    assert apo.sent == [expected]
    assert apo.sent.kwargs[0]["time_limit"] == 20


async def test_shutter_invalid(apo: SimulatedAPO, apogee: APOGEEHelper):
    with pytest.raises(ValueError, match="Invalid shutter"):
        await apogee.shutter(apo.command, shutter="bad", force=True)

    with pytest.raises(ValueError, match="Invalid shutter"):
        apogee.get_shutter_position("bad")


async def test_shutter_lco_does_not_command_cold_shutter(lco: SimulatedLCO):
    """The APOGEE cold shutter must never be commanded at LCO."""

    apogee = lco.actor.helpers.apogee

    assert await apogee.shutter(lco.command, open=True) is True
    assert await apogee.shutter(lco.command, open=False, force=True) is True
    assert lco.sent == []

    await apogee.shutter(lco.command, open=True, shutter="fpi")
    assert lco.sent == ["apogeefpi open"]


@pytest.mark.parametrize("is_open", [True, False])
async def test_shutter_already_in_position(
    apo: SimulatedAPO, apogee: APOGEEHelper, is_open: bool
):
    apo.set("apogee", "shutterLimitSwitch", is_open, not is_open)
    assert apogee.get_shutter_position() is is_open

    assert await apogee.shutter(apo.command, open=is_open) is None
    assert apo.sent == []

    # The shutter is commanded with force=True or if it is in the other position.
    await apogee.shutter(apo.command, open=is_open, force=True)
    await apogee.shutter(apo.command, open=not is_open)
    commands = ["apogee shutter open", "apogee shutter close"]
    assert apo.sent == (commands if is_open else commands[::-1])


def _set_exposing(simulation: SimulatedObservatory, exposing: bool):
    state = "Exposing" if exposing else "Done"
    simulation.set("apogee", "exposureState", state, "science", 1, "file")


@pytest.mark.parametrize("known", [True, False])
async def test_close_shutter_when_done_not_exposing(
    apo: SimulatedAPO, apogee: APOGEEHelper, known: bool
):
    """The shutter is closed now, also if the exposure state is unknown."""

    apo.set("apogee", "shutterLimitSwitch", False, True)
    if not known:
        apo.set("apogee", "exposureState", None, None, None, None)

    await apogee.close_shutter_when_done(apo.command)
    assert apo.sent == ["apogee shutter close"]
    assert apogee._close_shutter_task is None


async def test_close_shutter_when_done_lco(lco: SimulatedLCO):
    """The cold shutter is not commanded at LCO."""

    apogee = lco.actor.helpers.apogee
    _set_exposing(lco, True)

    await apogee.close_shutter_when_done(lco.command)
    assert lco.sent == []
    assert apogee._close_shutter_task is None


async def test_close_shutter_when_done_fails(apo: SimulatedAPO, apogee: APOGEEHelper):
    _set_exposing(apo, True)
    apo.sent.fail("apogee shutter close")

    await apogee.close_shutter_when_done(apo.command)
    _set_exposing(apo, False)
    await apo.clock.settle()

    assert "Failed closing APOGEE shutter" in apo.messages("error")[-1]


@pytest.mark.parametrize("closing", [True, False])
async def test_open_shutter_cancels_scheduled_close(
    apo: SimulatedAPO, apogee: APOGEEHelper, closing: bool
):
    """A new exposure cannot be spoiled by a close scheduled before."""

    apo.set("apogee", "shutterLimitSwitch", True, False)
    _set_exposing(apo, True)
    apo.sent.block("apogee shutter close")

    # Scheduling it twice replaces the first one.
    await apogee.close_shutter_when_done(apo.command)
    await apogee.close_shutter_when_done(apo.command)

    if closing:
        _set_exposing(apo, False)
        await apo.clock.settle()
        assert apo.sent == ["apogee shutter close"]

    # The shutter is still reported as open, but the command is sent anyway.
    apo.sent.clear()
    await apogee.shutter(apo.command, open=True)

    _set_exposing(apo, False)
    await apo.clock.settle()
    assert apo.sent == ["apogee shutter open"]


@pytest.mark.parametrize(
    "shutter,model,key,value,expected",
    [
        ("apogee", "apogee", "shutterLimitSwitch", [False, True], False),
        ("apogee", "apogee", "shutterLimitSwitch", [True, False], True),
        ("apogee", "apogee", "shutterLimitSwitch", [True, True], None),
        ("apogee", "apogee", "shutterLimitSwitch", [None, True], None),
        ("fpi", "apogeefpi", "shutter_position", ["Closed"], False),
        ("fpi", "apogeefpi", "shutter_position", ["Open"], True),
        ("fpi", "apogeefpi", "shutter_position", ["Moving"], None),
        ("fpi", "apogeefpi", "shutter_position", ["?"], None),
        ("calbox", "apogeecal", "calShutter", [True], True),
        ("calbox", "apogeecal", "calShutter", [False], False),
        ("calbox", "apogeecal", "calShutter", [None], None),
    ],
)
async def test_get_shutter_position(
    apo: SimulatedAPO,
    apogee: APOGEEHelper,
    shutter: str,
    model: str,
    key: str,
    value: list[bool | str | None],
    expected: bool | None,
):
    apo.set(model, key, *value)
    assert apogee.get_shutter_position(shutter) is expected


async def test_set_dither_position(apo: SimulatedAPO, apogee: APOGEEHelper):
    assert apogee.get_dither_position() == "A"

    assert await apogee.set_dither_position(apo.command, "a") is None
    assert apo.sent == []

    await apogee.set_dither_position(apo.command, "A", force=True)
    await apogee.set_dither_position(apo.command, "b")
    assert apo.sent == ["apogee dither namedpos=A", "apogee dither namedpos=B"]


@pytest.mark.parametrize("position", [(None, None), (15.2, "?")])
async def test_set_dither_position_unknown(
    apo: SimulatedAPO, apogee: APOGEEHelper, position: tuple[float | None, str | None]
):
    apo.set("apogee", "ditherPosition", *position)
    assert apogee.get_dither_position() is None

    await apogee.set_dither_position(apo.command, "A")

    assert apo.sent == ["apogee dither namedpos=A"]
    assert "Current dither position is unknown." in apo.actor.mock_replies


async def test_set_dither_position_invalid(apo: SimulatedAPO, apogee: APOGEEHelper):
    with pytest.raises(HALError, match="Invalid dither position C"):
        await apogee.set_dither_position(apo.command, "C")


@pytest.mark.parametrize(
    "state,expected",
    [("Exposing", True), ("Stopping", True), ("Done", False), ("Stopped", False)],
)
async def test_is_exposing(
    apo: SimulatedAPO, apogee: APOGEEHelper, state: str, expected: bool
):
    apo.set("apogee", "exposureState", state, "science", 1, "file")
    assert apogee.is_exposing() is expected


async def test_get_exposure_state_unknown(apo: SimulatedAPO, apogee: APOGEEHelper):
    apo.set("apogee", "exposureState", None, None, None, None)
    with pytest.raises(ValueError, match="Unknown APOGEE exposure state"):
        apogee.is_exposing()


async def test_expose(apo: SimulatedAPO, apogee: APOGEEHelper):
    await apogee.expose(apo.command, 100, exp_type="DomeFlat", dither_position="B")

    assert apo.sent == [
        "apogee dither namedpos=B",
        "apogee expose time=100.0 object=domeflat",
    ]
    assert apo.sent.kwargs[-1]["time_limit"] == 125


async def test_expose_invalid_type(apo: SimulatedAPO, apogee: APOGEEHelper):
    with pytest.raises(HALError, match="Invalid exposure type"):
        await apogee.expose(apo.command, 100, exp_type="bad")


@pytest.mark.parametrize(
    "current,sequence,expected",
    [("A", None, "AB"), ("B", None, "BA"), ("A", "bb", "BB")],
)
async def test_expose_dither_pair(
    apo: SimulatedAPO,
    apogee: APOGEEHelper,
    current: str,
    sequence: str | None,
    expected: str,
):
    apo.set("apogee", "ditherPosition", 13.0, current)

    await apogee.expose_dither_pair(apo.command, 10, dither_sequence=sequence)

    exposures = [cmd for cmd in apo.sent if "expose" in cmd]
    assert exposures == ["apogee expose time=10.0 object=object"] * 2

    # The dither position in the model does not change.
    dithers = [f"apogee dither namedpos={pos}" for pos in expected if pos != current]
    assert [cmd for cmd in apo.sent if "dither" in cmd] == dithers

    assert apogee.exposure_time_remaining == 0


async def test_expose_dither_pair_fails(apo: SimulatedAPO, apogee: APOGEEHelper):
    with pytest.raises(HALError, match="Invalid dither sequence"):
        await apogee.expose_dither_pair(apo.command, 10, dither_sequence="AC")

    apo.set("apogee", "ditherPosition", None, None)
    with pytest.raises(HALError, match="Cannot determine current APOGEE dither"):
        await apogee.expose_dither_pair(apo.command, 10)


async def test_expose_dither_pair_fails_stops_timer(
    apo: SimulatedAPO, apogee: APOGEEHelper
):
    apo.sent.fail("apogee expose")
    with pytest.raises(HALError):
        await apogee.expose_dither_pair(apo.command, 1000)

    timer = apogee._exposure_time_remaining_timer
    assert timer is None or timer.done()

    apo.set("apogee", "exposureState", "Exposing", "science", 1, "file")
    assert apogee.exposure_time_remaining == 0


async def test_abort_shutter_closed(apo: SimulatedAPO, apogee: APOGEEHelper):
    """Aborting commands the shutter even if it is reported as closed."""

    apo.set("apogee", "shutterLimitSwitch", False, True)
    apo.set("apogee", "exposureState", "Exposing", "science", 1, "file")

    assert await apogee.abort(apo.command) is True
    assert apo.sent[-1] == "apogee shutter close"


async def test_abort(apo: SimulatedAPO, apogee: APOGEEHelper):
    assert await apogee.abort(apo.command) is True
    assert apo.sent == []

    apo.set("apogee", "exposureState", "Exposing", "science", 1, "file")
    assert await apogee.abort(apo.command) is True
    assert apo.sent == ["apogee expose stop", "apogee shutter close"]


@pytest.mark.parametrize(
    "value,position,at_podium,at_cartridge",
    [
        ("0", APOGEEGang.UNKNWON, False, False),
        ("1", APOGEEGang.DISCONNECTED, False, False),
        ("4", APOGEEGang.AT_PODIUM, True, False),
        ("17", APOGEEGang.DISCONNECTED_FPI, False, False),
        ("18", APOGEEGang.AT_FPS_FPI, False, True),
        ("20", APOGEEGang.AT_PODIUM_SPARSE, True, False),
        ("36", APOGEEGang.AT_PODIUM_ONEM, True, False),
    ],
)
async def test_gang_helper(
    apo: SimulatedAPO,
    apogee: APOGEEHelper,
    value: str,
    position: APOGEEGang,
    at_podium: bool,
    at_cartridge: bool,
):
    apo.set("mcp", "apogeeGang", value)
    await apo.clock.settle()

    assert apogee.gang_helper.get_position() == position
    assert apogee.gang_helper.at_podium() is at_podium
    assert apogee.gang_helper.at_cartridge() is at_cartridge


async def test_open_shutter_early(apo: SimulatedAPO):
    apogee = apo.actor.helpers.apogee
    apo.set("apogee", "shutterLimitSwitch", False, True)

    apogee.open_shutter_early(apo.command)
    apogee.open_shutter_early(apo.command)  # Does nothing
    await apo.clock.settle()
    assert apo.sent == ["jaeger ieb status", "apogee shutter open"]

    # Already open
    apo.set("apogee", "shutterLimitSwitch", True, False)
    apogee.open_shutter_early(apo.command)
    await apo.clock.settle()
    assert len(apo.sent) == 2


async def test_open_shutter_early_lco(lco: SimulatedLCO):
    lco.actor.helpers.apogee.open_shutter_early(lco.command)
    await lco.clock.settle()
    assert lco.sent == []


@pytest.mark.parametrize(
    "reason,message",
    [
        ("commanded", "some lamps are on"),
        ("on", "some lamps are on"),
        ("partial", "some lamps are on"),
        ("unknown", "Failed getting"),
        ("led", "FBI LEDs are not off"),
        ("led_unknown", "FBI LEDs is unknown"),
        ("led_fails", "failed"),
        ("gang", "gang connector is not at the cart"),
        ("exposing", "APOGEE is exposing"),
        ("exposing_unknown", "Unknown APOGEE exposure state"),
    ],
)
async def test_open_shutter_early_not_safe(
    apo: SimulatedAPO, reason: str, message: str
):
    apogee = apo.actor.helpers.apogee

    if reason == "commanded":
        apo.set_lamp("ff", True, on=False)
    elif reason == "on":
        apo.set_lamp("ff", False, on=True)
    elif reason == "partial":
        apo.set("mcp", "NeLamp", 0, 0, 1, 0)
    elif reason == "unknown":
        apo.set("mcp", "HgCdLamp", None, None, None, None)
    elif reason == "led":
        apo.sent.reply("jaeger ieb status", fbi_led=[0.0, 5.0])
    elif reason == "led_unknown":
        apo.sent.reply("jaeger ieb status", other=[1])
    elif reason == "led_fails":
        apo.sent.fail("jaeger ieb status")
    elif reason == "gang":
        apogee.gang_helper.flag = APOGEEGang.AT_PODIUM
    elif reason == "exposing":
        apo.set("apogee", "exposureState", "Exposing", "science", 1, "file")
    elif reason == "exposing_unknown":
        apo.set("apogee", "exposureState", None, None, None, None)

    apogee.open_shutter_early(apo.command)
    assert apogee._open_shutter_task
    await apogee._open_shutter_task

    assert apo.sent.to("apogee") == []
    assert message in apo.messages("text")[-1]


async def test_open_shutter_early_waits_for_lamps(apo: SimulatedAPO):
    apogee = apo.actor.helpers.apogee

    apo.set_lamp("Ne", False, on=True)
    apogee.open_shutter_early(apo.command)
    for _ in range(10):
        await asyncio.sleep(0)
    assert apo.sent.to("apogee") == []

    apo.set_lamp("Ne", False)
    await apo.clock.settle()
    assert apo.sent.to("apogee") == ["shutter open"]


@pytest.mark.parametrize("sent", [True, False])
async def test_close_cancels_early_open(apo: SimulatedAPO, sent: bool):
    """The shutter does not open after it has been closed."""

    apogee = apo.actor.helpers.apogee
    apo.set("apogee", "shutterLimitSwitch", False, True)

    event = apo.sent.block("apogee shutter open" if sent else "jaeger ieb status")
    apogee.open_shutter_early(apo.command)
    await apo.clock.settle()

    await apogee.shutter(apo.command, open=False)
    event.set()
    await apo.clock.settle()

    # Always sent because the shutter may be opening.
    assert apo.sent.to("apogee")[-1] == "shutter close"
    assert ("shutter open" in apo.sent.to("apogee")) is sent


async def test_shutter_waits_for_early_open(apo: SimulatedAPO):
    """The shutter is not commanded again while it is opening."""

    apogee = apo.actor.helpers.apogee
    apo.set("apogee", "shutterLimitSwitch", False, True)
    apo.sent.on(
        "apogee shutter open",
        lambda: apo.set("apogee", "shutterLimitSwitch", True, False),
    )

    event = apo.sent.block("apogee shutter open")
    apogee.open_shutter_early(apo.command)
    await apo.clock.settle()

    task = asyncio.create_task(apogee.shutter(apo.command, open=True))
    await apo.clock.settle()
    assert not task.done()

    event.set()
    await task
    assert apo.sent.to("apogee") == ["shutter open"]
