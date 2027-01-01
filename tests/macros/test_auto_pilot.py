#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2024-04-01
# @Filename: test_auto.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from typing import TYPE_CHECKING, cast

import pytest
from pytest_mock import MockerFixture

from clu.command import Command

from hal import config
from hal.exceptions import MacroError
from hal.helpers.jaeger import Configuration
from hal.macros.auto_pilot import AutoPilotMacro
from hal.macros.expose import ExposeMacro

from ..simulation import as_mock


if TYPE_CHECKING:
    from typing import Any

    from hal.macros.macro import Macro

    from ..simulation import MockedActor, SimulatedAPO, SimulatedObservatory


@pytest.fixture
def mock_auto_pilot_macro(mocker: MockerFixture, actor: MockedActor):
    macro = actor.helpers.macros["auto_pilot"]
    orig_run = macro.run

    async def cancel_macro():
        # Cancel macro after one iteration.
        macro.cancelled = True
        return True

    macro.run = mocker.AsyncMock(side_effect=cancel_macro)
    macro.command = Command(actor=actor)

    yield actor.helpers.macros["auto_pilot"]

    macro.run = orig_run


def test_auto_pilot_macro(actor: MockedActor):
    macro = actor.helpers.macros["auto_pilot"]
    assert isinstance(macro, AutoPilotMacro)


async def test_auto_pilot_command(
    actor: MockedActor,
    mock_auto_pilot_macro: AutoPilotMacro,
    mocker: MockerFixture,
):
    mock_auto_pilot_macro.reset = mocker.AsyncMock()

    cmd = actor.invoke_mock_command("auto-pilot")
    await cmd

    assert cmd.status.did_succeed

    assert isinstance(mock_auto_pilot_macro.run, AsyncMock)
    mock_auto_pilot_macro.run.assert_called()

    calls = [
        mocker.call(cmd, count=1, preload_ahead_time=None),
        mocker.call(cmd, reset_config=False),
    ]
    mock_auto_pilot_macro.reset.assert_has_calls(calls)

    assert mock_auto_pilot_macro.config["count"] == 1
    assert mock_auto_pilot_macro.config["preload_ahead_time"] == 300


@pytest.mark.parametrize(
    "observatory,design_mode,exptime,wait_time",
    [
        ("APO", "dark_time", 900, 617),
        ("APO", "bright_time", 730, 447),
        ("LCO", "dark_time", 900, 604),
        ("LCO", "bright_time", 900, 604),
    ],
)
async def test_auto_pilot_expose_time(
    actor: MockedActor,
    mock_auto_pilot_macro: AutoPilotMacro,
    mocker: MockerFixture,
    observatory: str,
    design_mode: str,
    exptime: float,
    wait_time: int,
):
    expose_macro: Macro = actor.helpers.macros["expose"]
    reset_mock = mocker.patch.object(expose_macro, "reset")
    mocker.patch.object(expose_macro, "run")
    mocker.patch.object(expose_macro, "wait_until_complete", return_value=True)

    cherno_helper = mock_auto_pilot_macro.helpers.cherno
    mocker.patch.object(cherno_helper, "is_guiding", return_value=True)
    mocker.patch.object(cherno_helper, "guiding_at_rms", return_value=True)

    conf_mock = mocker.patch.object(
        mock_auto_pilot_macro.helpers.jaeger,
        "configuration",
    )
    conf_mock.design_mode = design_mode

    mocker.patch.object(mock_auto_pilot_macro.system_state, "wait_integration_done")
    preload_mock = mocker.patch.object(mock_auto_pilot_macro, "_schedule_preload")

    mock_auto_pilot_macro.command.actor.observatory = observatory
    await mock_auto_pilot_macro.expose()

    preload_mock.assert_called()
    preload_mock.assert_called_with(
        config["macros"]["auto_pilot"]["preload_ahead_time"]
    )

    reset_mock.assert_called_with(
        mocker.ANY,
        ["expose_boss", "expose_apogee"],
        count_boss=1,
        count_apogee=1,
        boss_exptime=exptime,
        apogee_exptime=exptime,
        initial_apogee_dither="A",
    )


async def test_auto_pilot_macro_preload_ahead(
    actor: MockedActor,
    mock_auto_pilot_macro: AutoPilotMacro,
    mocker: MockerFixture,
):
    mock_auto_pilot_macro.reset = mocker.AsyncMock()
    cmd = actor.invoke_mock_command("auto-pilot --preload-ahead 100")
    await cmd

    assert cmd.status.did_succeed
    calls = [
        mocker.call(cmd, count=1, preload_ahead_time=100),
        mocker.call(cmd, reset_config=False),
    ]
    mock_auto_pilot_macro.reset.assert_has_calls(calls)


@pytest.fixture
def macro(observatory: SimulatedObservatory):
    macro = observatory.actor.helpers.macros["auto_pilot"]
    macro.reset(observatory.command)

    # Do not wait for a new keyword when a design is loaded.
    def load():
        values = observatory.configuration_loaded(200, 2000, 20)
        observatory.set("jaeger", "configuration_loaded", *values)

    observatory.sent.on("jaeger configuration load", load)
    observatory.sent.on("cherno acquire", lambda: observatory.set_rms(0.5))

    yield macro


def _set_boss(simulation: SimulatedObservatory, exposing: bool):
    """Sets the state of the BOSS spectrograph."""

    if simulation.actor.observatory == "APO":
        state = "INTEGRATING" if exposing else "IDLE"
        simulation.set("boss", "exposureState", state, 0.0, 0.0)
    else:
        state = "EXPOSING" if exposing else "IDLE"
        simulation.set("yao", "sp2_status_names", state)


async def test_auto_pilot_full(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    """Loads a design, goes to field, exposes, and preloads the next design."""

    helpers = observatory.actor.helpers
    helpers.jaeger.configuration = None

    # The exposure does not finish until the next design has been preloaded.
    is_apo = observatory.actor.observatory == "APO"
    exposure = "boss exposure science" if is_apo else "yao expose --object"
    event = observatory.sent.block(exposure)
    observatory.sent.on("jaeger configuration preload", event.set)

    assert await macro.run() is True

    sent = observatory.sent
    order = [
        "jaeger configuration load --extra",
        "jaeger configuration execute",
        "cherno guide",
        exposure,
        "jaeger configuration preload",
    ]
    indices = [
        next(ii for ii, cmd in enumerate(sent) if cmd.startswith(prefix))
        for prefix in order
    ]
    assert indices == sorted(indices)

    assert helpers.jaeger.configuration is not None
    assert helpers.jaeger.configuration.design_id == 2000
    assert helpers.jaeger.configuration.observed


@pytest.mark.parametrize("instrument", ["apogee", "boss"])
async def test_prepare_unknown_state(
    observatory: SimulatedObservatory,
    macro: AutoPilotMacro,
    mocker: MockerFixture,
    instrument: str,
):
    if instrument == "apogee":
        observatory.set("apogee", "exposureState", None, None, None, None)
    elif observatory.actor.observatory == "APO":
        observatory.set("boss", "exposureState", None, None, None)
    else:
        observatory.set("yao", "sp2_status_names", None)

    assert await macro.run() is False

    error = f"Unknown {instrument.upper()} exposure state"
    assert error in observatory.messages("error")[0]
    assert observatory.sent == []


@pytest.mark.parametrize("observed", [True, False])
async def test_prepare_while_exposing(
    observatory: SimulatedObservatory, macro: AutoPilotMacro, observed: bool
):
    """Preloads a design if the current one has been observed."""

    boss = observatory.actor.helpers.boss
    observatory.configuration.observed = observed

    _set_boss(observatory, True)
    boss._exposure_time_remaining = 100

    task = asyncio.create_task(macro.prepare())
    await observatory.clock.settle()
    assert not task.done()

    _set_boss(observatory, False)
    await task

    readout = config["durations"]["boss"][observatory.actor.observatory]["readout"]
    expected = f"configuration preload --extra-epoch-delay {100 + readout}"
    assert observatory.sent.to("jaeger") == ([expected] if observed else [])


async def test_preload_design_waits(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    boss = observatory.actor.helpers.boss
    _set_boss(observatory, True)
    boss._exposure_time_remaining = 400

    task = asyncio.create_task(macro._preload_design())
    await observatory.clock.settle()
    assert observatory.sent == []

    boss._exposure_time_remaining = 300
    await task
    assert len(observatory.sent.to("jaeger")) == 1


async def test_wait_integration_reads_pending(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    boss = observatory.actor.helpers.boss
    is_apo = observatory.actor.observatory == "APO"
    event = observatory.sent.block("boss exposure readout" if is_apo else "yao read")

    await boss.expose(observatory.command, 1, read_async=True)

    wait = macro.system_state.wait_integration_done(wait_readout_done=True)
    task = asyncio.create_task(wait)
    await observatory.clock.settle()
    assert not task.done()

    event.set()
    await task
    assert not boss.readout_pending


@pytest.mark.parametrize("stage", ["load", "goto_field", "expose"])
async def test_readout_failed(
    observatory: SimulatedObservatory, macro: AutoPilotMacro, stage: str
):
    """The auto-pilot stops if the last readout failed, even after new exposures."""

    boss = observatory.actor.helpers.boss
    is_apo = observatory.actor.observatory == "APO"
    readout = "boss exposure readout" if is_apo else "yao read"

    observatory.sent.fail(readout)
    await boss.expose(observatory.command, 1, read_async=True)
    for _ in range(20):
        await observatory.clock.settle()
    assert not boss.readout_pending

    await boss.expose(observatory.command, 1)
    observatory.sent.clear()

    with pytest.raises(MacroError, match="BOSS readout failed. Stopping auto-pilot"):
        await getattr(macro, stage)()
    assert observatory.sent == []


async def test_load_unobserved(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    await macro.load()

    assert "Found unobserved configuration" in observatory.actor.mock_replies
    assert observatory.sent == []


async def test_load_from_queue(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    observatory.configuration.observed = True
    await macro.load()

    assert observatory.configuration.design_id == 2000


async def test_load_fails(observatory: SimulatedObservatory, macro: AutoPilotMacro):
    observatory.actor.helpers.jaeger.configuration = None

    observatory.sent.on("jaeger configuration load", lambda: None)
    with pytest.raises(MacroError, match="No active configuration"):
        await macro.load()

    observatory.sent.fail("jaeger configuration load")
    with pytest.raises(MacroError, match="Failed loading design"):
        await macro.load()


@pytest.mark.parametrize("fails", [True, False])
async def test_load_preloaded(
    observatory: SimulatedObservatory,
    macro: AutoPilotMacro,
    mocker: MockerFixture,
    fails: bool,
):
    """If the preloaded design fails to load, uses the queue."""

    jaeger = observatory.actor.helpers.jaeger
    jaeger.preloaded = mocker.MagicMock(design_id=1)
    if fails:
        observatory.sent.fail("jaeger configuration load --from-preloaded")

    await macro.load()

    expected = ["configuration load --from-preloaded"]
    if fails:
        expected.append("configuration load --extra-epoch-delay 0.0")
    assert observatory.sent.to("jaeger") == expected
    assert observatory.configuration.design_id == 2000


async def test_goto_field_no_configuration(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    observatory.actor.helpers.jaeger.configuration = None
    with pytest.raises(MacroError, match="No configuration loaded"):
        await macro.goto_field()


@pytest.mark.parametrize("attribute", ["goto_complete", "cloned"])
async def test_goto_field_skipped(
    observatory: SimulatedObservatory, macro: AutoPilotMacro, attribute: str
):
    setattr(observatory.configuration, attribute, True)
    await macro.goto_field()

    assert observatory.sent == []


async def test_goto_field_fails(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    observatory.sent.fail("jaeger fvc loop")
    with pytest.raises(MacroError, match="Goto-field failed"):
        await macro.goto_field()


@pytest.mark.parametrize("failed", [True, False])
async def test_waits_for_running_macros(
    observatory: SimulatedObservatory, macro: AutoPilotMacro, failed: bool
):
    """Waits for macros started by the user, and fails if they do."""

    for name in ["goto_field", "expose"]:
        running = observatory.actor.helpers.macros[name]
        running.reset(observatory.command)
        running.running = True

        task = asyncio.create_task(getattr(macro, name)())
        await observatory.clock.settle()
        assert not task.done()

        running.failed = failed
        running.running = False

        if failed:
            with pytest.raises(MacroError, match="failed. Cancelling auto mode"):
                await task
        else:
            observatory.set_guider(2)
            observatory.set_rms(0.5)
            await task
            await macro._cancel_preload_task()


async def test_expose_not_guiding(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    with pytest.raises(MacroError, match="Guider is not running"):
        await macro.expose()


async def test_expose_does_not_converge(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    observatory.set_guider(2)
    observatory.set_rms(10)

    with pytest.raises(MacroError, match="Timed out waiting for guider"):
        await macro.expose()


async def test_expose_fails(
    observatory: SimulatedObservatory, macro: AutoPilotMacro, mocker: MockerFixture
):
    observatory.set_guider(2)
    observatory.set_rms(1)
    expose = observatory.actor.helpers.macros["expose"]
    mocker.patch.object(expose, "run", return_value=False)

    with pytest.raises(MacroError, match="Expose failed during auto mode"):
        await macro.expose()

    macro.cancelled = True
    await macro.cleanup()
    assert macro._preload_task is None


async def test_schedule_preload_cancelled(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    expose = observatory.actor.helpers.macros["expose"]
    assert isinstance(expose, ExposeMacro)
    expose.reset(observatory.command)
    expose._running = True
    expose.expose_helper.etr = 100

    macro.cancelled = True
    await macro._schedule_preload(300)

    assert "Auto-pilot was cancelled. Not preloading" in observatory.actor.mock_replies
    assert observatory.sent == []


@pytest.mark.parametrize("enabled", [["boss"], ["apogee"], ["apogee", "boss"]])
async def test_enabled_instruments(
    observatory: SimulatedObservatory,
    macro: AutoPilotMacro,
    mocker: MockerFixture,
    enabled: list[str],
):
    observatory.set_guider(2)
    observatory.set_rms(1)
    mocker.patch.dict(config, {"enabled_instruments": enabled})

    await macro.expose()
    await macro._cancel_preload_task()

    boss = "boss exposure science" if macro.observatory == "APO" else "yao expose"
    assert any(cmd.startswith(boss) for cmd in observatory.sent) is ("boss" in enabled)

    apogee = any(cmd.startswith("apogee expose") for cmd in observatory.sent)
    assert apogee is ("apogee" in enabled)


@pytest.mark.parametrize("count", [1, 2])
async def test_apogee_exposure_time_without_boss(
    observatory: SimulatedObservatory,
    macro: AutoPilotMacro,
    mocker: MockerFixture,
    count: int,
):
    """APOGEE exposes for the same time whether BOSS is enabled or not."""

    observatory.set_guider(2)
    observatory.set_rms(1)
    expose = observatory.actor.helpers.macros["expose"]
    assert isinstance(expose, ExposeMacro)
    macro.config["count"] = count

    exptimes = []
    for enabled in [["apogee", "boss"], ["apogee"]]:
        mocker.patch.dict(config, {"enabled_instruments": enabled})
        await macro.expose()
        await macro._cancel_preload_task()
        await macro.system_state.wait_integration_done(wait_readout_done=True)
        exptimes.append([exp.exptime for exp in expose.expose_helper.apogee_exps])

    with_boss, without_boss = exptimes
    assert len(without_boss) == len(with_boss) == count * 2
    assert sum(without_boss) == pytest.approx(sum(with_boss), abs=len(with_boss))
    if count == 1:
        assert without_boss == with_boss


async def test_no_enabled_instruments(
    observatory: SimulatedObservatory, macro: AutoPilotMacro, mocker: MockerFixture
):
    observatory.set_guider(2)
    observatory.set_rms(1)
    mocker.patch.dict(config, {"enabled_instruments": []})

    with pytest.raises(MacroError, match="No instruments are enabled"):
        await macro.expose()


async def test_expose_cancelled(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    """Cancelling the expose macro stops the auto-pilot."""

    actor = observatory.actor
    configuration = observatory.configuration
    configuration.goto_complete = True
    observatory.set_guider(2)
    observatory.set_rms(1)

    is_apo = actor.observatory == "APO"
    exposure = "boss exposure science" if is_apo else "yao expose"
    observatory.sent.block(exposure)

    # Prevent the next design from being preloaded, since the simulated time runs fast.
    cmd = actor.invoke_mock_command("auto-pilot --preload-ahead=-1")
    while not any(sent.startswith(exposure) for sent in observatory.sent):
        await observatory.clock.settle()

    stop_cmd = await actor.invoke_mock_command("expose --stop")
    assert stop_cmd.status.did_succeed

    await cmd
    assert cmd.status.did_succeed
    assert macro.cancelled
    assert not macro.running

    # The task to preload the next design is cancelled and there is only one exposure.
    assert macro._preload_task is None
    assert not configuration.observed
    assert len([sent for sent in observatory.sent if sent.startswith(exposure)]) == 1
    assert "jaeger configuration" not in " ".join(observatory.sent)


async def test_failure_cancels_preload(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    observatory.configuration.goto_complete = True
    observatory.set_guider(2)
    observatory.set_rms(1)
    observatory.sent.reply("jaeger ieb status", fbi_led=[5.0, 5.0])

    assert await macro.run() is False

    task = macro._preload_task
    done = task is None or task.done()
    if task:
        task.cancel()
    assert done


@pytest.mark.parametrize(
    "position,expected", [("A", "AB"), ("B", "BA"), ("?", "AB"), (None, "AB")]
)
async def test_expose_starts_at_current_dither(
    observatory: SimulatedObservatory,
    macro: AutoPilotMacro,
    mocker: MockerFixture,
    position: str | None,
    expected: str,
):
    observatory.set_guider(2)
    observatory.set_rms(1)
    observatory.set("apogee", "ditherPosition", 13.0, position)

    expose = observatory.actor.helpers.macros["expose"]
    assert isinstance(expose, ExposeMacro)
    mocker.patch.object(expose, "run", return_value=True)

    await macro.expose()
    await macro._cancel_preload_task()

    exposures = expose.expose_helper.apogee_exps
    assert "".join(exp.dither_position for exp in exposures) == expected


async def test_expose_waits_for_guider(
    observatory: SimulatedObservatory, macro: AutoPilotMacro, mocker: MockerFixture
):
    """The guide loop starts in the background and can take some time."""

    expose = observatory.actor.helpers.macros["expose"]
    mocker.patch.object(expose, "run", return_value=True)
    observatory.set_rms(1)

    is_guiding = mocker.patch.object(observatory.actor.helpers.cherno, "is_guiding")
    is_guiding.side_effect = [False] * 5 + [True] * 10

    await macro.expose()
    await macro._cancel_preload_task()

    as_mock(expose.run).assert_called_once()


async def test_load_waits_for_configuration(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    """Waits for the new configuration instead of using the previous one."""

    observatory.configuration.observed = True
    observatory.sent.on("jaeger configuration load", lambda: None)

    task = asyncio.create_task(macro.load())
    while len(observatory.clock.sleeps) < 3:
        await asyncio.sleep(0)
    assert not task.done()

    values = observatory.configuration_loaded(200, 2000, 20)
    observatory.set("jaeger", "configuration_loaded", *values)
    await task

    message = "Processing configuration 200 (2000)"
    assert message in observatory.actor.mock_replies


async def test_load_configuration_not_received(
    observatory: SimulatedObservatory, macro: AutoPilotMacro
):
    observatory.configuration.observed = True
    observatory.sent.on("jaeger configuration load", lambda: None)

    await macro.load()

    replies = observatory.actor.mock_replies
    assert "No new configuration was received" in replies
    assert sum(observatory.clock.sleeps) == pytest.approx(5, abs=0.2)


@pytest.fixture
def exposing(observatory: SimulatedObservatory, macro: AutoPilotMacro):
    """The expose macro is running and it is time to preload the next design."""

    expose = observatory.actor.helpers.macros["expose"]
    assert isinstance(expose, ExposeMacro)
    expose.reset(observatory.command)
    expose._running = True
    expose.expose_helper.etr = 300

    yield expose

    expose._running = False


async def test_preload_retries(
    observatory: SimulatedObservatory,
    macro: AutoPilotMacro,
    exposing: ExposeMacro,
    mocker: MockerFixture,
):
    jaeger = observatory.actor.helpers.jaeger
    load = mocker.patch.object(jaeger, "load_from_queue", side_effect=[False, True])

    await macro._schedule_preload(300)

    assert load.call_count == 2
    assert observatory.configuration.observed
    assert observatory.clock.sleeps == [1, 10]


async def test_preload_retries_max_attempts(
    observatory: SimulatedObservatory, macro: AutoPilotMacro, exposing: ExposeMacro
):
    observatory.sent.fail("jaeger configuration preload")
    await macro._schedule_preload(300)

    assert len(observatory.sent.to("jaeger")) == 3


@pytest.mark.parametrize("reason", ["cancelled", "etr", "finished"])
async def test_preload_does_not_retry(
    observatory: SimulatedObservatory,
    macro: AutoPilotMacro,
    exposing: ExposeMacro,
    mocker: MockerFixture,
    reason: str,
):
    """Does not retry if the preload may overlap with the load of the next design."""

    def fail(*args: Any, **kwargs: Any):
        if reason == "cancelled":
            macro.cancelled = True
        elif reason == "etr":
            exposing.expose_helper.etr = 59
        else:
            exposing._running = False
        return False

    jaeger = observatory.actor.helpers.jaeger
    load = mocker.patch.object(jaeger, "load_from_queue", side_effect=fail)

    await macro._schedule_preload(300)

    assert load.call_count == 1
    assert observatory.configuration.observed


@pytest.fixture
def apo_macro(apo: SimulatedAPO):
    """The auto-pilot at APO, ready to expose."""

    apo.set("apogee", "shutterLimitSwitch", False, True)
    for state in [True, False]:
        apo.sent.on(
            f"apogee shutter {'open' if state else 'close'}",
            lambda state=state: apo.set(
                "apogee", "shutterLimitSwitch", state, not state
            ),
        )

    apo.set_guider(2)
    apo.set_rms(1)

    macro = apo.actor.helpers.macros["auto_pilot"]
    assert isinstance(macro, AutoPilotMacro)
    macro.reset(apo.command)

    yield macro


def _preload(apo: SimulatedAPO, cloned: bool | None = False):
    preloaded = Configuration(apo.actor, 2000, preloaded=True)
    preloaded.cloned = cast("bool", cloned)
    apo.actor.helpers.jaeger.preloaded = preloaded


async def test_folds_after_expose(apo: SimulatedAPO, apo_macro: AutoPilotMacro):
    """Starts folding the robots without waiting for the APOGEE shutter to close."""

    _preload(apo)
    fold = apo.sent.block("jaeger configuration reverse")
    close = apo.sent.block("apogee shutter close")

    task = asyncio.create_task(apo_macro.expose())
    while "apogee shutter close" not in apo.sent:
        await apo.clock.settle()
    await apo.clock.settle()

    assert "jaeger configuration reverse" in apo.sent
    assert not task.done()

    # The auto-pilot continues with the next design while the robots move.
    close.set()
    await task
    assert not fold.is_set()

    fold.set()
    await apo_macro._cancel_preload_task()
    assert await apo.actor.helpers.jaeger.was_folded(apo.command)

    # Without a new configuration, goto-field is needed again and we cannot expose.
    apo.configuration.goto_complete = True
    expose = apo.actor.helpers.macros["expose"]
    expose.reset(apo.command)
    assert await expose.run() is False
    assert "The robots have been folded" in apo.messages("error")[-1]

    apo.sent.clear()
    await apo_macro.goto_field()
    assert "jaeger configuration execute" in apo.sent
    assert not await apo.actor.helpers.jaeger.was_folded(apo.command)


@pytest.mark.parametrize(
    "reason",
    [
        "disabled",
        "not_preloaded",
        "cloned",
        "unknown_cloned",
        "offset",
        "stages",
        "bypassed",
        "cancelling",
        "cancelled",
        "failed",
        "readout",
        "exposing",
    ],
)
async def test_does_not_fold(
    apo: SimulatedAPO, apo_macro: AutoPilotMacro, mocker: MockerFixture, reason: str
):
    _preload(apo, cloned={"cloned": True, "unknown_cloned": None}.get(reason, False))
    helpers = apo.actor.helpers

    if reason == "disabled":
        apo_macro.config["fold_after_expose"] = {"APO": False}
    elif reason == "not_preloaded":
        helpers.jaeger.preloaded = None
    elif reason == "offset":
        assert helpers.jaeger.preloaded is not None
        helpers.jaeger.preloaded.offset = True
    elif reason == "stages":
        mocker.patch.object(Configuration, "get_goto_field_stages", return_value=[])
    elif reason == "bypassed":
        helpers.bypasses.add("jaeger")
    elif reason == "cancelling":
        mocker.patch.object(apo_macro, "is_cancelling", return_value=True)
    elif reason in ["cancelled", "failed"]:
        setattr(apo_macro, reason, True)
    elif reason == "readout":
        helpers.boss.readout_error = "error"
    elif reason == "exposing":
        _set_boss(apo, True)

    apo_macro._fold_robots()
    await apo.clock.settle()

    assert apo.sent.to("jaeger") == []


async def test_does_not_fold_lco(observatory: SimulatedObservatory):
    config_ = config["macros"]["auto_pilot"]
    for option in ["fold_after_expose", "open_apogee_shutter_early"]:
        assert config_[option] == {"APO": True, "LCO": False}


async def test_fold_error_closes_shutter(
    apo: SimulatedAPO, apo_macro: AutoPilotMacro, mocker: MockerFixture
):
    mocker.patch.object(apo_macro, "_fold_robots", side_effect=ValueError("error"))
    await apo_macro.expose()
    await apo_macro._cancel_preload_task()

    assert apo.sent.to("apogee")[-1] == "shutter close"
    assert "Failed running tasks after exposing: error" in apo.actor.mock_replies


async def test_opens_shutter_early(apo: SimulatedAPO, apo_macro: AutoPilotMacro):
    """The shutter is opened during goto-field and not commanded again to expose."""

    apo.set_guider(1)
    await apo_macro.goto_field()

    sent = apo.sent
    assert sent.index("apogee shutter open") > sent.index("mcp hgcd_off")

    apo.set_rms(1)
    await apo_macro.expose()
    await apo_macro._cancel_preload_task()

    assert sent.count("apogee shutter open") == 1
    assert sent.count("apogee shutter close") == 1


async def test_opens_shutter_without_goto(apo: SimulatedAPO, apo_macro: AutoPilotMacro):
    """The shutter is opened while waiting for the guider to converge."""

    apo.set_rms(10)
    task = asyncio.create_task(apo_macro.expose())
    while "apogee shutter open" not in apo.sent:
        await asyncio.sleep(0)
    assert not apo.actor.helpers.macros["expose"].running

    with pytest.raises(MacroError, match="Timed out waiting for guider"):
        await task

    # The exposures have not started so the shutter must be closed.
    apo_macro.failed = True
    await apo_macro.cleanup()
    assert apo.sent.to("apogee") == ["shutter open", "shutter close"]


async def test_goto_fails_closes_shutter(apo: SimulatedAPO, apo_macro: AutoPilotMacro):
    apo.set_guider(1)
    apo.sent.fail("cherno acquire")
    apo.set_rms(10)

    assert await apo_macro.run() is False
    assert apo.actor.helpers.apogee.get_shutter_position() is False
    assert apo.sent.to("apogee")[-1] == "shutter close"


async def test_does_not_open_shutter_without_apogee(
    apo: SimulatedAPO, apo_macro: AutoPilotMacro, mocker: MockerFixture
):
    mocker.patch.dict(config, {"enabled_instruments": ["boss"]})
    await apo_macro.expose()
    await apo_macro._cancel_preload_task()

    assert apo.sent.to("apogee") == []
