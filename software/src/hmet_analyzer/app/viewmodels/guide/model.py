"""Data model for page onboarding tours (spotlight walkthroughs).

A tour is a page goal, one or more stages of steps, and an outro.  Text is
stored as untranslated source strings (``QT_TRANSLATE_NOOP("Guide", ...)``);
the guide controller translates them in the ``Guide`` context at display time.
"""

from __future__ import annotations

from dataclasses import dataclass

GUIDE_TR_CONTEXT = "Guide"


@dataclass(frozen=True)
class GuideStep:
    """One spotlight step.  ``anchor`` None shows a centred bubble without a cut-out."""

    anchor: str | None
    title: str
    body: str
    placement: str = "auto"  # auto | left | right | top | bottom
    # A picture shown under the text (GuideOverlay.qml draws it), e.g. "consent" for the
    # download consent window. "" for none.
    illustration: str = ""


@dataclass(frozen=True)
class GuideStage:
    title: str
    steps: tuple[GuideStep, ...]


@dataclass(frozen=True)
class FlatGuideStep:
    """A step with its stage resolved, in display order."""

    step: GuideStep
    stage_title: str
    stage_index: int  # -1 for the goal and outro steps
    stage_count: int


@dataclass(frozen=True)
class PageGuide:
    page_key: str
    version: int
    goal: GuideStep
    stages: tuple[GuideStage, ...]
    outro: GuideStep

    def flat_steps(self) -> tuple[FlatGuideStep, ...]:
        count = len(self.stages)
        flat: list[FlatGuideStep] = [FlatGuideStep(self.goal, "", -1, count)]
        for index, stage in enumerate(self.stages):
            flat.extend(FlatGuideStep(step, stage.title, index, count) for step in stage.steps)
        flat.append(FlatGuideStep(self.outro, "", -1, count))
        return tuple(flat)

    def anchor_keys(self) -> tuple[str, ...]:
        return tuple(s.step.anchor for s in self.flat_steps() if s.step.anchor)
