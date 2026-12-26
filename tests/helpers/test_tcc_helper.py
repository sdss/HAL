#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_tcc_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from hal.exceptions import HALError


if TYPE_CHECKING:
    from typing import Any

    from pytest_mock import MockerFixture

    from hal.helpers.tcc import TCCHelper

    from ..simulation import SimulatedAPO


@pytest.fixture
def tcc(apo: SimulatedAPO):
    yield apo.actor.helpers.tcc


async def test_goto_position(apo: SimulatedAPO, tcc: TCCHelper):
    await tcc.goto_position(apo.command, "stow")

    assert len(apo.sent) == 1
    assert apo.sent[0].startswith(
        "tcc track 121.000000, 30.000000 mount /rottype=mount /rotangle=0.000000"
    )
    assert apo.sent[0].endswith("/keep=(arc,gcorr,calib,bore)")
    assert apo.sent.kwargs[0]["time_limit"] == 300
    assert not tcc.is_slewing


async def test_goto_position_fails(
    apo: SimulatedAPO, tcc: TCCHelper, mocker: MockerFixture
):
    with pytest.raises(HALError, match="Cannot find goto position 'bad'"):
        await tcc.goto_position(apo.command, "bad")

    tcc.is_slewing = True
    with pytest.raises(HALError, match="already slewing"):
        await tcc.goto_position(apo.command, "stow")
    tcc.is_slewing = False

    mocker.patch.object(tcc, "do_slew", return_value=False)
    with pytest.raises(HALError, match="Failed going to position"):
        await tcc.goto_position(apo.command, "stow")

    apo.set("tcc", "azStat", 0.0, 0.0, 0.0, 0x2000)
    with pytest.raises(HALError, match="Some axes are not clear"):
        await tcc.goto_position(apo.command, "stow")

    assert apo.sent == []


async def test_do_slew_radec(apo: SimulatedAPO, tcc: TCCHelper):
    coords = {"ra": 10.0, "dec": 20.0, "rot": 5.0}

    await tcc.do_slew(apo.command, coords, rotwrap="nearest", keep_offsets=False)

    assert apo.sent[0].split() == [
        "tcc",
        "track",
        "10.0,",
        "20.0",
        "icrs",
        "/rottype=object/rotang=5",
        "/rotwrap=nearest",
    ]


async def test_do_slew_track_command(apo: SimulatedAPO, tcc: TCCHelper):
    assert await tcc.do_slew(apo.command, track_command="track 1, 2 mount") is True
    assert apo.sent == ["tcc track 1, 2 mount"]


async def test_do_slew_offset(apo: SimulatedAPO, tcc: TCCHelper):
    coords = {"alt": 3600.0, "az": 1800.0, "rot": 0.0}
    await tcc.do_slew(apo.command, coords, offset=True)

    assert apo.sent == ["tcc offset guide 0.5,1,0 /computed"]


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({}, "coords needed"),
        ({"coords": {"ra": 1, "dec": 2}}, "Not enough coordinates"),
        ({"coords": {"alt": 1}, "offset": True}, "No alt/az offsets"),
    ],
)
async def test_do_slew_bad_coordinates(
    apo: SimulatedAPO, tcc: TCCHelper, kwargs: dict[str, Any], message: str
):
    with pytest.raises(HALError, match=message):
        await tcc.do_slew(apo.command, **kwargs)
    assert apo.sent == []


async def test_do_slew_offset_without_rot(apo: SimulatedAPO, tcc: TCCHelper):
    await tcc.do_slew(apo.command, {"alt": 3600, "az": 1800}, offset=True)
    assert apo.sent == ["tcc offset guide 0.5,1,0 /computed"]


async def test_do_slew_axes_not_clear(apo: SimulatedAPO, tcc: TCCHelper):
    apo.set("tcc", "rotStat", 0.0, 0.0, 0.0, 1)

    with pytest.raises(HALError, match="Some axes are not clear"):
        await tcc.do_slew(apo.command, track_command="track")


async def test_do_slew_command_fails(apo: SimulatedAPO, tcc: TCCHelper):
    apo.sent.fail("tcc track")
    apo.set("tcc", "axisCmdState", "Tracking", "Halted", "Tracking")
    apo.set("tcc", "axisErrCode", "OK", "MinPos", "OK")

    with pytest.raises(HALError, match="Failed to complete slew"):
        await tcc.do_slew(apo.command, track_command="track")

    assert (
        "Tracking,Halted,Tracking and error codes: OK,MinPos,OK"
        in (apo.messages("error")[-1])
    )
    assert not tcc.is_slewing


async def test_do_slew_ends_with_bad_bits(apo: SimulatedAPO, tcc: TCCHelper):
    apo.sent.on("tcc track", lambda: apo.set("tcc", "azStat", 0.0, 0.0, 0.0, 0x2))

    with pytest.raises(HALError, match="Failed to complete slew"):
        await tcc.do_slew(apo.command, track_command="track")

    assert "0x2,0x0,0x0" in apo.messages("error")[-1]


async def test_axis_stop(apo: SimulatedAPO, tcc: TCCHelper):
    tcc.is_slewing = True
    assert await tcc.axis_stop(apo.command) is True
    assert not tcc.is_slewing

    await tcc.axis_stop(apo.command, axis="rot")
    assert apo.sent == ["tcc axis stop", "tcc axis stop rot"]

    apo.sent.fail("tcc axis stop")
    with pytest.raises(HALError, match="failed to cleanly stop"):
        await tcc.axis_stop(apo.command)


async def test_axes_are_clear(apo: SimulatedAPO, tcc: TCCHelper):
    assert tcc.axes_are_clear()

    apo.set("tcc", "altStat", 0.0, 0.0, 0.0, 1)
    assert not tcc.axes_are_clear()

    # Below the limit altitude is ignored.
    apo.set("tcc", "axePos", 121.0, 15.0, 0.0)
    assert tcc.axes_are_clear()

    apo.set("tcc", "azStat", None, None, None, None)
    assert tcc.axes_are_clear() is False

    apo.set("tcc", "azStat", 0.0, 0.0, 0.0, 1)
    assert not tcc.axes_are_clear()

    apo.actor.helpers.bypasses.add("tcc")
    assert tcc.axes_are_clear()


async def test_axes_are_clear_unknown_altitude(apo: SimulatedAPO, tcc: TCCHelper):
    apo.set("tcc", "axePos", None, None, None)
    assert tcc.axes_are_clear() is False

    with pytest.raises(HALError, match="Some axes are not clear"):
        await tcc.goto_position(apo.command, "stow")
    assert apo.sent == []


async def test_check_axes_status(apo: SimulatedAPO, tcc: TCCHelper):
    assert tcc.check_axes_status("Tracking")

    apo.set("tcc", "axisCmdState", "Tracking", "Slewing", "Tracking")
    assert not tcc.check_axes_status("Tracking")


async def test_bad_axis_bits(apo: SimulatedAPO, tcc: TCCHelper):
    apo.set("tcc", "altStat", 0.0, 0.0, 0.0, 0x2001)

    assert tcc.get_bad_axis_bits() == [0, 1, 0]
    assert tcc.check_stop_in()

    apo.set("tcc", "altStat", None, None, None, None)
    assert not tcc.check_stop_in()

    apo.set("tcc", "axisBadStatusMask", None)
    assert tcc.get_bad_axis_bits() == [1, 1, 1]


@pytest.mark.parametrize(
    "altitude,expected", [(60, "axis init"), (10, "axis init rot,alt")]
)
async def test_axis_init(
    apo: SimulatedAPO, tcc: TCCHelper, altitude: int, expected: str
):
    apo.set("tcc", "axePos", 121.0, altitude, 0.0)
    apo.set("tcc", "azStat", 0.0, 0.0, 0.0, 1)

    assert await tcc.axis_init(apo.command) is True
    assert apo.sent == ["tcc axis status", f"tcc {expected}"]


async def test_axis_init_not_needed(apo: SimulatedAPO, tcc: TCCHelper):
    assert await tcc.axis_init(apo.command) is True
    assert apo.sent == ["tcc axis status"]


async def test_axis_init_fails(apo: SimulatedAPO, tcc: TCCHelper):
    # The axis init is only sent if the axes are not clear.
    apo.set("tcc", "azStat", 0.0, 0.0, 0.0, 1)

    apo.sent.fail("tcc axis init")
    with pytest.raises(HALError, match="check and clear interlocks"):
        await tcc.axis_init(apo.command)

    apo.set("mcp", "semaphoreOwner", "someone")
    with pytest.raises(HALError, match="Semaphore is owned by  someone"):
        await tcc.axis_init(apo.command)

    apo.set("tcc", "azStat", 0.0, 0.0, 0.0, 0x2000)
    with pytest.raises(HALError, match="Check stop buttons"):
        await tcc.axis_init(apo.command)

    apo.sent.fail("tcc axis status")
    with pytest.raises(HALError, match="Is the TCC connected"):
        await tcc.axis_init(apo.command)


HALTED = ("Halted", "Halted", "Halted")


async def test_wait_until_halted(apo: SimulatedAPO, tcc: TCCHelper):
    apo.set("tcc", "axisCmdState", *HALTED)

    assert await tcc.wait_until_halted(5) is True
    assert apo.clock.sleeps == [0.5, 0.5]
    assert apo.sent == []


@pytest.mark.parametrize(
    "state",
    [("Halted", "Halting", "Halted"), ("Tracking",) * 3, (None, None, None)],
)
async def test_wait_until_halted_times_out(
    apo: SimulatedAPO, tcc: TCCHelper, state: tuple[str | None, ...]
):
    apo.set("tcc", "axisCmdState", *state)

    assert await tcc.wait_until_halted(5) is False
    assert sum(apo.clock.sleeps) == 5


async def test_wait_until_halted_bad_bits(
    apo: SimulatedAPO, tcc: TCCHelper, mocker: MockerFixture
):
    """A bad bit that shows after the axes are halted restarts the count."""

    apo.set("tcc", "axisCmdState", *HALTED)
    mocker.patch.object(tcc, "axes_are_clear", side_effect=[True, False, True, True])

    assert await tcc.wait_until_halted(5) is True
    assert len(apo.clock.sleeps) == 4
