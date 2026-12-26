#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_cherno_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import pytest

from hal.exceptions import HALError
from hal.helpers.cherno import GuiderStatus


@pytest.fixture
def cherno(apo):
    yield apo.actor.helpers.cherno


@pytest.mark.parametrize(
    "value,status,is_guiding",
    [
        ("0x1", GuiderStatus.IDLE, False),
        ("0x2", GuiderStatus.EXPOSING, True),
        ("0xa", GuiderStatus.EXPOSING | GuiderStatus.CORRECTING, True),
        ("0x20", GuiderStatus.FAILED, False),
        ("0x40", GuiderStatus.WAITING, True),
        ("0x0", GuiderStatus.UNKNOWN, False),
    ],
)
async def test_guider_status(apo, cherno, value, status, is_guiding):
    apo.set("cherno", "guider_status", value)
    await apo.clock.settle()

    assert cherno.status == status
    assert cherno.is_guiding() is is_guiding


async def test_guiding_at_rms(apo, cherno):
    apo.set_guider(2)
    assert not cherno.guiding_at_rms(1)  # RMS is unknown

    apo.set_rms(0.8)
    assert cherno.guiding_at_rms(1)
    assert not cherno.guiding_at_rms(0.5)

    apo.set_guider(1)
    assert not cherno.guiding_at_rms(1)
    assert cherno.guiding_at_rms(1, allow_not_guiding=True)

    # RMS is too old.
    apo.set_guider(2)
    apo.clock.now += 121
    assert not cherno.guiding_at_rms(1)


async def test_wait_for_rms(apo, cherno, mocker):
    mocker.patch.object(cherno, "guiding_at_rms", side_effect=[False, False, True])

    assert await cherno.wait_for_rms(1)
    assert apo.clock.sleeps == [0.5, 0.5]


async def test_wait_for_rms_timeout(apo, cherno):
    with pytest.raises(TimeoutError):
        await cherno.wait_for_rms(1, max_wait=20)
    assert sum(apo.clock.sleeps) == pytest.approx(20, abs=1)


async def test_wait_until_guiding(apo, cherno, mocker):
    assert await cherno.wait_until_guiding(10) is False
    assert sum(apo.clock.sleeps) == 10

    apo.clock.sleeps.clear()
    mocker.patch.object(cherno, "is_guiding", side_effect=[False, False, True])
    assert await cherno.wait_until_guiding(10) is True
    assert apo.clock.sleeps == [0.5, 0.5]


async def test_acquire_blocks(apo, cherno):
    await cherno.acquire(
        apo.command,
        exposure_time=5,
        target_rms=1.0,
        max_iterations=3,
        wait_time=2,
    )

    assert apo.sent == [
        (
            "cherno acquire -r 1.0 -t 5 -x 3 -w 2 --max-exposure-time 30 "
            "--dynamic-exposure-time"
        )
    ]

    apo.sent.fail("cherno acquire")
    with pytest.raises(HALError):
        await cherno.acquire(apo.command, target_rms=1.0)


async def test_acquire_continuous_does_not_block(apo, cherno):
    await cherno.acquire(
        apo.command,
        max_exposure_time=0,
        dynamic_exposure_time=False,
    )
    assert apo.sent == []

    await apo.clock.settle()
    assert apo.sent == ["cherno acquire -c -t 15"]


@pytest.mark.parametrize("wait", [True, False])
async def test_guide(apo, cherno, wait):
    await cherno.guide(apo.command, exposure_time=10, wait_time=5, wait=wait)
    assert len(apo.sent) == int(wait)

    await apo.clock.settle()
    assert apo.sent == [
        "cherno guide -t 10 -w 5 --max-exposure-time 30 --dynamic-exposure-time"
    ]


async def test_stop_and_reset_offsets(apo, cherno):
    await cherno.stop_guiding(apo.command)
    await cherno.reset_offsets(apo.command)

    assert apo.sent == ["cherno stop", "cherno offset"]


@pytest.mark.parametrize("method", ["guide", "acquire"])
@pytest.mark.parametrize("fails", [True, False])
async def test_guide_failure_is_reported(apo, cherno, method, fails):
    """Failures are reported also when the command runs in the background."""

    if fails:
        apo.sent.fail(f"cherno {method}")

    await getattr(cherno, method)(apo.command)
    assert len(cherno._background_tasks) == 1

    await apo.clock.settle()
    assert len(cherno._background_tasks) == 0

    errors = apo.messages("error")
    assert len(errors) == int(fails)
    if fails:
        assert "Guider stopped unexpectedly" in errors[0]


async def test_guide_background_cancelled(apo, cherno):
    apo.sent.block("cherno guide")
    await cherno.guide(apo.command)

    (task,) = cherno._background_tasks
    await apo.clock.settle()
    task.cancel()
    await apo.clock.settle()

    assert apo.messages("error") == []
