"""Typed contracts for evening departure time estimation and daylight-window feasibility filtering."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from trail_hiking_rank.storm_closure_decay.contracts import DecayedScoredRoute


# Feasibility outcomes attached to each candidate during evening departure planning.
DAYLIGHT_FEASIBLE = "DAYLIGHT_FEASIBLE"
DAYLIGHT_INFEASIBLE = "EXCEEDS_DAYLIGHT_WINDOW"
DAYLIGHT_NOT_EVALUATED = "DAYLIGHT_FILTER_INACTIVE"


@dataclass(frozen=True)
class DaylightFeasibleRoute:
    """Surviving route annotated with estimated hiking duration and remaining daylight slack."""

    decayed_route: DecayedScoredRoute
    estimated_hours: float
    available_daylight_hours: float
    daylight_slack_hours: float
    feasibility_state: str = DAYLIGHT_FEASIBLE

    def to_dict(self) -> dict[str, Any]:
        """Serialize daylight-feasible route into a JSON-safe dictionary."""
        base = self.decayed_route.to_dict()
        base.update(
            {
                "estimated_hours": round(self.estimated_hours, 4),
                "available_daylight_hours": round(self.available_daylight_hours, 4),
                "daylight_slack_hours": round(self.daylight_slack_hours, 4),
                "feasibility_state": self.feasibility_state,
            }
        )
        return base


@dataclass(frozen=True)
class DaylightEliminationRecord:
    """Audit record for a trail removed because it cannot be finished before sunset."""

    trail_id: str
    name: str
    region: str
    estimated_hours: float
    available_daylight_hours: float
    action: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize daylight elimination record into a JSON-safe dictionary."""
        return {
            "trail_id": self.trail_id,
            "name": self.name,
            "region": self.region,
            "estimated_hours": round(self.estimated_hours, 4),
            "available_daylight_hours": round(self.available_daylight_hours, 4),
            "action": self.action,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class DaylightWindowBatch:
    """Result of daylight feasibility filtering with full removal audit trace."""

    active: bool
    reference_time: str
    departure_time: str
    sunset_time: str
    evening_departure_hour: float
    fitness_level: str
    survivors: tuple[DaylightFeasibleRoute, ...]
    eliminated: tuple[DaylightEliminationRecord, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize daylight window batch into a JSON-safe dictionary."""
        return {
            "active": self.active,
            "reference_time": self.reference_time,
            "departure_time": self.departure_time,
            "sunset_time": self.sunset_time,
            "evening_departure_hour": self.evening_departure_hour,
            "fitness_level": self.fitness_level,
            "survivor_count": len(self.survivors),
            "eliminated_count": len(self.eliminated),
            "survivors": [item.to_dict() for item in self.survivors],
            "eliminated": [item.to_dict() for item in self.eliminated],
        }
