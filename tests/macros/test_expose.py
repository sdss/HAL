#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_expose.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING

import pytest

from hal.macros.expose import ExposeMacro


if TYPE_CHECKING:
    from typing import Any

    from ..simulation import SimulatedAPO, SimulatedLCO, SimulatedObservatory


@pytest.fixture
def macro(observatory: SimulatedObservatory):
    macro = observatory.actor.helpers.macros["expose"]
    macro.reset(observatory.command, count_boss=1, count_apogee=1)

    yield macro


@pytest.fixture
def apo_macro(apo: SimulatedAPO):
    macro = apo.actor.helpers.macros["expose"]
    macro.reset(apo.command, count_boss=1, count_apogee=1)

    yield macro


async def test_expose(observatory: SimulatedObservatory, macro: ExposeMacro):
    macro.reset(
        observatory.command,
        count_boss=2,
        count_apogee=2,
        initial_apogee_dither="A",
        with_fpi=True,
    )
    assert await macro.run() is True

    sent = observatory.sent

    apogee = [cmd for cmd in sent.to("apogee") if cmd.startswith("expose")]
    assert len(apogee) == 4
    assert "apogeefpi open" in sent

    if observatory.actor.observatory == "APO":
        exposures = [cmd for cmd in sent.to("boss") if "itime=900" in cmd]
        assert "mcp ffs.open" in sent
        assert sent.index("apogee shutter open") < sent.index(f"apogee {apogee[0]}")
        assert sent[-1] == "apogee shutter close"
    else:
        exposures = [cmd for cmd in sent.to("yao") if "--object 900" in cmd]
        assert not any("apogee shutter" in cmd for cmd in sent)
    assert len(exposures) == 2

    assert observatory.configuration.goto_complete
    assert macro.expose_helper._monitor_task is None


@pytest.mark.parametrize(
    "model,key,value,message",
    [
        (
            "apogee",
            "exposureState",
            ["Exposing", "", 1, "a"],
            "APOGEE is already exposing",
        ),
        ("boss", "exposureState", ["INTEGRATING", 1.0, 1.0], "BOSS is already"),
        ("mcp", "apogeeGang", ["4"], "gang connector is not at the cart"),
        ("mcp", "apogeeGang", ["17"], "gang connector is not at the cart"),
        ("mcp", "neLampCommandedOn", [True], "Some lamps are on"),
    ],
)
async def test_prepare_fails(
    apo: SimulatedAPO,
    apo_macro: ExposeMacro,
    model: str,
    key: str,
    value: list[Any],
    message: str,
):
    apo.set(model, key, *value)
    await apo.clock.settle()

    assert await apo_macro.run() is False

    assert message in apo.messages("error")[0]
    assert not any("expose time" in cmd or "itime" in cmd for cmd in apo.sent)


async def test_prepare_fbi_leds_on(
    observatory: SimulatedObservatory, macro: ExposeMacro
):
    observatory.sent.reply("jaeger ieb status", fbi_led=[0.0, 5.0])

    assert await macro.run() is False
    assert "FBI LEDs are not off." in observatory.messages("error")[0]


async def test_prepare_fbi_leds_unknown(apo: SimulatedAPO, apo_macro: ExposeMacro):
    apo.sent.fail("jaeger ieb status")

    assert await apo_macro.run() is True
    assert "Failed getting FBI levels but moving on." in apo.actor.mock_replies


@pytest.mark.parametrize("stage", ["expose_boss", "expose_apogee"])
async def test_single_instrument(apo: SimulatedAPO, apo_macro: ExposeMacro, stage: str):
    apo_macro.reset(
        apo.command,
        [stage],
        count_boss=1,
        count_apogee=1,
        apogee_exptime=900,
        readout_matching=False,
    )
    assert await apo_macro.run() is True

    assert bool(apo.sent.to("boss")) is (stage == "expose_boss")
    assert bool(apo.sent.to("apogee")) is (stage == "expose_apogee")


async def test_shutter_reported_closed(apo: SimulatedAPO, apo_macro: ExposeMacro):
    """The cleanup commands the shutter even if it is reported as closed."""

    apo.set("apogee", "shutterLimitSwitch", False, True)

    assert await apo_macro.run() is True
    assert "apogee shutter open" in apo.sent
    assert apo.sent[-1] == "apogee shutter close"


async def test_boss_reading_lco(lco: SimulatedLCO):
    """The macro fails before doing anything if BOSS is still reading."""

    macro = lco.actor.helpers.macros["expose"]
    macro.reset(lco.command, count_boss=1, count_apogee=1)
    lco.set("yao", "sp2_status_names", "READING")

    assert await macro.run() is False
    assert "BOSS is already exposing." in lco.messages("error")[0]
    assert lco.sent == []
    assert "BOSS is reading." in lco.actor.mock_replies


async def test_exposure_fails(apo: SimulatedAPO, apo_macro: ExposeMacro):
    apo.sent.fail("boss exposure")

    assert await apo_macro.run() is False
    assert apo.sent[-1] == "apogee shutter close"


@pytest.mark.parametrize("state", ["INTEGRATING", "IDLE"])
async def test_cleanup_messages(apo: SimulatedAPO, apo_macro: ExposeMacro, state: str):
    apo.set("apogee", "exposureState", "Exposing", "science", 1, "file")
    apo.set("boss", "exposureState", state, 10.0, 5.0)

    await apo_macro.cleanup()

    replies = apo.actor.mock_replies
    assert "APOGEE exposure is running. Not cancelling it." in replies
    is_running = "BOSS exposure is running. Not cancelling it." in replies
    assert is_running is (state == "INTEGRATING")

    # The shutter is not closed until the exposure finishes.
    await apo.clock.settle()
    assert apo.sent == []

    apo.set("apogee", "exposureState", "Done", "science", 1, "file")
    await apo.clock.settle()
    assert apo.sent == ["apogee shutter close"]


async def test_cancel_while_exposing(apo: SimulatedAPO, apo_macro: ExposeMacro):
    """Cancelling does not close the shutter until the APOGEE exposure is done."""

    def exposing():
        apo.set("apogee", "exposureState", "Exposing", "science", 1, "file")

    event = apo.sent.block("apogee expose time")

    task = asyncio.create_task(apo_macro.run())
    while not any(cmd.startswith("apogee expose") for cmd in apo.sent):
        await apo.clock.settle()
    exposing()

    apo_macro.cancel()
    await task
    await apo.clock.settle()
    assert apo_macro.cancelled
    assert "apogee shutter close" not in apo.sent

    # Aborting the exposure closes the shutter now, and only once.
    apogee = apo.actor.helpers.apogee
    await apogee.abort(apo.command)
    apo.set("apogee", "exposureState", "Stopped", "science", 1, "file")
    event.set()
    await apo.clock.settle()
    assert apo.sent.to("apogee")[-2:] == ["expose stop", "shutter close"]
    assert apo.sent.count("apogee shutter close") == 1


async def test_cleanup_reading_lco(lco: SimulatedLCO):
    macro = lco.actor.helpers.macros["expose"]
    assert isinstance(macro, ExposeMacro)
    macro.reset(lco.command)
    lco.set("yao", "sp2_status_names", "READING")

    await macro.cleanup()
    assert "BOSS is reading." in lco.actor.mock_replies


async def test_pause_and_resume(apo: SimulatedAPO, apo_macro: ExposeMacro):
    """The next exposure does not start until the macro is resumed."""

    apo_macro.reset(apo.command, count_boss=2, count_apogee=1)
    readout = apo.sent.block("boss exposure readout")

    task = asyncio.create_task(apo_macro.run())
    while "boss exposure readout" not in apo.sent:
        await apo.clock.settle()

    await apo_macro._pause()
    await apo_macro._pause()
    assert "Macro is already paused." in apo.actor.mock_replies

    readout.set()
    for _ in range(5):
        await apo.clock.settle()
    assert len([cmd for cmd in apo.sent if "itime" in cmd]) == 1
    assert not task.done()

    await apo_macro._resume()
    await apo_macro._resume()
    assert "Macro is already running." in apo.actor.mock_replies

    assert await task is True
    assert len([cmd for cmd in apo.sent if "itime" in cmd]) == 2


async def test_add_exposure_while_paused(apo: SimulatedAPO, apo_macro: ExposeMacro):
    """The readout of the last exposure is awaited if an exposure is added."""

    exposure = apo.sent.block("boss exposure science")
    readout = apo.sent.block("boss exposure readout")

    task = asyncio.create_task(apo_macro.run())
    while not any("itime" in cmd for cmd in apo.sent):
        await apo.clock.settle()

    await apo_macro._pause()
    exposure.set()
    await apo.clock.settle()

    apo_macro.expose_helper.update_params(count_boss=2, count_apogee=1)
    apo_macro.expose_helper.refresh()
    await apo_macro._resume()
    for _ in range(5):
        await apo.clock.settle()

    # Still reading the first exposure.
    assert len([cmd for cmd in apo.sent if "itime" in cmd]) == 1

    readout.set()
    assert await task is True
    assert len([cmd for cmd in apo.sent if "itime" in cmd]) == 2


async def test_configuration_is_observed(apo: SimulatedAPO, apo_macro: ExposeMacro):
    assert await apo_macro.run() is True
    assert apo.configuration.observed


async def test_new_configuration_is_not_observed(
    apo: SimulatedAPO, apo_macro: ExposeMacro
):
    """Marks the configuration that was exposed and not one loaded afterwards."""

    exposed = apo.configuration

    def load():
        values = apo.configuration_loaded(200, 2000, 20)
        apo.set("jaeger", "configuration_loaded", *values)

    apo.sent.on("boss exposure science", load)

    assert await apo_macro.run() is True
    assert exposed.observed
    assert apo.configuration.design_id == 2000
    assert not apo.configuration.observed


@pytest.mark.parametrize("when", ["before_cleanup", "after_macro", "new_design"])
async def test_last_readout_fails(
    observatory: SimulatedObservatory, macro: ExposeMacro, when: str
):
    """The design is not observed if the last readout fails, also after the macro."""

    is_apo = observatory.actor.observatory == "APO"
    readout = "boss exposure readout" if is_apo else "yao read"
    observatory.sent.fail(readout)
    if when != "before_cleanup":
        event = observatory.sent.block(readout)

    exposed = observatory.configuration

    macro.reset(observatory.command, count_boss=1, count_apogee=1)
    assert await macro.run() is True

    if when != "before_cleanup":
        assert exposed.observed
        if when == "new_design":
            values = observatory.configuration_loaded(200, 2000, 20)
            observatory.set("jaeger", "configuration_loaded", *values)
            await observatory.clock.settle()
            observatory.configuration.observed = True
        event.set()

    for _ in range(20):
        await observatory.clock.settle()

    assert not exposed.observed
    message = f"Design {exposed.design_id} (configuration {exposed.configuration_id})"
    assert any(message in text for text in observatory.messages("text"))

    # The current design is not affected if it is a different one.
    if when == "new_design":
        assert observatory.configuration.observed

    # Something else tries to mark it as observed.
    exposed.mark_observed()
    assert not exposed.observed


async def test_readout_failure_is_cleared(apo: SimulatedAPO, apo_macro: ExposeMacro):
    """The design is observed if it is exposed again."""

    configuration = apo.configuration
    configuration.mark_readout_failed()

    assert await apo_macro.run() is True
    assert configuration.observed


@pytest.mark.parametrize("reason", ["fails", "cancelled", "no_exposures"])
async def test_configuration_is_not_observed(
    apo: SimulatedAPO, apo_macro: ExposeMacro, reason: str
):
    if reason == "fails":
        apo.sent.fail("boss exposure science")
        assert await apo_macro.run() is False
    elif reason == "no_exposures":
        apo_macro.reset(apo.command, [])
        assert await apo_macro.run() is True
    else:
        apo.sent.block("boss exposure science")
        task = asyncio.create_task(apo_macro.run())
        while not any("itime" in cmd for cmd in apo.sent):
            await apo.clock.settle()
        apo_macro.cancel()
        await task
        assert apo_macro.cancelled

    assert not apo.configuration.observed


async def test_etr(apo: SimulatedAPO, apo_macro: ExposeMacro):
    """The remaining time decreases as the exposures progress."""

    helper = apo_macro.expose_helper
    assert helper.etr == 918  # Two APOGEE dithers

    apogee, boss = helper.yield_apogee(), helper.yield_boss()
    first_apogee, first_boss = next(apogee), next(boss)

    apo.clock.now += 100
    helper.update_status()
    assert helper.etr == 818

    first_apogee.done = True
    apo.clock.now += 359
    next(apogee)
    helper.update_status()
    assert helper.etr == 459

    first_boss.done = True
    apo.clock.now += 1000
    helper.update_status()
    assert helper.etr == 0


async def test_helper_without_dithering(apo: SimulatedAPO, apo_macro: ExposeMacro):
    apo_macro.reset(
        apo.command,
        count_boss=2,
        count_apogee=2,
        dither=False,
        initial_apogee_dither="B",
    )

    exposures = apo_macro.expose_helper.apogee_exps
    assert [exp.dither_position for exp in exposures] == ["B"] * 4


@pytest.mark.parametrize("pairs,expected", [(True, 4), (False, 3)])
async def test_helper_reduce_below_current(
    apo: SimulatedAPO, apo_macro: ExposeMacro, pairs: bool, expected: int
):
    """Exposures that have already started, and their pairs, are preserved."""

    apo_macro.reset(apo.command, count_boss=5, count_apogee=5, pairs=pairs)
    helper = apo_macro.expose_helper

    helper.n_apogee = 3
    helper.n_boss = 3
    helper.update_params(count_boss=1, count_apogee=1)
    helper.refresh()

    assert len(helper.boss_exps) == 3
    assert len(helper.apogee_exps) == expected


@pytest.mark.parametrize(
    "opts",
    [
        {"boss_exptime": 0, "readout_matching": True},
        {"apogee_exptime": 0, "readout_matching": False},
        {"count_apogee": 0},
    ],
)
async def test_helper_no_apogee_exposures(
    apo: SimulatedAPO, apo_macro: ExposeMacro, opts: dict[str, Any]
):
    apo_macro.reset(apo.command, **opts)
    assert apo_macro.expose_helper.apogee_exps == []


async def test_helper_keeps_dither_while_running(
    apo: SimulatedAPO, apo_macro: ExposeMacro
):
    helper = apo_macro.expose_helper
    next(helper.yield_apogee())
    assert helper.running

    helper.update_params(initial_apogee_dither="B")
    assert helper.params.initial_apogee_dither == "A"


async def test_boss_unread(observatory: SimulatedObservatory, macro: ExposeMacro):
    """The error says that the exposure is unread and not that BOSS is exposing."""

    if observatory.actor.observatory == "APO":
        observatory.set("boss", "exposureState", "LEGIBLE", 0.0, 0.0)
    else:
        observatory.set("yao", "sp2_status_names", "IDLE", "READOUT_PENDING")

    assert await macro.run() is False
    assert "has not been read" in observatory.messages("error")[0]

    replies = observatory.actor.mock_replies
    assert "BOSS has an exposure that has not been read." in replies
    assert "BOSS exposure is running. Not cancelling it." not in replies


@pytest.mark.parametrize("abort", [False, True])
@pytest.mark.parametrize("running", [False, True])
async def test_cancel_reads_boss(lco: SimulatedLCO, abort: bool, running: bool):
    """A cancelled exposure is read when it finishes, except if it is aborted.

    ``abort-exposures`` can be used after cancelling or while the macro is running.

    """

    def set_state(*state: str):
        lco.set("yao", "sp2_status_names", *state)

    macro = lco.actor.helpers.macros["expose"]
    assert isinstance(macro, ExposeMacro)
    macro.reset(lco.command, count_boss=1, count_apogee=1)

    finish = lco.sent.block("yao expose")
    lco.sent.on("yao expose", lambda: set_state("IDLE", "READOUT_PENDING"))
    lco.sent.on("yao read", lambda: set_state("IDLE"))
    lco.sent.on("yao abort", lambda: set_state("IDLE"))

    task = asyncio.create_task(macro.run())
    while not any(cmd.startswith("yao expose") for cmd in lco.sent):
        await lco.clock.settle()
    set_state("EXPOSING", "READOUT_PENDING")

    if not (abort and running):
        macro.cancel()
        await task

    if abort:
        lco.sent.fail("yao expose")
        command = await lco.actor.invoke_mock_command("abort-exposures")
        await command
        assert command.status.did_succeed

    await task
    assert macro.cancelled

    finish.set()
    for _ in range(20):
        await lco.clock.settle()

    assert ("yao read" in lco.sent) is not abort

    # BOSS is ready to expose again.
    lco.sent._results.pop("yao expose", None)
    macro.reset(lco.command, count_boss=1, count_apogee=1)
    assert await macro.run() is True
