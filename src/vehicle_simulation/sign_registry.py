"""Stage 1 sign catalog backed by the training labels and the existing event schema."""

from dataclasses import dataclass
from pathlib import Path

from ..traffic_sign_demo.class_mapping import load_class_mapping
from ..traffic_sign_demo.simulation_events import DECISIONS, Decision
from ..traffic_sign_demo.vietnamese_labels import VIETNAMESE_CLASSES

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class TrafficSign:
    class_id: int
    model_name: str
    vietnamese_name: str
    asset: Path
    group: str
    decision: Decision
    response: str
    behavior: str


def _semantics(class_id: int, decision: Decision) -> tuple[str, str, str]:
    parameters = dict(decision.parameters)
    if "limit_kmh" in parameters:
        return "Speed limit", "set_limit", f"Apply {parameters['limit_kmh']} km/h cap on a signed approach"
    if class_id == 6:
        return "End of restriction", "end_matching_limit", "Clear an active 80 km/h cap"
    if class_id == 32:
        return "End of restriction", "end_limit", "Clear the speed cap; passing is outside this simulation"
    if class_id == 14:
        return "Stop and yield", "stop", "Stop at the signed line for 1.5 simulated seconds"
    if class_id == 13:
        return "Stop and yield", "needs_scenario", "Yield requires conflicting traffic"
    if class_id in (11, 12):
        return "Priority", "needs_scenario", "Right-of-way requires other traffic at a junction"
    if 18 <= class_id <= 31:
        return "Warning", "informational", "Display and record the warning"
    if class_id in (35, 38):
        return "Mandatory direction", "direction", "Use the existing straight or right branch at its marker"
    if 33 <= class_id <= 40:
        return "Mandatory direction", "needs_scenario", "Requires a junction or island designed for this sign"
    if class_id in (41, 42):
        return "End of restriction", "needs_scenario", "Requires passing traffic and a matching active restriction"
    return "Prohibition", "needs_scenario", "Requires alternative access, passing traffic, or vehicle mass"


def _sign(class_id: int, model_name: str) -> TrafficSign:
    decision = DECISIONS[class_id]
    group, response, behavior = _semantics(class_id, decision)
    return TrafficSign(class_id, model_name, VIETNAMESE_CLASSES[class_id],
                       Path("assets/traffic_signs") / f"{class_id}.png", group, decision, response, behavior)


SIGNS = {class_id: _sign(class_id, name) for class_id, name in
         load_class_mapping(PROJECT_ROOT / "models/model.py").items()}
SIGNS_BY_EVENT = {sign.decision.event_type: sign for sign in SIGNS.values()}

# Validated in the shipped virtual scenarios and their specific sign artwork.
# Having a controller implementation or a confirmed track is insufficient.
CONTROL_CLASS_IDS = frozenset({2, 5, 6, 14, 35, 38})


def control_rejection(class_id: int, event_type: str, expected_event: str | None) -> str | None:
    sign = SIGNS.get(class_id)
    if sign is None or sign.decision.event_type != event_type:
        return "class and event mapping disagree"
    if class_id not in CONTROL_CLASS_IDS:
        return "informational only · class is unvalidated for vehicle control"
    if expected_event is not None and event_type != expected_event:
        return "prediction does not match this road marker"
    return None
