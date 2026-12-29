# Copyright 2026 Qilimanjaro Quantum Tech
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Qblox-specific Operation classes.

Each class is a concrete [`Operation`][qprogram.operations.Operation] subclass that lives in the QProgram
AST. They are the data nodes: typed attributes plus the capability tokens they require, serialized
to and from ``.qp`` by the vendor registry.

They span both kinds of vendor operation. [`Acquire`][qprogram_qblox.Acquire],
[`SetMarkers`][qprogram_qblox.SetMarkers], [`SetTrigger`][qprogram_qblox.SetTrigger],
[`WaitTrigger`][qprogram_qblox.WaitTrigger] and [`SetPhaseDelta`][qprogram_qblox.SetPhaseDelta] each map to one
sequencer instruction;
[`Scope`][qprogram_qblox.Scope], [`SetAcquisitionThreshold`][qprogram_qblox.SetAcquisitionThreshold] and
[`SetAcquisitionRotation`][qprogram_qblox.SetAcquisitionRotation] map to no sequencer instruction at all and are
realized as slow-control parameter writes. The AST draws no distinction between the two, and neither does the ``.qp``
format.

A class declares `BUS_ATTRS` and
`WAVEFORM_ATTRS` only where its data shape differs from the
``Operation`` defaults. The base class's introspection methods (``variables``, ``buses``,
``waveforms``, ``walk``) read those declarations, so no subclass here overrides them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from qprogram.errors import ValidationError
from qprogram.operations.operation import MeasurementField, MeasurementOperation, Operation, normalize_fields

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qprogram.result import MeasurementHandle
    from qprogram.variable import Expression
    from qprogram.waveforms.waveform import IQWaveform


class Acquire(MeasurementOperation):
    """An acquisition on a readout bus, with no readout pulse of its own.

    Where core ``measure`` plays a readout pulse and integrates the response, ``acquire`` only
    integrates, which is what a program wants when the pulse is driven separately. It is a
    [`MeasurementOperation`][qprogram.operations.operation.MeasurementOperation] like ``measure``, so it takes part
    in the program's per-bus measurement-name counter: an ``acquire`` after a ``measure`` on the same
    qubit picks up the next free name on that qubit.

    Args:
        bus (str): Readout bus to acquire on.
        weights (IQWaveform | str): Integration weights, either a concrete
            [`IQWaveform`][qprogram.waveforms.IQWaveform] or a string alias resolved later by
            [`with_waveforms`][qprogram.QProgram.with_waveforms].
        handle (MeasurementHandle): The canonical [`MeasurementHandle`][qprogram.MeasurementHandle] for this
            acquisition. See [`Measure`][qprogram.operations.Measure] for what the runtime writes onto
            it and who reads it.
        fields (Iterable[MeasurementField]): Which measurement fields the platform produces, as an
            iterable of [`MeasurementField`][qprogram.MeasurementField] members. Default
            ``(MeasurementField.IQ,)``. See [`Measure`][qprogram.operations.Measure] for the full
            description. Stored canonically ordered and deduplicated by
            [`normalize_fields`][qprogram.operations.operation.normalize_fields]. ``qblox-default-v1``
            accepts `IQ` and `STATE`; `RAW` fails validation, and [`Scope`][qprogram_qblox.Scope]
            records the raw trace instead.

    Raises:
        ValidationError: If ``fields`` is a bare string, is not iterable, requests no field at all,
            or names a field that is not registered.
    """

    WAVEFORM_ATTRS: ClassVar[tuple[str, ...]] = ("weights",)

    def __init__(
        self,
        bus: str,
        weights: IQWaveform | str,
        handle: MeasurementHandle,
        fields: Iterable[MeasurementField] = (MeasurementField.IQ,),
    ) -> None:
        self.bus = bus
        self.weights = weights
        self.handle = handle
        self.fields: tuple[str, ...] = normalize_fields(fields)

    def required_capabilities(self) -> set[str]:
        """Return ``vendor.qblox.acquire`` plus the weights and requested-field tokens.

        ``waveform.iq`` is always required, since an acquisition integrates an IQ pair. String
        weights contribute ``waveform.alias``; concrete weights contribute the per-class token from
        [`qprogram.protocol.waveform_token`][] when their class is registered. The
        ``measure.fields.<name>`` tokens come from
        [`required_capabilities`][qprogram.operations.operation.MeasurementOperation.required_capabilities].
        """
        from qprogram.protocol import waveform_token  # ruff: ignore[import-outside-top-level]

        caps = super().required_capabilities() | {"vendor.qblox.acquire", "waveform.iq"}
        if isinstance(self.weights, str):
            caps.add("waveform.alias")
        else:
            tok = waveform_token(self.weights)
            if tok is not None:
                caps.add(tok)
        return caps


class Scope(MeasurementOperation):
    """A raw ADC trace recorded by the scope of the QRM that drives a readout bus.

    A QRM has one scope. It records the module's two inputs before any sequencer processing, so the
    trace is not NCO-demodulated, not weighted, and carries every tone on those inputs, including
    other readout buses multiplexed on the same module. It is triggered by the acquisitions on one
    sequencer, so this node is a setting for the whole run rather than a measurement of its own: the
    platform reads one trace back, with dims ``("time", "IQ")``, however many acquisitions triggered
    it.

    It is a [`MeasurementOperation`][qprogram.operations.operation.MeasurementOperation] so the trace is read
    through its handle (``result.get(scope, field="raw")``) or its name, and so its name shares the
    program's uniqueness check with every other measurement. `fields` is always ``("raw",)``.

    Args:
        bus (str): Readout bus whose acquisitions trigger the scope. Its QRM is the module scoped.
        handle (MeasurementHandle): The canonical [`MeasurementHandle`][qprogram.MeasurementHandle] the trace
            is stored under.
        averaging (bool): ``True`` adds every trigger into the scope buffer and divides by their
            count. ``False`` overwrites the buffer on each trigger, so the trace is the last one
            only. Applied to both input paths. Default ``True``.
        trigger_level (float | None): ``None`` triggers on the sequencer's acquisitions. A number in
            ``[-1, 1]`` triggers instead when the input crosses that level, on both input paths.
            Default ``None``.

    Raises:
        ValidationError: If ``trigger_level`` is not ``None`` or a number in ``[-1, 1]``.
    """

    def __init__(
        self,
        bus: str,
        handle: MeasurementHandle,
        averaging: bool = True,
        trigger_level: float | None = None,
    ) -> None:
        if trigger_level is not None and (
            isinstance(trigger_level, bool)
            or not isinstance(trigger_level, int | float)
            or not -1 <= trigger_level <= 1
        ):
            msg = f"trigger_level must be None or a number in [-1, 1], got {trigger_level!r}"
            raise ValidationError(msg)
        self.bus = bus
        self.handle = handle
        self.averaging = averaging
        self.trigger_level = trigger_level
        self.fields: tuple[str, ...] = normalize_fields((MeasurementField.RAW,))

    def required_capabilities(self) -> set[str]:
        """Return ``vendor.qblox.scope``, the operation's identity token.

        The ``measure.fields.raw`` token the inherited method would add is left out on purpose:
        ``qblox-default-v1`` does not list it, because a qblox measurement cannot return a raw
        trace of its own, and the scope is how a program asks for the module's trace instead.
        """
        return {"vendor.qblox.scope"}


class SetMarkers(Operation):
    """A new 4-bit marker output mask on a qblox sequencer.

    Args:
        bus (str): Bus whose marker outputs to drive.
        mask (str): Four characters of ``0`` and ``1``, one per marker line. ``"0001"`` enables
            marker 1.
    """

    def __init__(self, bus: str, mask: str) -> None:
        self.bus = bus
        self.mask = mask

    def required_capabilities(self) -> set[str]:
        """Return ``vendor.qblox.set_markers``, the operation's identity token."""
        return {"vendor.qblox.set_markers"}


class SetTrigger(Operation):
    """A trigger output configuration on a qblox sequencer.

    Args:
        bus (str): Bus whose trigger outputs to arm.
        duration (int): Trigger-active duration in nanoseconds.
        outputs (list[int] | int | None): Trigger output indices to arm, one index or a list of
            them. ``None`` leaves the selection to the platform.
        position (str): Point in the operation at which the trigger fires, either ``"start"`` or
            ``"end"``. Default ``"start"``.
    """

    def __init__(
        self,
        bus: str,
        duration: int,
        outputs: list[int] | int | None = None,
        position: str = "start",
    ) -> None:
        self.bus = bus
        self.duration = duration
        self.outputs = outputs
        self.position = position

    def required_capabilities(self) -> set[str]:
        """Return ``vendor.qblox.set_trigger``, the operation's identity token."""
        return {"vendor.qblox.set_trigger"}


class WaitTrigger(Operation):
    """A wait for an external trigger on a qblox sequencer.

    Args:
        bus (str): Bus whose sequencer waits.
        duration (int): Timeout in nanoseconds, after which the sequencer stops waiting.
        port (int | None): Trigger input port to listen on. ``None`` leaves the choice to the
            platform.
    """

    def __init__(self, bus: str, duration: int, port: int | None = None) -> None:
        self.bus = bus
        self.duration = duration
        self.port = port

    def required_capabilities(self) -> set[str]:
        """Return ``vendor.qblox.wait_trigger``, the operation's identity token."""
        return {"vendor.qblox.wait_trigger"}


class SetPhaseDelta(Operation):
    """A phase kick on a bus: a shift of the NCO phase relative to its current value.

    The relative counterpart of the core [`SetPhase`][qprogram.operations.SetPhase], which sets an absolute phase.
    Kicks add up: each one shifts the phase the previous ones left, including when several precede the same pulse. A
    later [`SetPhase`][qprogram.operations.SetPhase] leaves the accumulated kicks in place, and a
    [`ResetPhase`][qprogram.operations.ResetPhase] clears them.

    Args:
        bus (str): Bus whose oscillator phase to shift.
        phase (float | Expression): Phase shift in **radians**, positive or negative. Accepts an
            [`Expression`][qprogram.Expression] for sweeps. Values outside ``[0, 2π)`` are the platform's to
            normalize, not this node's: a swept phase has no literal value to check at build time.
    """

    def __init__(self, bus: str, phase: float | Expression) -> None:
        self.bus = bus
        self.phase = phase

    def required_capabilities(self) -> set[str]:
        """Return ``vendor.qblox.set_phase_delta`` plus the ``phase`` expression tokens."""
        from qprogram.protocol import expression_tokens  # ruff: ignore[import-outside-top-level]

        return {"vendor.qblox.set_phase_delta"} | expression_tokens(self.phase)


class SetAcquisitionThreshold(Operation):
    """A new qubit-state discrimination threshold on a readout bus.

    A **host-side-only** vendor operation: the qblox platform realizes it as a slow-control
    parameter write at execution time and emits no sequencer instruction. Vendor operations do not
    have to map onto sequencer instructions at all: an extension may expose any operation whose
    execution its platform knows how to interpret, be that a sequencer command, a parameter write,
    or a multi-step orchestration.

    Args:
        bus (str): Readout bus whose discrimination threshold to set.
        value (float | Expression): Threshold, in volts after integration. Accepts an
            [`Expression`][qprogram.Expression] for sweeps.
    """

    def __init__(self, bus: str, value: float | Expression) -> None:
        self.bus = bus
        self.value = value

    def required_capabilities(self) -> set[str]:
        """Return ``vendor.qblox.set_acquisition_threshold`` plus the ``value`` expression tokens."""
        from qprogram.protocol import expression_tokens  # ruff: ignore[import-outside-top-level]

        return {"vendor.qblox.set_acquisition_threshold"} | expression_tokens(self.value)


class SetAcquisitionRotation(Operation):
    """A new acquisition rotation angle on a readout bus.

    The other half of qblox's thresholded acquisition, and the sibling of
    [`SetAcquisitionThreshold`][qprogram_qblox.SetAcquisitionThreshold]: the integrated IQ point is rotated by this
    angle so that the ground and excited populations separate along a single axis, and only then compared against the
    threshold. Setting one without the other is legal, since they are independent parameters, but a calibrated
    discrimination usually writes both.

    Host-side-only like the threshold: a slow-control parameter write at execution time, not a
    sequencer instruction.

    Args:
        bus (str): Readout bus whose acquisition rotation to set.
        angle (float | Expression): Rotation angle in **radians**, the unit convention of the core
            phase operations ([`SetPhase`][qprogram.operations.SetPhase]). Accepts an
            [`Expression`][qprogram.Expression] for sweeps, which is the usual way to calibrate it. Values
            outside ``[0, 2π)`` are the platform's to normalize or reject, not this node's: a swept
            angle has no literal value to check at build time.
    """

    def __init__(self, bus: str, angle: float | Expression) -> None:
        self.bus = bus
        self.angle = angle

    def required_capabilities(self) -> set[str]:
        """Return ``vendor.qblox.set_acquisition_rotation`` plus the ``angle`` expression tokens."""
        from qprogram.protocol import expression_tokens  # ruff: ignore[import-outside-top-level]

        return {"vendor.qblox.set_acquisition_rotation"} | expression_tokens(self.angle)
