#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_command_bypass.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest


if TYPE_CHECKING:
    from ..simulation import MockedActor


async def test_bypass(actor: MockedActor):
    cmd = await actor.invoke_mock_command("bypass enable jaeger tcc")
    assert cmd.status.did_succeed
    assert actor.helpers.bypasses == {"jaeger", "tcc"}

    # Disabling something that is not bypassed is not an error.
    cmd = await actor.invoke_mock_command("bypass disable jaeger ffs")
    assert cmd.status.did_succeed
    assert actor.helpers.bypasses == {"tcc"}
    assert cmd.replies.get("bypasses") == ["tcc"]


@pytest.mark.parametrize("verb", ["enable", "disable"])
async def test_bypass_invalid(actor: MockedActor, verb: str):
    cmd = await actor.invoke_mock_command(f"bypass {verb} jaeger bad")

    assert cmd.status.did_fail
    assert cmd.replies.get("error") == "Invalid bypass name bad."
    assert actor.helpers.bypasses == set()


@pytest.mark.parametrize("name", ["apogee", "boss"])
async def test_bypass_spectrographs(actor: MockedActor, name: str):
    cmd = await actor.invoke_mock_command(f"bypass enable {name}")
    assert cmd.status.did_succeed
    assert getattr(actor.helpers, name).bypassed


async def test_available_bypasses(actor: MockedActor):
    names = ["all", "apogee", "boss", "cherno", "ffs", "jaeger", "lamps", "tcc"]
    assert sorted(actor.helpers._available_bypasses) == names
