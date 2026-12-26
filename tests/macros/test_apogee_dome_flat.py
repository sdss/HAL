#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2021-12-20
# @Filename: test_apogee_dome_flat.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from hal.exceptions import MacroError


if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from hal.actor import HALCommandType
    from hal.macros.apogee_dome_flat import APOGEEDomeFlatMacro

    from ..simulation import MockedActor, SimulatedAPO


pytestmark = [pytest.mark.asyncio]


async def test_apogee_dome_flat_gang_not_at_cart(
    actor: MockedActor, command: HALCommandType
):
    macro = actor.helpers.macros["apogee_dome_flat"]
    macro.reset(command=command)

    await macro.run()

    # Macros don't finish commands.
    assert not macro.command.status.is_done
    assert not macro.running

    reply_codes = [reply.flag for reply in actor.mock_replies]
    assert "e" in reply_codes


async def test_apogee_dome_flat_succeeds(
    actor: MockedActor, command: HALCommandType, mocker: MockerFixture
):
    mocker.patch.object(
        actor.helpers.apogee.gang_helper,
        "at_cartridge",
        return_value=True,
    )

    mocker.patch.object(
        actor.helpers.ffs,
        "all_closed",
        return_value=True,
    )

    macro = actor.helpers.macros["apogee_dome_flat"]
    macro.reset(command=command)

    await macro.run()

    assert not macro.running

    reply_codes = [reply.flag for reply in actor.mock_replies]
    assert "e" not in reply_codes


@pytest.fixture
def macro(apo: SimulatedAPO):
    macro = apo.actor.helpers.macros["apogee_dome_flat"]
    macro.reset(command=apo.command)

    yield macro


async def test_apogee_dome_flat_ffs_open(apo: SimulatedAPO, macro: APOGEEDomeFlatMacro):
    """The FFS are closed for the flat and then reopened."""

    apo.set_ffs("10")

    assert await macro.run() is True

    assert apo.sent.to("mcp") == ["ffs.close", "ffs.open"]
    assert apo.sent.to("apogee") == [
        "shutter open",
        "expose time=50.0 object=domeflat",
        "shutter close",
    ]


@pytest.mark.parametrize("is_open", [True, False])
async def test_apogee_dome_flat_shutter_in_position(
    apo: SimulatedAPO, macro: APOGEEDomeFlatMacro, is_open: bool
):
    """The shutter is not opened if already open, but is always closed."""

    apo.set("apogee", "shutterLimitSwitch", is_open, not is_open)

    assert await macro.run() is True

    commands = [cmd for cmd in apo.sent.to("apogee") if "shutter" in cmd]
    assert commands == (
        ["shutter close"] if is_open else ["shutter open", "shutter close"]
    )
    assert apo.messages("error") == []


@pytest.mark.parametrize("command", ["open", "close"])
async def test_apogee_dome_flat_shutter_fails(
    apo: SimulatedAPO, macro: APOGEEDomeFlatMacro, command: str
):
    apo.sent.fail(f"apogee shutter {command}")

    assert await macro.run() is False

    exposed = any("expose" in cmd for cmd in apo.sent.to("apogee"))
    assert exposed is (command == "close")


async def test_apogee_dome_flat_ffs_unknown(
    apo: SimulatedAPO, macro: APOGEEDomeFlatMacro
):
    apo.set_ffs("00")

    assert await macro.run() is False

    assert "Cannot determine state of FFS." in apo.messages("error")[0]
    assert apo.sent[-1] == "apogee shutter close"


@pytest.mark.parametrize("n_read,state,flashes", [(3, "Reading", True), (2, "Done", 0)])
async def test_flash_lamps(
    apo: SimulatedAPO,
    macro: APOGEEDomeFlatMacro,
    mocker: MockerFixture,
    n_read: int,
    state: str,
    flashes: int,
):
    lamp_off = mocker.MagicMock()
    lamp_off.status.did_fail = False
    send_command = mocker.AsyncMock(return_value=lamp_off)
    mocker.patch.object(apo.command, "send_command", new=send_command)

    # The lamps must flash while exposing.
    def read():
        apo.set("apogee", "utrReadState", "file", state, n_read, 47)

    apo.sent.on("apogee expose", read)

    assert await macro.run() is True
    await apo.clock.settle()

    assert apo.sent.to("mcp") == (["ff.on"] if flashes else [])
    assert send_command.call_count == int(flashes)
    if flashes:
        send_command.assert_called_once_with("mcp", "ff.off")
        assert 4 in apo.clock.sleeps

    # The callback has been removed.
    read()
    await apo.clock.settle()
    assert send_command.call_count == int(flashes)


async def test_flash_lamps_fails(
    apo: SimulatedAPO, macro: APOGEEDomeFlatMacro, mocker: MockerFixture
):
    key = mocker.MagicMock(value=[])
    assert await macro._flash_lamps(key) is None

    lamp_off = mocker.MagicMock()
    lamp_off.status.did_fail = True
    mocker.patch.object(
        apo.command,
        "send_command",
        new=mocker.AsyncMock(return_value=lamp_off),
    )

    key.value = ["file", "Reading", 3, 47]
    with pytest.raises(MacroError, match="Failed flashing lamps"):
        await macro._flash_lamps(key)


async def test_ffs_state_is_reset(apo: SimulatedAPO, macro: APOGEEDomeFlatMacro):
    apo.set_ffs("10")
    await macro.run()

    # Now the FFS are closed and the macro fails before the ffs stage.
    apo.set_ffs("01")
    apo.set("mcp", "apogeeGang", "4")
    await apo.clock.settle()

    apo.sent.clear()
    macro.reset(apo.command)
    assert await macro.run() is False

    assert "mcp ffs.open" not in apo.sent
