"""Pure START/END pairing and deterministic boundary computation.

No filesystem, Qt or store access lives in this module: the segmentation
service fixes every input snapshot first, then calls these functions.  The
boundary policy implements plan section 7.3 — START included, END excluded,
both snapped forward ("lower bound") to the next frame start on the target
source timeline — so adjacent sections share one boundary frame without
double-counting it, and the END never gains an extra frame the way a
``searchsorted(right)-1`` gaze-point mapping would.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field

from headgaze_v01.application.marker_models import (
    MarkerBoundaryPolicy,
    MarkerDiagnostic,
    MarkerPairRule,
    MarkerRuleSetRevision,
    SegmentationCandidate,
)


ALGORITHM_VERSION = "marker-pairing-v1"


@dataclass(frozen=True)
class PositionedMarker:
    """A marker with a resolved position on the target source timeline."""

    marker_id: str
    marker_code: str
    order_index: int  # original stable row order
    time_us: int | None  # source-relative, raw measured value
    frame_idx: int | None  # decoder-local 0-based
    pair_key: str = ""
    raw_time_us: int | None = None  # pre-alignment raw value (residuals)


@dataclass(frozen=True)
class PairingResult:
    candidates: tuple[SegmentationCandidate, ...] = ()
    diagnostics: tuple[MarkerDiagnostic, ...] = ()
    blocked: bool = False  # True when errors prevent submission


@dataclass
class _PairingState:
    candidates: list[SegmentationCandidate] = field(default_factory=list)
    diagnostics: list[MarkerDiagnostic] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    counter: int = 0

    def next_candidate_id(self) -> str:
        self.counter += 1
        return f"cand_{self.counter:04d}"


def _time_sort_key(marker: PositionedMarker) -> tuple[int, int, int]:
    """Order by position, then original row order (plan 7.2 step 3)."""

    position = (
        marker.time_us
        if marker.time_us is not None
        else marker.frame_idx
    )
    position = int(position) if position is not None else 0
    return (position, marker.order_index, 0)


def pair_markers(
    markers: tuple[PositionedMarker, ...],
    rule_set: MarkerRuleSetRevision,
) -> PairingResult:
    """Deterministic sequential START/END pairing (plan 7.2 / 7.5).

    - IGNORE codes never pair; unknown codes become warnings that must be
      mapped or explicitly ignored before submission.
    - Shared END closes the single open interval; several open candidates
      are an ambiguity error, never a rule-order pick.
    - ``pair_key`` must match on both ends; nested/interleaved trials are
      not guessed with a FIFO.
    - Unpaired START/END and zero-length pairs block submission.
    """

    if rule_set.pairing_mode.value != "START_END":
        return PairingResult(
            (),
            (MarkerDiagnostic(severity="error", code="MARKER_PAIRING_MODE_UNSUPPORTED",
                              message=f"Pairing mode '{rule_set.pairing_mode}' is not supported in this version."),),
            True,
        )
    if rule_set.boundary_policy != MarkerBoundaryPolicy.LOWER_BOUND_NEXT_FRAME_START:
        return PairingResult(
            (),
            (MarkerDiagnostic(severity="error", code="MARKER_BOUNDARY_POLICY_UNSUPPORTED",
                              message=f"Boundary policy '{rule_set.boundary_policy}' is not supported in this version."),),
            True,
        )
    if not rule_set.rules:
        return PairingResult(
            (),
            (MarkerDiagnostic(severity="error", code="MARKER_RULES_EMPTY",
                              message="No START/END pairing rule has been configured."),),
            True,
        )

    state = _PairingState()
    known_codes: dict[str, MarkerPairRule] = {}
    start_codes: dict[str, list[MarkerPairRule]] = {}
    end_codes: dict[str, list[MarkerPairRule]] = {}
    ignore_codes = {code.casefold() for code in rule_set.ignore_codes}
    for rule in rule_set.rules:
        known_codes.setdefault(rule.start_code.casefold(), rule)
        known_codes.setdefault(rule.end_code.casefold(), rule)
        start_codes.setdefault(rule.start_code.casefold(), []).append(rule)
        end_codes.setdefault(rule.end_code.casefold(), []).append(rule)

    ordered = sorted(markers, key=_time_sort_key)
    seen_codes: set[str] = set()
    open_by_group: dict[str, list[tuple[PositionedMarker, MarkerPairRule]]] = {}

    for marker in ordered:
        code = marker.marker_code.casefold()
        seen_codes.add(code)
        if code in ignore_codes:
            continue
        if code not in known_codes:
            state.diagnostics.append(
                MarkerDiagnostic(
                    severity="warning",
                    code="MARKER_CODE_UNKNOWN",
                    message=f"Marker code '{marker.marker_code}' has no rule; map it or add it to IGNORE.",
                    marker_id=marker.marker_id,
                )
            )
            continue
        if code in start_codes:
            group = _group_for_start(start_codes[code], rule_set)
            open_list = open_by_group.setdefault(group, [])
            if open_list:
                state.diagnostics.append(
                    MarkerDiagnostic(
                        severity="error",
                        code="MARKER_PAIRING_AMBIGUOUS",
                        message=(
                            f"START '{marker.marker_code}' arrived while "
                            f"{len(open_list)} interval(s) are already open in group '{group}'."
                        ),
                        marker_id=marker.marker_id,
                    )
                )
                state.errors.append("MARKER_PAIRING_AMBIGUOUS")
                continue
            open_list.append((marker, start_codes[code][0]))
            continue
        if code in end_codes:
            rule = end_codes[code][0]
            group = rule.pair_group or "default"
            open_list = open_by_group.get(group) or []
            if not open_list:
                state.diagnostics.append(
                    MarkerDiagnostic(
                        severity="error",
                        code="MARKER_END_WITHOUT_START",
                        message=f"END '{marker.marker_code}' has no open START.",
                        marker_id=marker.marker_id,
                    )
                )
                state.errors.append("MARKER_END_WITHOUT_START")
                continue
            if len(open_list) > 1:
                state.diagnostics.append(
                    MarkerDiagnostic(
                        severity="error",
                        code="MARKER_PAIRING_AMBIGUOUS",
                        message=f"END '{marker.marker_code}' matches {len(open_list)} open intervals; the pair is ambiguous.",
                        marker_id=marker.marker_id,
                    )
                )
                state.errors.append("MARKER_PAIRING_AMBIGUOUS")
                continue
            start_marker, open_rule = open_list.pop()
            if rule.pair_group != (open_rule.pair_group or "default"):
                state.diagnostics.append(
                    MarkerDiagnostic(
                        severity="error",
                        code="MARKER_END_CODE_MISMATCH",
                        message=f"END '{marker.marker_code}' does not close START '{open_rule.start_code}'.",
                        marker_id=marker.marker_id,
                    )
                )
                state.errors.append("MARKER_END_CODE_MISMATCH")
                continue
            if marker.pair_key and start_marker.pair_key and marker.pair_key != start_marker.pair_key:
                state.diagnostics.append(
                    MarkerDiagnostic(
                        severity="error",
                        code="MARKER_PAIR_KEY_MISMATCH",
                        message=(
                            f"pair_key mismatch: START '{start_marker.pair_key}' vs END '{marker.pair_key}'."
                        ),
                        marker_id=marker.marker_id,
                    )
                )
                state.errors.append("MARKER_PAIR_KEY_MISMATCH")
                continue
            candidate = _candidate_from_pair(state, start_marker, marker, open_rule)
            if candidate is not None:
                state.candidates.append(candidate)

    for group, open_list in sorted(open_by_group.items()):
        for start_marker, _rule in open_list:
            state.diagnostics.append(
                MarkerDiagnostic(
                    severity="error",
                    code="MARKER_START_WITHOUT_END",
                    message=f"START '{start_marker.marker_code}' has no matching END.",
                    marker_id=start_marker.marker_id,
                )
            )
            state.errors.append("MARKER_START_WITHOUT_END")

    blocked = bool(state.errors)
    return PairingResult(tuple(state.candidates), tuple(state.diagnostics), blocked)


def _group_for_start(rules: list[MarkerPairRule], rule_set: MarkerRuleSetRevision) -> str:
    return rules[0].pair_group or "default"


def _candidate_from_pair(
    state: _PairingState,
    start_marker: PositionedMarker,
    end_marker: PositionedMarker,
    rule: MarkerPairRule,
) -> SegmentationCandidate | None:
    if start_marker.frame_idx is None or end_marker.frame_idx is None:
        state.diagnostics.append(
            MarkerDiagnostic(
                severity="error",
                code="MARKER_POSITION_UNRESOLVED",
                message="Pair boundaries have no resolved frame position on the target source.",
                marker_id=start_marker.marker_id,
            )
        )
        state.errors.append("MARKER_POSITION_UNRESOLVED")
        return None
    start_frame = int(start_marker.frame_idx)
    end_boundary = int(end_marker.frame_idx)
    if end_boundary <= start_frame:
        state.diagnostics.append(
            MarkerDiagnostic(
                severity="error",
                code="MARKER_ZERO_LENGTH_PAIR",
                message=(
                    f"Pair {start_marker.marker_code}/{end_marker.marker_code} "
                    "does not contain a single whole frame."
                ),
                marker_id=start_marker.marker_id,
            )
        )
        state.errors.append("MARKER_ZERO_LENGTH_PAIR")
        return None
    warnings: list[str] = []
    if start_marker.time_us is None and end_marker.time_us is None:
        warnings.append("frame_only_markers")
    return SegmentationCandidate(
        candidate_id=state.next_candidate_id(),
        rule_id=rule.rule_id,
        factor_id=rule.factor_id,
        level_id=rule.level_id,
        start_marker_id=start_marker.marker_id,
        end_marker_id=end_marker.marker_id,
        start_frame_idx=start_frame,
        end_frame_idx=end_boundary - 1,
        start_time_us=start_marker.time_us,
        end_time_exclusive_us=end_marker.time_us,
        warnings=tuple(warnings),
    )


class FrameBoundaryIndex:
    """Frame-start timeline with an explicit last-frame exclusive boundary.

    ``times_us`` holds ``T[0…N-1]`` (frame start times); ``end_boundary_us``
    holds ``T[N]`` so an END marker after the last frame start still closes
    exactly at the end of the final frame.
    """

    __slots__ = ("end_boundary_us", "times_us")

    def __init__(self, times_us: list[int], end_boundary_us: int | None) -> None:
        if times_us and any(times_us[index] > times_us[index + 1] for index in range(len(times_us) - 1)):
            raise ValueError("frame start times must be non-decreasing")
        self.times_us = list(times_us)
        self.end_boundary_us = end_boundary_us

    def lower_bound_frame(self, time_us: int) -> int | None:
        """First frame whose start is at or after ``time_us`` (plan 7.3)."""

        if not self.times_us:
            return None
        index = bisect_left(self.times_us, int(time_us))
        if index >= len(self.times_us):
            # Later than every frame start: only the explicit end boundary
            # can still close an interval there.
            if self.end_boundary_us is not None and int(time_us) <= self.end_boundary_us:
                return len(self.times_us)
            return None
        return index

    def frame_start_us(self, frame_index: int) -> int | None:
        if 0 <= int(frame_index) < len(self.times_us):
            return self.times_us[int(frame_index)]
        return None

    def boundary_us(self, boundary_index: int) -> int | None:
        """Start time of frame ``boundary_index``, or the end boundary for N."""

        if 0 <= int(boundary_index) < len(self.times_us):
            return self.times_us[int(boundary_index)]
        if int(boundary_index) == len(self.times_us):
            return self.end_boundary_us
        return None


