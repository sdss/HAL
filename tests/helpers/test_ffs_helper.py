#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_ffs_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import pytest

from hal.helpers.ffs import FFSStatus


@pytest.fixture
def ffs(apo):
    yield apo.actor.helpers.ffs


async def test_open_close(apo, ffs):
    assert ffs.all_closed()

    await ffs.close(apo.command)
    assert apo.sent == []

    await ffs.open(apo.command)
    assert ffs.all_open()

    await ffs.open(apo.command)
    assert apo.sent == ["mcp ffs.open"]

    await ffs.close(apo.command)
    assert apo.sent == ["mcp ffs.open", "mcp ffs.close"]


@pytest.mark.parametrize("value", [[], [None] * 8])
async def test_unknown(apo, ffs, value):
    apo.set("mcp", "ffsStatus", *value)

    assert ffs.get_values() == [FFSStatus.UNKNWON] * 8
    assert not ffs.all_open()
    assert not ffs.all_closed()


async def test_partially_open(apo, ffs):
    apo.set("mcp", "ffsStatus", *["10"] * 7, "01")

    assert not ffs.all_open()
    assert not ffs.all_closed()


@pytest.mark.xfail(
    strict=True,
    raises=ValueError,
    reason="BUG: fails if the status of only some of the petals is unknown.",
)
async def test_some_petals_unknown(apo, ffs):
    apo.set("mcp", "ffsStatus", *["10"] * 7, None)

    assert ffs.get_values() == [FFSStatus.OPEN] * 7 + [FFSStatus.UNKNWON]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="BUG: the FFS timeout in the configuration file is not used.",
)
async def test_timeout(apo, ffs):
    await ffs.open(apo.command)
    assert apo.sent.kwargs[0].get("time_limit") == 30
