"""Calibration profiles: other rates over the same effort model.

The estimator ships one deliberately conservative default
calibration. A profile re-prices the same components for a specific
kind of organization: it scales the code-volume component to the
team's real porting rate, scales the baseline for the organization's
ceremony, and replaces the testing factor range. Everything else,
including the finding remediation math, stays what `pgrecon estimate`
computed, up to rounding, and the assumptions name the profile and its
rates.
"""

from dataclasses import dataclass, replace

from pgrecon.effort import (
    PLSQL_LINES_PER_DAY,
    TESTING_EXPECTED,
    TESTING_HIGH,
    TESTING_LOW,
    Component,
    Estimate,
)


@dataclass(frozen=True)
class Profile:
    name: str
    description: str
    lines_per_day: float
    baseline_scale: float
    testing_low: float
    testing_expected: float
    testing_high: float


PROFILES: dict[str, Profile] = {
    "default": Profile(
        name="default",
        description="pgrecon's conservative defaults, unchanged",
        lines_per_day=PLSQL_LINES_PER_DAY,
        baseline_scale=1.0,
        testing_low=TESTING_LOW,
        testing_expected=TESTING_EXPECTED,
        testing_high=TESTING_HIGH,
    ),
    "enterprise": Profile(
        name="enterprise",
        description=(
            "regulated or process-heavy organizations: slower porting"
            " with change control, heavier environments, testing that"
            " rivals development"
        ),
        lines_per_day=120.0,
        baseline_scale=1.4,
        testing_low=1.5,
        testing_expected=1.9,
        testing_high=2.6,
    ),
    "nimble": Profile(
        name="nimble",
        description=(
            "small empowered teams with direct database access, strong"
            " tests already in place, and short decision paths"
        ),
        lines_per_day=260.0,
        baseline_scale=0.8,
        testing_low=1.2,
        testing_expected=1.4,
        testing_high=1.8,
    ),
}


def apply_profile(estimate: Estimate, profile: Profile) -> Estimate:
    """Re-price an estimate under a profile, preserving its shape."""
    components: list[Component] = []
    for component in estimate.components:
        days = component.person_days
        if component.label == "PL/SQL porting by volume":
            days = days * (PLSQL_LINES_PER_DAY / profile.lines_per_day)
        elif component.label == "baseline and environment":
            days = days * profile.baseline_scale
        components.append(Component(component.label, round(days, 1)))
    development = round(sum(c.person_days for c in components), 1)
    assumptions = (
        f"calibration profile '{profile.name}': {profile.description}",
        f"stored code ports at {profile.lines_per_day:.0f} lines per"
        " person-day including unit tests",
        "repeated findings of one rule cost a severity-dependent fraction"
        " of the first fix",
        f"testing and stabilization runs {profile.testing_low:.1f}x to"
        f" {profile.testing_high:.1f}x development,"
        f" {profile.testing_expected:.1f}x expected",
        "static estimate from schema facts alone: workload, data quality,"
        " and application coupling are not visible here",
    )
    baseline_note = (
        ()
        if profile.baseline_scale == 1.0
        else (
            f"baseline scaled {profile.baseline_scale:.1f}x for the"
            " organization's environment ceremony",
        )
    )
    return replace(
        estimate,
        components=tuple(components),
        development=development,
        low=round(development * profile.testing_low, 1),
        expected=round(development * profile.testing_expected, 1),
        high=round(development * profile.testing_high, 1),
        assumptions=assumptions + baseline_note,
    )
