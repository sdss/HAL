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


async def test_some_petals_unknown(apo, ffs):
    apo.set("mcp", "ffsStatus", *["10"] * 7, None)

    assert ffs.get_values() == [FFSStatus.OPEN] * 7 + [FFSStatus.UNKNWON]
    assert not ffs.all_open()

    # The FFS are commanded if any of the petals is unknown.
    await ffs.open(apo.command)
    assert apo.sent == ["mcp ffs.open"]


async def test_timeout(apo, ffs):
    await ffs.open(apo.command)
    await ffs.close(apo.command)
    assert [kwargs.get("time_limit") for kwargs in apo.sent.kwargs] == [30, 30]
