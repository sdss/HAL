#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_goto_field_stages.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING

import pytest

from hal.exceptions import HALError, MacroError
from hal.helpers.lamps import LampsHelperAPO
from hal.macros.goto_field import _GotoFieldBaseMacro
from hal.macros.macro import Macro, StageStatus

from ..simulation import SimulatedAPO, SimulatedLCO


if TYPE_CHECKING:
    from typing import Any

    from pytest_mock import MockerFixture

    from hal.macros.goto_field import GotoFieldAPOMacro, GotoFieldLCOMacro
    from hal.macros.macro import StageType

    from ..simulation import (
        SentCommands,
        SimulatedObservatory,
    )


# The method is mocked in all the tests. This is the original one.
SEND_COMMAND = Macro.send_command

SLEW = "tcc track 10.0, 60.0 icrs /rottype=object/rotang=5"
KEEP = "/keep=(arc,gcorr,calib,bore)"


@pytest.fixture
def macro(observatory: SimulatedObservatory):
    macro = observatory.actor.helpers.macros["goto_field"]
    macro.reset(observatory.command)

    yield macro


@pytest.fixture
def apo_macro(apo: SimulatedAPO):
    macro = apo.actor.helpers.macros["goto_field"]
    macro.reset(apo.command)

    yield macro


@pytest.fixture
def lco_macro(lco: SimulatedLCO):
    macro = lco.actor.helpers.macros["goto_field"]
    macro.reset(lco.command)

    yield macro


def _index(sent: SentCommands, prefix: str):
    """Returns the position of the first command that starts with ``prefix``."""

    return next(ii for ii, cmd in enumerate(sent) if cmd.startswith(prefix))


async def _run(
    simulation: SimulatedObservatory,
    macro: _GotoFieldBaseMacro,
    stages: list[StageType],
    **opts: Any,
):
    """Runs some stages of the macro."""

    macro.reset(simulation.command, stages, **opts)
    result = await macro.run()
    await simulation.clock.settle()

    return result


async def test_new_field(observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro):
    """Runs the full sequence used by the auto-pilot for a new field."""

    configuration = observatory.configuration
    stages = configuration.get_goto_field_stages()

    assert await _run(observatory, macro, stages) is True

    sent = observatory.sent
    is_apo = observatory.actor.observatory == "APO"

    slew = SLEW if is_apo else "lcotcc target 10.0, 60.0 /posAngle="
    arc = "boss exposure arc" if is_apo else "yao expose --arc"

    order = [
        "cherno stop",
        "cherno offset",
        slew,
        "jaeger fvc loop",
        arc,
        "cherno acquire",
        "cherno guide",
    ]
    indices = [_index(sent, prefix) for prefix in order]
    assert indices == sorted(indices)
    assert _index(sent, "jaeger configuration execute") < _index(sent, "jaeger fvc")

    assert configuration.goto_complete

    # All the lamps are off and the FFS open.
    if is_apo:
        lamps = observatory.actor.helpers.lamps.list_status()
        assert not any(lamp[0] for lamp in lamps.values())
        assert observatory.actor.helpers.ffs is not None
        assert observatory.actor.helpers.ffs.all_open()
    else:
        assert "lcolamps off" in sent[-3:]


async def test_prepare_configuration_too_old(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    observatory.clock.now += 3601

    assert await _run(observatory, macro, ["reconfigure"]) is False
    assert "Configuration is too old" in observatory.messages("error")[-1]
    assert "jaeger configuration execute" not in observatory.sent


async def test_prepare_configuration_age_unknown(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo.actor.models["jaeger"]["configuration_loaded"].last_seen = None

    assert await _run(apo, apo_macro, ["reconfigure"]) is True
    assert "The age of the loaded configuration is unknown." in apo.actor.mock_replies


async def test_prepare_apogee_disabled(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setitem(apo.actor.config, "enabled_instruments", ["boss"])

    await _run(apo, apo_macro, ["lamps"])
    assert apo.sent.to("apogee") == []


@pytest.mark.parametrize(
    "stages,on",
    [
        (["boss_flat"], ["ff_on"]),
        (["boss_arcs"], ["hgcd_on", "ne_on"]),
        (["fvc", "boss_arcs"], ["hgcd_on"]),
        (["fvc", "boss_flat"], []),
    ],
)
async def test_prepare_lamps(
    apo: SimulatedAPO,
    apo_macro: GotoFieldAPOMacro,
    stages: list[StageType],
    on: list[str],
):
    """Turns on the lamps in advance, except those that affect the FVC image."""

    apo.set_ffs("10")
    apo_macro.reset(apo.command, stages)

    await apo_macro.prepare()
    if apo_macro._lamps_task:
        await apo_macro._lamps_task
    await apo.clock.settle()

    assert [cmd for cmd in apo.sent.to("mcp") if cmd.endswith("_on")] == on
    assert "ffs.close" in apo.sent.to("mcp")


async def test_reconfigure_not_folded(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    observatory.sent.reply("jaeger unwind --status", folded=[False])

    assert await _run(observatory, macro, ["reconfigure"]) is True
    assert observatory.sent.to("jaeger") == [
        "unwind --status",
        "configuration reverse",
        "configuration execute",
    ]


@pytest.mark.parametrize("bypass", ["jaeger", "all"])
async def test_reconfigure_bypassed(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro, bypass: str
):
    """The robots are not moved and the macro continues with the next stages."""

    observatory.actor.helpers.bypasses.add(bypass)

    assert await _run(observatory, macro, ["slew", "reconfigure", "guide"]) is True
    assert observatory.sent.to("jaeger") == []
    assert any(cmd.startswith("cherno guide") for cmd in observatory.sent)
    assert (
        "jaeger is bypassed. Not reconfiguring the FPS array."
        in observatory.actor.mock_replies
    )


@pytest.mark.parametrize("unwind_fails", [True, False])
async def test_reconfigure_reverse_fails(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, unwind_fails: bool
):
    apo.sent.fail("jaeger configuration reverse")
    if unwind_fails:
        apo.sent.fail("jaeger unwind")
    # The last matching result is used.
    apo.sent._results.pop("jaeger unwind --status")
    apo.sent.reply("jaeger unwind --status", folded=[False])

    assert await _run(apo, apo_macro, ["reconfigure"]) is not unwind_fails

    executed = "configuration execute" in apo.sent.to("jaeger")
    assert "unwind" in apo.sent.to("jaeger")
    assert executed is not unwind_fails


async def test_reconfigure_offset(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    """The robots are not folded, but only the first time."""

    observatory.sent.reply("jaeger unwind --status", folded=[False])
    observatory.configuration.offset = True

    assert await _run(observatory, macro, ["reconfigure", "fvc"]) is True
    assert observatory.sent.to("jaeger") == [
        "unwind --status",
        "configuration execute",
        "fvc loop",
    ]

    # The offset trajectory cannot be used again from the new positions.
    observatory.sent.clear()
    assert await _run(observatory, macro, ["reconfigure"]) is True
    assert "configuration reverse" in observatory.sent.to("jaeger")


async def test_reconfigure_no_configuration(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    """If HAL does not know the configuration, folds the robots and executes it."""

    observatory.sent.reply("jaeger unwind --status", folded=[False])
    observatory.actor.helpers.jaeger.configuration = None

    assert await _run(observatory, macro, ["reconfigure"]) is True
    assert observatory.sent.to("jaeger") == [
        "unwind --status",
        "configuration reverse",
        "configuration execute",
    ]


async def test_reconfigure_offset_folded(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    observatory.configuration.offset = True

    assert await _run(observatory, macro, ["reconfigure"]) is True
    assert observatory.sent.to("jaeger") == ["unwind --status", "configuration execute"]
    assert not observatory.configuration.offset


@pytest.mark.parametrize("unwind_fails", [True, False])
async def test_reconfigure_offset_robots_moved(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, unwind_fails: bool
):
    """Unwinds the robots, since the reverse trajectory is not valid either."""

    sent = apo.sent
    sent.fail(
        "jaeger configuration execute",
        error=["Trajectory validation failed. The robots have moved."],
    )

    def on_unwind():
        if "jaeger unwind" in sent:  # Not with --status
            sent._results.pop("jaeger configuration execute")

    sent.on("jaeger unwind", on_unwind)

    if unwind_fails:
        sent.fail("jaeger unwind")
    # The last matching result is used.
    sent._results.pop("jaeger unwind --status")
    sent.reply("jaeger unwind --status", folded=[False])

    apo.configuration.offset = True

    assert await _run(apo, apo_macro, ["reconfigure"]) is not unwind_fails

    expected = ["unwind --status", "configuration execute", "unwind"]
    if not unwind_fails:
        expected.append("configuration execute")
    assert sent.to("jaeger") == expected
    assert apo.configuration.offset is unwind_fails


@pytest.mark.parametrize("message", [{}, {"error": ["Trajectory failed: collision"]}])
async def test_reconfigure_offset_fails(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, message: dict[str, Any]
):
    """Does not move the robots again after any other error."""

    apo.sent.reply("jaeger unwind --status", folded=[False])
    apo.sent.fail("jaeger configuration execute", **message)
    apo.configuration.offset = True

    assert await _run(apo, apo_macro, ["reconfigure", "fvc"]) is False
    assert apo.sent.to("jaeger") == ["unwind --status", "configuration execute"]
    assert "Failed executing the offset trajectory" in apo.messages("error")[-1]


async def test_reconfigure_offset_fold_failed(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    """If folding the robots failed they can be anywhere."""

    apo.sent.fail("jaeger configuration reverse")
    apo.sent.reply("jaeger unwind --status", folded=[False])
    apo.configuration.offset = True
    apo.actor.helpers.jaeger.start_folding(apo.command)

    assert await _run(apo, apo_macro, ["reconfigure"]) is True
    assert apo.sent.to("jaeger") == [
        "configuration reverse",
        "unwind --status",
        "unwind",
        "configuration execute",
    ]


async def test_partial_goto_is_complete(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    """Only the selected stages are needed, e.g., arcs for a cloned configuration."""

    configuration = observatory.configuration
    assert not configuration.goto_complete

    assert await _run(observatory, macro, ["boss_arcs"]) is True
    assert configuration.goto_complete


async def test_fvc_fails(observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro):
    observatory.sent.fail("jaeger fvc loop")

    assert await _run(observatory, macro, ["fvc", "guide"]) is False
    assert "FVC loop failed." in observatory.actor.mock_replies
    assert not observatory.configuration.goto_complete
    assert not any(cmd.startswith("cherno guide") for cmd in observatory.sent)


@pytest.mark.parametrize(
    "opts,expected",
    [
        ({"fixed_rot": False}, f"{SLEW} /rotwrap=middle {KEEP}"),
        (
            {"fixed_rot": True, "fixed_altaz": False},
            "tcc track 10.0, 60.0 icrs /rota=190 /rottype=mount",
        ),
        (
            {"fixed_rot": True, "fixed_altaz": True},
            "tcc track 121, 70 mount /rota=190 /rottype=mount",
        ),
        ({"keep_offsets": False}, f"{SLEW} /rotwrap=middle "),
    ],
)
async def test_slew_apo(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, opts: dict[str, Any], expected: str
):
    assert await _run(apo, apo_macro, ["slew"], **opts) is True

    # The rotator is halted for the FVC.
    assert apo.sent.to("tcc") == [expected.removeprefix("tcc "), "axis stop rot"]


@pytest.mark.parametrize(
    "fixed_altaz,message",
    [(True, "fixed alt/az/rot position"), (False, "fixed rotator angle")],
)
async def test_slew_apo_fixed_message(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, fixed_altaz: bool, message: str
):
    opts = {"fixed_rot": True, "fixed_altaz": fixed_altaz}
    assert await _run(apo, apo_macro, ["slew"], **opts) is True
    assert f"Slewing to field with {message}." in apo.actor.mock_replies


async def test_background_task_fails(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    """The macro does not wait for the shutter, but reports if it fails."""

    apo.set("apogee", "shutterLimitSwitch", True, False)
    apo.sent.fail("apogee shutter close")

    assert await _run(apo, apo_macro, ["slew"]) is True
    await apo.clock.settle()

    error = "Closing the APOGEE shutter failed: Command 'apogee shutter close' failed."
    assert any(error in message for message in apo.messages("error"))
    assert len(apo_macro._background_tasks) == 0


async def test_slew_apo_fails(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, mocker: MockerFixture
):
    apo.set("tcc", "azStat", 0.0, 0.0, 0.0, 1)
    assert await _run(apo, apo_macro, ["slew"]) is False
    assert "Some axes are not clear" in apo.messages("error")[-1]

    apo.set("tcc", "azStat", 0.0, 0.0, 0.0, 0)
    mocker.patch.object(apo.actor.helpers.tcc, "do_slew", return_value=False)
    assert await _run(apo, apo_macro, ["slew"], fixed_rot=True) is False
    assert "Failed slewing to position" in apo.messages("error")[-1]


@pytest.mark.parametrize("screen", [True, False])
async def test_slew_lco(lco: SimulatedLCO, lco_macro: GotoFieldLCOMacro, screen: bool):
    stages: list[StageType] = (
        ["slew", "boss_flat", "guide"] if screen else ["slew", "guide"]
    )
    assert await _run(lco, lco_macro, stages) is True

    slews = lco.sent.to("lcotcc")
    if screen:
        # The screen is removed before guiding.
        assert len(slews) == 2
        assert slews[0].endswith("/screen")
        assert _index(lco.sent, "yao") < lco.sent.index(f"lcotcc {slews[1]}")
    else:
        assert len(slews) == 1
    assert "/screen" not in slews[-1]


async def test_lco_does_not_stop_guiding_without_slew(
    lco: SimulatedLCO, lco_macro: GotoFieldLCOMacro
):
    await _run(lco, lco_macro, ["fvc"])
    assert "cherno stop" not in lco.sent


async def test_unknown_coordinates(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    values = observatory.configuration_loaded()
    values[3] = None
    observatory.set("jaeger", "configuration_loaded", *values)

    with pytest.raises(MacroError, match="Unknown RA/Dec/PA"):
        macro._get_pointing()


@pytest.mark.parametrize(
    "offsets,expected",
    [
        ({"ra": 1.0, "dec": 2.0, "rot": 3.0}, (12, 62, 8)),
        ({"rot": 0.056}, (10, 60, 5.056)),
        (None, (10, 60, 5)),
    ],
)
async def test_slew_offsets_are_applied(
    observatory: SimulatedObservatory,
    macro: _GotoFieldBaseMacro,
    offsets: dict[str, float] | None,
    expected: tuple[float, float, float],
):
    macro.config["slew_offsets"] = {observatory.actor.observatory: offsets}
    assert macro._get_pointing() == pytest.approx(expected)


async def test_default_slew_offsets(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    """By default no offsets are applied."""

    assert macro._get_pointing() == (10, 60, 5)

    macro.config["slew_offsets"] = None
    assert macro._get_pointing() == (10, 60, 5)


async def test_slew_lco_bypassed(
    lco: SimulatedLCO, lco_macro: GotoFieldLCOMacro, mocker: MockerFixture
):
    """The tcc bypass applies to lcotcc."""

    # Use the original method, which handles the bypasses.
    lco.actor.helpers.bypasses.add("tcc")
    send_command = SEND_COMMAND.__get__(lco_macro)
    mocker.patch.object(lco_macro, "send_command", new=send_command)

    await lco_macro._slew_telescope()

    command = "lcotcc target 10.0, 60.0 /posAngle=5.000"
    assert f"Bypassing command '{command}'" in lco.actor.mock_replies
    assert lco.sent == []


@pytest.mark.parametrize("ready", [True, False])
async def test_flat(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro, ready: bool
):
    is_apo = observatory.actor.observatory == "APO"
    if ready and isinstance(observatory, SimulatedAPO):
        observatory.set_lamp("ff", True, elapsed=100)
    elif ready and isinstance(observatory, SimulatedLCO):
        observatory.set_lamp("TCS_FF", "ON")

    assert await _run(observatory, macro, ["boss_flat"]) is True

    if is_apo:
        assert observatory.sent.to("boss") == [
            "exposure flat itime=25 noreadout",
            "exposure readout",
        ]
        assert not observatory.actor.helpers.lamps.list_status()["ff"][0]
    else:
        assert observatory.sent.to("yao") == ["expose --flat 100 --no-readout", "read"]


async def test_flat_turns_lamp_on(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    apo_macro.reset(apo.command, ["boss_flat"])

    await apo_macro.boss_flat()
    assert "mcp ff_on" in apo.sent
    assert _index(apo.sent, "mcp ff_on") < _index(apo.sent, "boss exposure flat")


@pytest.mark.parametrize(
    "mode,elapsed,expected",
    [
        ("hartmann", None, 10),
        ("arcs", None, 96),
        ("arcs", 50, 46),
        ("hartmann", 50, None),
    ],
)
async def test_arc_lamps_wait_time_apo(
    apo: SimulatedAPO,
    apo_macro: GotoFieldAPOMacro,
    mode: str,
    elapsed: int | None,
    expected: int | None,
):
    """For Hartmanns the lamps do not need to be fully warmed up.

    The arcs are commanded before the lamps are warm, since BOSS flushes first.

    """

    if elapsed:
        apo.set_lamp("HgCd", True, elapsed=elapsed)
        apo.set_lamp("Ne", True, elapsed=elapsed)

    await apo_macro._ensure_lamps(mode)

    waits = [sleep for sleep in apo.clock.sleeps if sleep > 5]
    if elapsed is None and mode == "arcs":
        # The simulated lamps do not turn on until the end of the first wait.
        waits = waits[:1]
    assert waits == ([pytest.approx(expected)] if expected else [])


async def test_flat_and_arcs(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    """The arc waits for the readout of the flat."""

    is_apo = observatory.actor.observatory == "APO"
    readout = "boss exposure readout" if is_apo else "yao read"
    event = observatory.sent.block(readout)

    macro.reset(observatory.command, ["boss_flat", "boss_hartmann", "boss_arcs"])
    task = asyncio.create_task(macro.run())
    while "Waiting for BOSS to read out." not in observatory.actor.mock_replies:
        await observatory.clock.settle()
    assert observatory.sent.to("hartmann") == []

    event.set()
    assert await task is True

    collimate = "ignoreResiduals" if is_apo else "--keep-lamps"
    assert observatory.sent.to("hartmann") == [f"collimate {collimate}"]


async def test_arcs_wait_for_readout(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    event = apo.sent.block("boss exposure readout")
    await apo.actor.helpers.boss.expose(apo.command, 1, read_async=True)

    task = asyncio.create_task(_run(apo, apo_macro, ["boss_arcs"]))
    while "Waiting for BOSS to read out." not in apo.actor.mock_replies:
        await apo.clock.settle()

    assert not any("exposure arc" in cmd for cmd in apo.sent)

    event.set()
    assert await task is True


async def test_hartmann_residuals(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    is_apo = observatory.actor.observatory == "APO"
    keyword = "sp1Residuals" if is_apo else "sp2Residuals"
    observatory.set("hartmann", keyword, 10, 5.0, "Adjust")

    assert await _run(observatory, macro, ["boss_hartmann", "guide"]) is False
    assert "Please adjust the blue ring" in observatory.messages("error")[-1]


async def test_arc_lamps_not_on_yet(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    """Waits the full warm-up time if a lamp is commanded on but is not on yet."""

    warmup = LampsHelperAPO.WARMUP["HgCd"] - 12

    apo.set_lamp("Ne", True, elapsed=1000)
    apo.set_lamp("HgCd", True, on=False, elapsed=1000)

    task = asyncio.create_task(apo_macro._ensure_lamps("arcs"))
    while warmup not in apo.clock.sleeps:
        await asyncio.sleep(0)
    apo.set_lamp("HgCd", True)

    await task
    assert max(apo.clock.sleeps) == warmup


@pytest.mark.parametrize("lead_time,expected", [({"APO": 12}, 8), (None, 20)])
@pytest.mark.parametrize("delay", [0, 3])
async def test_arc_flush_during_warmup(
    apo: SimulatedAPO,
    apo_macro: GotoFieldAPOMacro,
    lead_time: dict[str, float] | None,
    expected: float,
    delay: int,
):
    """The arc starts before Ne is warm, but not if the lamp has just turned on."""

    apo.set_lamp("HgCd", True, elapsed=1000)

    # The lamp takes some time to turn on after being commanded.
    apo.sent.durations["mcp ne_on"] = delay

    command_time: list[float] = []
    apo.sent.on("boss exposure arc", lambda: command_time.append(apo.clock.now))
    apo_macro.reset(apo.command, ["lamps", "boss_arcs"])
    apo_macro.config["arc_lead_time"] = lead_time

    await apo_macro.lamps()
    await apo_macro.boss_arcs()

    on_time = apo.actor.models["mcp"]["NeLamp"].last_seen
    assert command_time[0] - on_time >= expected
    if delay == 0:  # Concurrent sleeps add up in the simulated clock.
        assert command_time[0] - on_time < expected + 4


async def test_shutter_opens_during_acquisition(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    """Only if requested by the auto-pilot."""

    assert await _run(apo, apo_macro, ["acquire"]) is True
    assert "apogee shutter open" not in apo.sent

    assert await _run(apo, apo_macro, ["acquire"], open_apogee_shutter=True) is True
    assert apo.sent.to("apogee")[-1] == "shutter open"


async def test_shutter_opens_before_ffs(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    """The acquisition does not start until the FFS are open but the shutter opens."""

    apo.set_ffs("01")
    event = apo.sent.block("mcp ffs.open")

    task = asyncio.create_task(
        _run(apo, apo_macro, ["acquire"], open_apogee_shutter=True)
    )
    for _ in range(5):
        await apo.clock.settle()

    assert "mcp ffs.open" in apo.sent
    assert "apogee shutter open" in apo.sent
    assert not any(sent.startswith("cherno acquire") for sent in apo.sent)

    event.set()
    assert await task is True
    assert any(sent.startswith("cherno acquire") for sent in apo.sent)


@pytest.mark.parametrize("fails", [True, False])
async def test_reconfigure_waits_until_folded(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, fails: bool
):
    """Waits for the auto-pilot to fold the robots. If that fails unwinds them."""

    if fails:
        apo.sent.fail("jaeger configuration reverse")
        apo.sent.reply("jaeger unwind --status", folded=[False])
    event = apo.sent.block("jaeger configuration reverse")

    jaeger = apo.actor.helpers.jaeger
    jaeger.start_folding(apo.command)
    jaeger.start_folding(apo.command)  # Does nothing

    task = asyncio.create_task(_run(apo, apo_macro, ["reconfigure"]))
    for _ in range(5):
        await apo.clock.settle()
    assert apo.sent.to("jaeger") == ["configuration reverse"]

    event.set()
    assert await task is True

    expected = ["configuration reverse", "unwind --status"]
    if fails:
        expected.append("unwind")
    assert apo.sent.to("jaeger") == [*expected, "configuration execute"]
    assert not await jaeger.was_folded(apo.command)


@pytest.mark.parametrize("stage", ["boss_arcs", "boss_hartmann"])
@pytest.mark.parametrize("lamp", ["HgCd", "Ne"])
async def test_arc_lamp_does_not_turn_on(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, stage: str, lamp: str
):
    """Fails without taking the arc, and turns off the lamps."""

    apo.sent.on(
        f"mcp {lamp.lower()}_on",
        lambda: apo.set_lamp(lamp, True, on=False),
    )

    assert await _run(apo, apo_macro, [stage, "guide"]) is False

    assert any(f"Lamps {lamp} did not turn on" in e for e in apo.messages("error"))
    assert apo.sent.to("boss") == []
    assert apo.sent.to("hartmann") == []
    assert "cherno guide" not in " ".join(apo.sent)
    assert not any(st[0] for st in apo.actor.helpers.lamps.list_status().values())


@pytest.mark.parametrize("mode,warmup", [("arcs", 8), ("hartmann", 10)])
async def test_arc_lamp_turns_on_late(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, mode: str, warmup: int
):
    """Waits for the warm-up after the lamp has turned on."""

    apo.set_lamp("HgCd", True, elapsed=1000)
    apo.sent.on("mcp ne_on", lambda: apo.set_lamp("Ne", True, on=False))

    task = asyncio.create_task(apo_macro._ensure_lamps(mode))
    while "Lamps Ne are not on yet." not in apo.actor.mock_replies:
        await asyncio.sleep(0)
    assert not task.done()

    apo.set_lamp("Ne", True)
    on_time = apo.clock.now

    await task
    assert apo.clock.now - on_time >= warmup


@pytest.mark.parametrize("mode", ["flat", "arcs"])
async def test_lamps_bypassed(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, mode: str
):
    """The lamps are not checked if they are bypassed."""

    apo.actor.helpers.bypasses.add("lamps")
    for lamp in ["ff", "ne", "hgcd"]:
        apo.sent.on(f"mcp {lamp}_on", lambda: None)

    await asyncio.wait_for(apo_macro._ensure_lamps(mode), 5)
    assert not any(st[1] for st in apo.actor.helpers.lamps.list_status().values())


async def test_lamps_stage_without_calibrations(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo_macro.reset(apo.command, ["lamps"])
    await apo_macro.lamps()
    assert apo.sent == []


@pytest.mark.parametrize("stage,cal", [("boss_flat", "ff"), ("boss_hartmann", "Ne")])
async def test_lamps_stage(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, stage: str, cal: str
):
    apo_macro.reset(apo.command, ["lamps", stage])
    await apo_macro.lamps()
    await apo.clock.settle()

    assert apo.actor.helpers.lamps.list_status()[cal][0]


async def test_acquire(observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro):
    assert await _run(observatory, macro, ["acquire"]) is True

    observatory_name = observatory.actor.observatory
    config = macro.config["acquisition"][observatory_name]
    acquire = next(cmd for cmd in observatory.sent if cmd.startswith("cherno acquire"))

    assert f"-r {config['target_rms']}" in acquire
    assert f"-x {config['max_iterations']}" in acquire


@pytest.mark.parametrize("rms,succeeds", [(1.2, True), (5.0, False)])
async def test_acquire_target_not_reached(
    observatory: SimulatedObservatory,
    macro: _GotoFieldBaseMacro,
    rms: float,
    succeeds: bool,
):
    """Continues if the target RMS is not reached but it is good enough."""

    observatory.sent.fail("cherno acquire")
    observatory.set_rms(rms)

    assert await _run(observatory, macro, ["acquire"]) is succeeds


async def test_already_guiding(
    observatory: SimulatedObservatory, macro: _GotoFieldBaseMacro
):
    observatory.set_guider(2)

    assert await _run(observatory, macro, ["acquire", "guide"]) is True
    assert "Already guiding." in observatory.actor.mock_replies
    assert observatory.sent.to("cherno") == ["offset"]


async def test_guide_apo_reslews(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    """If the telescope has not been slewed we need to do it before guiding."""

    await _run(apo, apo_macro, ["guide"])
    assert apo.sent.to("tcc") == [
        f"{SLEW.removeprefix('tcc ')} /rotwrap=nearest {KEEP}"
    ]
    assert "mcp ffs.open" in apo.sent


async def test_guide_apo_not_tracking(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    apo.set("tcc", "axisCmdState", "Tracking", "Tracking", "Halted")

    assert await _run(apo, apo_macro, ["guide"]) is False
    assert "Axes must be tracking" in apo.messages("error")[-1]


async def test_guider_offset(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    await apo_macro._set_guider_offset()
    assert apo.sent == []

    apo_macro.config["guider_offset"] = [1, 2, 3]
    await apo_macro._set_guider_offset()
    assert apo.sent == ["cherno offset 1 2 3"]


async def test_cleanup_reads_pending_exposure(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo.sent.block("boss exposure readout").set()
    apo_macro.reset(apo.command, ["boss_arcs"])

    apo.sent.block("boss exposure readout")
    await apo.actor.helpers.boss.expose(apo.command, 1, read_async=True)

    task = asyncio.create_task(apo_macro.cleanup())
    await apo.clock.settle()
    assert not task.done()

    apo.sent._blocked["boss exposure readout"].set()
    await task
    assert not apo.actor.helpers.boss.readout_pending


async def test_cleanup_turns_lamps_off_after_failure(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo.sent.fail("boss exposure arc")

    assert await _run(apo, apo_macro, ["boss_arcs"]) is False
    assert not any(lamp[0] for lamp in apo.actor.helpers.lamps.list_status().values())


async def test_cleanup_cancels_lamps_task(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo_macro._lamps_task = asyncio.create_task(asyncio.Event().wait())

    await apo_macro.cleanup()
    await apo.clock.settle()
    assert apo_macro._lamps_task.cancelled()


async def test_cleanup_turns_off_lamps_turning_on(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo.set_lamp("HgCd", True, on=False)

    await apo_macro.cleanup()
    assert "mcp hgcd_off" in apo.sent


async def test_not_implemented(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    macro = _GotoFieldBaseMacro()
    macro.reset(apo.command)

    for coro in [
        macro.slew(),
        macro.reslew(),
        macro._all_lamps_off(),
        macro._ensure_lamps("flat"),
    ]:
        with pytest.raises(NotImplementedError):
            await coro


async def test_cancel_goto_field(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    """Cancelling the macro stops at the current stage and turns off the lamps."""

    apo.sent.block("jaeger fvc loop")
    apo_macro.reset(apo.command, ["fvc", "boss_arcs"])

    task = asyncio.create_task(apo_macro.run())
    while "jaeger fvc loop" not in apo.sent:
        await apo.clock.settle()
    apo_macro.cancel()
    await task

    assert apo_macro.cancelled
    assert apo_macro.stage_status["boss_arcs"] == StageStatus.CANCELLED
    assert apo.sent.to("boss") == []


async def test_lco_ensure_lamps_waits_for_task(
    lco: SimulatedLCO, lco_macro: GotoFieldLCOMacro
):
    waited = []

    async def task():
        waited.append(True)

    lco_macro._lamps_task = asyncio.create_task(task())
    await lco_macro._ensure_lamps("arcs")

    assert waited == [True]
    assert lco.sent.to("lcolamps") == ["on HeAr", "on Ne"]


async def test_boss_exposure_fails(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    apo.set("boss", "exposureState", "INTEGRATING", 100.0, 50.0)
    apo_macro.reset(apo.command, ["boss_flat"])

    with pytest.raises(HALError, match="The camera is exposing"):
        await apo_macro.boss_flat()


@pytest.mark.parametrize("halts,wait", [(True, 1), (False, 5)])
async def test_slew_apo_waits_until_halted(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, halts: bool, wait: int
):
    """Slews when the axes have halted, or after the timeout."""

    if halts:
        state = ["Halted"] * 3
        apo.sent.on("tcc axis stop", lambda: apo.set("tcc", "axisCmdState", *state))

    now = apo.clock.now
    slew_times = []
    apo.sent.on("tcc track", lambda: slew_times.append(apo.clock.now - now))

    assert await _run(apo, apo_macro, ["slew", "fvc"]) is True
    assert slew_times == [wait]

    # The rotator is only halted once, before the FVC loop.
    assert apo.sent.to("tcc")[0] == "axis stop"
    assert apo.sent.to("tcc")[2:] == ["axis stop rot"]
    assert apo.sent.index("tcc axis stop rot") < apo.sent.index("jaeger fvc loop")


async def test_cleanup_lco_does_not_wait(lco: SimulatedLCO):
    macro = lco.actor.helpers.macros["goto_field"]
    assert isinstance(macro, _GotoFieldBaseMacro)
    macro.reset(lco.command, ["guide"])
    lco.clock.sleeps.clear()

    await macro.cleanup()
    assert 3 not in lco.clock.sleeps


RM_STAGES: list[StageType] = [
    "slew",
    "reconfigure",
    "fvc",
    "reslew",
    "lamps",
    "boss_flat",
    "boss_arcs",
    "acquire",
    "guide",
]


@pytest.mark.parametrize("is_rm,enabled", [(True, True), (True, False), (False, True)])
async def test_calibration_order(
    observatory: SimulatedObservatory,
    macro: _GotoFieldBaseMacro,
    is_rm: bool,
    enabled: bool,
):
    """The flat is taken after the arcs only for RM fields at APO."""

    observatory.configuration.is_rm_field = is_rm
    macro._base_config["rm_arcs_before_flat"] = enabled

    flat_last = is_rm and enabled and observatory.actor.observatory == "APO"
    expected = ["boss_hartmann", "boss_arcs"]
    expected.insert(2 if flat_last else 0, "boss_flat")

    for stages in [None, [*RM_STAGES, "boss_hartmann"]]:
        macro.reset(observatory.command, stages)
        cals = [st for st in macro.flat_stages if st in expected]
        assert cals == expected
        assert set(macro.flat_stages[1:-1]) == {*RM_STAGES, "boss_hartmann"}


async def test_calibration_order_no_configuration(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo.actor.helpers.jaeger.configuration = None
    apo_macro.reset(apo.command)
    assert apo_macro.stages == ["prepare", *apo_macro.__STAGES__, "cleanup"]


async def test_calibration_order_forced(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo.configuration.is_rm_field = True
    apo_macro.reset(apo.command, ["boss_flat", "boss_arcs"], force=True)
    assert apo_macro.flat_stages[1:-1] == ["boss_flat", "boss_arcs"]


async def test_rm_field(apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro):
    """HgCd warms up before the arcs, and is off before the flat."""

    configuration = apo.configuration
    configuration.is_rm_field = True

    lamps = apo.actor.helpers.lamps
    status: list[list[bool]] = []

    def save_status():
        current = lamps.list_status()
        status.append([current[lamp][1] for lamp in ["ff", "HgCd", "Ne"]])

    apo.sent.on("boss exposure arc", save_status)
    apo.sent.on("boss exposure flat", save_status)

    stages = configuration.get_goto_field_stages()
    assert await _run(apo, apo_macro, stages) is True
    assert status == [[False, True, True], [True, False, False]]

    sent = apo.sent
    order = [
        "mcp hgcd_on",
        "jaeger fvc loop",
        "mcp ne_on",
        "boss exposure arc",
        "boss exposure readout",
        "mcp ff_on",
        "boss exposure flat",
        "cherno acquire",
    ]
    indices = [_index(sent, prefix) for prefix in order]
    assert indices == sorted(indices)
    assert sent.count("mcp hgcd_on") == 1
    assert not any(st[0] for st in lamps.list_status().values())
    assert configuration.goto_complete


@pytest.mark.parametrize("partial", [True, False])
async def test_rm_field_lamps_do_not_turn_off(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro, partial: bool
):
    """The flat is not taken if any of the arc lamps is still on."""

    apo.configuration.is_rm_field = True

    def turn_off():
        apo.set_lamp("HgCd", False, on=True)
        if partial:
            apo.set("mcp", "HgCdLamp", 0, 0, 1, 0)

    apo.sent.on("mcp hgcd_off", turn_off)

    assert await _run(apo, apo_macro, ["boss_arcs", "boss_flat", "guide"]) is False

    assert "boss exposure flat" not in " ".join(apo.sent)
    assert "mcp ff_on" not in apo.sent
    assert "cherno guide" not in " ".join(apo.sent)


async def test_flat_after_arcs_cancels_warmup(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo.configuration.is_rm_field = True
    apo_macro.reset(apo.command, ["boss_arcs", "boss_flat"])

    task = asyncio.create_task(asyncio.Event().wait())
    apo_macro._lamps_task = task
    await apo_macro.boss_flat()

    assert task.cancelled()
    assert "mcp ff_on" in apo.sent


async def test_flat_after_arcs_bypassed(
    apo: SimulatedAPO, apo_macro: GotoFieldAPOMacro
):
    apo.configuration.is_rm_field = True
    apo.actor.helpers.bypasses.add("lamps")
    apo.set_lamp("HgCd", True)

    apo_macro.reset(apo.command, ["boss_arcs", "boss_flat"])
    await apo_macro._finish_arcs()


async def test_flat_after_arcs_lco(lco: SimulatedLCO, lco_macro: GotoFieldLCOMacro):
    """If the order is forced the flat also waits for the readout."""

    lco_macro.reset(lco.command, ["boss_arcs", "boss_flat"], force=True)
    assert await lco_macro.run() is True

    assert [cmd.split()[0] for cmd in lco.sent.to("yao")] == ["expose", "read"] * 2
