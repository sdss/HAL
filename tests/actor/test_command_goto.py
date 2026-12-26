#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_command_goto.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest


if TYPE_CHECKING:
    from ..simulation import SimulatedAPO, SimulatedLCO


@pytest.mark.parametrize(
    "command,az,alt,rot",
    [
        ("gotoStow", 121, 30, 0),
        ("gotoAll60", 60, 60, 60),
        ("gotoStow60", 120, 60, 0),
        ("gotoInstrumentChange", 121, 90, 0),
    ],
)
async def test_goto(apo: SimulatedAPO, command: str, az: int, alt: int, rot: int):
    cmd = await apo.actor.invoke_mock_command(command)

    assert cmd.status.did_succeed
    assert len(apo.sent) == 1
    assert apo.sent[0].startswith(f"tcc track {az:f}, {alt:f} mount")
    assert f"/rotangle={rot:f}" in apo.sent[0]


async def test_goto_fails(apo: SimulatedAPO):
    apo.set("tcc", "azStat", 0.0, 0.0, 0.0, 1)

    cmd = await apo.actor.invoke_mock_command("gotoStow")

    assert cmd.status.did_fail
    assert "Some axes are not clear" in cmd.replies.get("error")
    assert apo.sent == []


async def test_goto_lco(lco: SimulatedLCO):
    cmd = await lco.actor.invoke_mock_command("gotoStow")

    assert cmd.status.did_fail
    error = "The goto commands are not available at LCO."
    assert cmd.replies.get("error") == error
    assert lco.sent == []
