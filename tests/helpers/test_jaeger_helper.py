#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-25
# @Filename: test_jaeger_helper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING

import pytest

from clu.tools import CaseInsensitiveDict

from hal.exceptions import HALError
from hal.helpers.jaeger import Configuration

from ..simulation import add_offset_keyword


if TYPE_CHECKING:
    from unittest.mock import MagicMock

    from typing import Any

    from hal.helpers.jaeger import JaegerHelper

    from ..simulation import SimulatedAPO, SimulatedLCO, SimulatedObservatory


@pytest.fixture
def jaeger(apo: SimulatedAPO):
    yield apo.actor.helpers.jaeger


async def _load(simulation: SimulatedObservatory, *args: Any, **kwargs: Any):
    """Loads a configuration."""

    values = simulation.configuration_loaded(*args, **kwargs)
    simulation.set("jaeger", "configuration_loaded", *values)
    await simulation.clock.settle()


async def _preload(
    simulation: SimulatedObservatory,
    design_id: int,
    cloned: bool = False,
    offset: bool | None = None,
):
    """Preloads a design. If ``offset=None`` jaeger does not output the keyword."""

    simulation.set("jaeger", "preloaded_is_cloned", cloned)
    if offset is not None:
        simulation.set("jaeger", "preloaded_is_offset", offset)
    simulation.set("jaeger", "design_preloaded", design_id)
    await simulation.clock.settle()


async def test_configuration(apo: SimulatedAPO, mock_targetdb: MagicMock):
    configuration = Configuration(apo.actor, 1, loaded=True)

    assert configuration.field_id == 12345
    assert configuration.design_mode == "dark_time"
    assert not configuration.is_rm_field


async def test_configuration_no_design(apo: SimulatedAPO, mock_targetdb: MagicMock):
    mock_targetdb.reset_mock()
    configuration = Configuration(apo.actor, -999, loaded=True)

    assert configuration.field_id is None
    mock_targetdb.Design.get_by_id.assert_not_called()


@pytest.mark.parametrize(
    "design_mode,is_rm_field",
    [("dark_rm", True), ("dark_monit_eng", True), ("dark_time", False)],
)
async def test_configuration_rm(
    apo: SimulatedAPO, mock_targetdb: MagicMock, design_mode: str, is_rm_field: bool
):
    select = mock_targetdb.Design.select.return_value.where.return_value
    select.scalar.return_value = design_mode

    assert Configuration(apo.actor, 1, loaded=True).is_rm_field is is_rm_field


async def test_configuration_database_errors(
    apo: SimulatedAPO, mock_targetdb: MagicMock
):
    select = mock_targetdb.Design.select.return_value.where.return_value

    select.scalar.return_value = None
    Configuration(apo.actor, 1, loaded=True)
    assert "Cannot find design_mode_label" in apo.messages("error")[-1]

    select.scalar.side_effect = RuntimeError("bad query")
    Configuration(apo.actor, 1, loaded=True)
    assert "Failed determining RM/AQMES: bad query" in apo.messages("error")[-1]

    mock_targetdb.Design.get_by_id.side_effect = RuntimeError("no field")
    Configuration(apo.actor, 1, loaded=True)
    assert "Failed getting field_id: no field" in apo.messages("error")[-1]


@pytest.mark.parametrize("reconnects", [True, False])
async def test_configuration_reconnects(
    apo: SimulatedAPO, mock_targetdb: MagicMock, reconnects: bool
):
    mock_targetdb.database.connected = False
    mock_targetdb.database.connect.return_value = reconnects

    configuration = Configuration(apo.actor, 1, loaded=True)

    assert configuration.field_id == (12345 if reconnects else None)
    assert "Reconnecting" in apo.messages("error")[0]
    assert len(apo.messages("error")) == (1 if reconnects else 2)


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({"cloned": True}, "cloned_stages"),
        ({"new_field": False}, "repeat_field_stages"),
        ({}, "new_field_stages"),
    ],
)
async def test_get_goto_field_stages(
    observatory: SimulatedObservatory, kwargs: dict[str, Any], expected: str
):
    actor = observatory.actor
    auto_mode = actor.config["macros"]["goto_field"]["auto_mode"]

    configuration = Configuration(actor, 1, loaded=True, **kwargs)
    stages = configuration.get_goto_field_stages()
    assert stages == auto_mode[expected][actor.observatory]

    # Modifying the stages must not change the configuration.
    stages.append("boss_hartmann")
    assert "boss_hartmann" not in configuration.get_goto_field_stages()


async def test_get_goto_field_stages_rm(observatory: SimulatedObservatory):
    actor = observatory.actor
    configuration = Configuration(actor, 1, loaded=True)
    configuration.is_rm_field = True

    assert "boss_flat" in configuration.get_goto_field_stages()


async def test_configuration_loaded(apo: SimulatedAPO, jaeger: JaegerHelper):
    await _load(apo, 2, 100, 5)

    assert apo.configuration.configuration_id == 2
    assert apo.configuration.design_id == 100
    assert apo.configuration.field_id == 5
    assert apo.configuration.loaded
    assert apo.configuration.new_field
    assert apo.messages("text")[-1] == (
        '"New configuration: design_id=100, field_id=5."'
    )


@pytest.mark.parametrize("goto_complete", [True, False])
async def test_configuration_loaded_repeat_field(
    apo: SimulatedAPO, jaeger: JaegerHelper, goto_complete: bool
):
    await _load(apo, 2, 100, 5)
    apo.configuration.goto_complete = goto_complete

    await _load(apo, 3, 101, 5)

    assert apo.configuration.new_field is not goto_complete
    assert jaeger._previous[-1].configuration_id == 2


async def test_preload_and_load(apo: SimulatedAPO, jaeger: JaegerHelper):
    await _preload(apo, 200, cloned=False)

    preloaded = jaeger.preloaded
    assert preloaded is not None
    assert preloaded.design_id == 200
    assert preloaded.preloaded
    assert not preloaded.cloned

    await _load(apo, 10, 200, 12345, cloned=True)
    assert jaeger.preloaded is None
    assert jaeger.configuration is preloaded
    assert preloaded.loaded
    assert not preloaded.preloaded
    assert preloaded.cloned
    assert preloaded.configuration_id == 10


@pytest.mark.parametrize("offset", [True, False, None])
async def test_preload_offset(
    apo: SimulatedAPO, jaeger: JaegerHelper, offset: bool | None
):
    """The flag is kept when the design is loaded, but not for the next one."""

    add_offset_keyword(apo.actor)

    await _preload(apo, 200, offset=offset)
    assert jaeger.preloaded is not None
    assert jaeger.preloaded.offset is bool(offset)

    await _load(apo, 10, 200, 12345)
    assert apo.configuration.design_id == 200
    assert apo.configuration.offset is bool(offset)

    # Loaded without preloading it.
    await _load(apo, 11, 201, 12345)
    assert apo.configuration.offset is False


async def test_preload_offset_no_keyword(
    apo: SimulatedAPO, jaeger: JaegerHelper, monkeypatch: pytest.MonkeyPatch
):
    """The version of actorkeys does not define the keyword."""

    # Create a new model, since CLU models do not support deleting keywords.
    keys = {k: v for k, v in jaeger.model.items() if k != "preloaded_is_offset"}
    monkeypatch.setattr(jaeger, "model", CaseInsensitiveDict(keys))
    assert "preloaded_is_offset" not in jaeger.model

    await _preload(apo, 200)
    assert jaeger.preloaded is not None
    assert jaeger.preloaded.offset is False


@pytest.mark.parametrize("goto_complete", [True, False])
async def test_goto_field_stages_offset(
    observatory: SimulatedObservatory, goto_complete: bool
):
    """An offset design uses the same stages as any other design."""

    add_offset_keyword(observatory.actor)
    observatory.configuration.goto_complete = goto_complete

    await _preload(observatory, 200, offset=True)
    await _load(observatory, 10, 200, 12345)
    assert observatory.configuration.offset

    auto_mode = observatory.actor.config["macros"]["goto_field"]["auto_mode"]
    expected = "repeat_field_stages" if goto_complete else "new_field_stages"

    stages = observatory.configuration.get_goto_field_stages()
    assert stages == auto_mode[expected][observatory.actor.observatory]
    assert "reconfigure" in stages and "fvc" in stages


async def test_preload_cleared(apo: SimulatedAPO, jaeger: JaegerHelper):
    await _preload(apo, 200)
    await _preload(apo, -999)

    assert jaeger.preloaded is None


@pytest.mark.parametrize(
    "field_ids,is_repeat",
    [((1, 2), False), ((1, 1), True), ((None, None), False), ((1, None), False)],
)
async def test_preloaded_unknown_field(
    lco: SimulatedLCO,
    mock_targetdb: MagicMock,
    field_ids: tuple[int | None, int | None],
    is_repeat: bool,
):
    """If the database fails uses the field reported by jaeger.

    At LCO the telescope is not slewed for repeat fields.

    """

    mock_targetdb.Design.get_by_id.side_effect = RuntimeError("no database")

    for design_id, field_id in zip([200, 201], field_ids, strict=True):
        await _preload(lco, design_id)
        await _load(lco, design_id, design_id, field_id)
        lco.configuration.goto_complete = True

    assert lco.configuration.design_id == 201
    assert lco.configuration.field_id == field_ids[1]
    assert lco.configuration.new_field is not is_repeat

    slews = "slew" in lco.configuration.get_goto_field_stages()
    assert slews is not is_repeat


async def test_is_folded(apo: SimulatedAPO, jaeger: JaegerHelper):
    assert await jaeger.is_folded(apo.command) is True

    apo.sent.reply("jaeger unwind --status", folded=[False])
    assert await jaeger.is_folded(apo.command) is False


async def test_is_folded_bypassed(apo: SimulatedAPO, jaeger: JaegerHelper):
    # This is what _send_command() returns if the helper is bypassed.
    apo.sent.reply("jaeger unwind --status")

    with pytest.raises(HALError, match="Cannot determine if the FPS is folded"):
        await jaeger.is_folded(apo.command)


@pytest.mark.parametrize(
    "method,kwargs,expected",
    [
        ("unwind", {}, "unwind"),
        ("load_from_queue", {}, "configuration load --extra-epoch-delay 0.0"),
        (
            "load_from_queue",
            {"preload": True, "extra_epoch_delay": 60.0},
            "configuration preload --extra-epoch-delay 60.0",
        ),
    ],
)
async def test_commands(
    apo: SimulatedAPO,
    jaeger: JaegerHelper,
    method: str,
    kwargs: dict[str, Any],
    expected: str,
):
    assert await getattr(jaeger, method)(apo.command, **kwargs) is True
    assert apo.sent == [f"jaeger {expected}"]

    apo.sent.fail("jaeger")
    apo.sent.fail(f"jaeger {expected}")
    assert await getattr(jaeger, method)(apo.command, **kwargs) is False
    assert "Failed" in apo.messages("error")[-1]


async def test_load_from_queue_negative_delay(apo: SimulatedAPO, jaeger: JaegerHelper):
    await jaeger.load_from_queue(apo.command, extra_epoch_delay=-10)
    assert apo.sent == ["jaeger configuration load --extra-epoch-delay 0"]


async def test_from_preloaded(apo: SimulatedAPO, jaeger: JaegerHelper):
    await jaeger.from_preloaded(apo.command)

    assert apo.sent == ["jaeger configuration load --from-preloaded"]
    assert "No active preloaded design" in apo.messages("error")[-1]

    apo.sent.fail("jaeger configuration load")
    with pytest.raises(HALError):
        await jaeger.from_preloaded(apo.command)


async def test_was_folded(apo: SimulatedAPO, jaeger: JaegerHelper):
    assert not await jaeger.was_folded(apo.command)
    assert await jaeger.wait_folded()

    jaeger.start_folding(apo.command)
    assert await jaeger.was_folded(apo.command)

    jaeger.actor.helpers.bypasses.add("jaeger")
    assert not await jaeger.was_folded(apo.command)
    jaeger.actor.helpers.bypasses.clear()

    # The robots are reconfigured without using goto-field.
    apo.sent.reply("jaeger unwind --status", folded=[False])
    assert not await jaeger.was_folded(apo.command)


async def test_was_folded_fails(apo: SimulatedAPO, jaeger: JaegerHelper):
    """If folding failed the robots are not at the positions of the design."""

    apo.sent.fail("jaeger configuration reverse")
    apo.sent.reply("jaeger unwind --status", folded=[False])

    jaeger.start_folding(apo.command)
    assert await jaeger.was_folded(apo.command)
    assert any("Failed folding" in error for error in apo.messages("error"))


async def test_wait_folded_cancelled(apo: SimulatedAPO, jaeger: JaegerHelper):
    """Cancelling who is waiting does not stop tracking the robots."""

    event = apo.sent.block("jaeger configuration reverse")
    jaeger.start_folding(apo.command)

    task = asyncio.create_task(jaeger.wait_folded())
    await apo.clock.settle()
    task.cancel()
    await apo.clock.settle()
    assert task.cancelled()

    event.set()
    assert await jaeger.wait_folded()


async def test_goto_field_stages_folded(apo: SimulatedAPO):
    apo.configuration.cloned = True
    assert apo.configuration.get_goto_field_stages() == []
    assert "reconfigure" in apo.configuration.get_goto_field_stages(folded=True)
