"""The JSON Schema of what crosses the API as the SDK's own JSON: the workcell, each controller's settings, the force
feedback, the protection limits, the Quest's and the keyboard's setups, and the compression settings. The SDK states
each; this places them among the OpenAPI document's components and gives the routes types that point at them, so the TS
client is generated from the Rust types rather than from a copy of them here."""

from typing import Annotated, Any

import anvil.apps
import anvil.control
import anvil.recorder
import anvil.workcell
from pydantic import WithJsonSchema

# Where OpenAPI keeps a schema a `$ref` names, and where the SDK's own point.
COMPONENTS = "#/components/schemas/"
SDK_DEFS = "#/$defs/"
# A schema the SDK reads differently from how it writes it is named apart, as FastAPI names its own models.
INPUT = "-Input"
# What a route's schema holds in place of a reference to one of the SDK's, which pydantic would try to resolve itself;
# `place` makes each a reference once FastAPI is done.
MARKER = "x-anvil-sdk-schema"


def _defs(written: bool) -> dict[str, Any]:
    """Every schema the SDK states, by name, each library's together."""
    defs: dict[str, Any] = {}
    for module in (anvil.workcell, anvil.control, anvil.apps, anvil.recorder):
        for name, schema in module.json_schema(written=written)["$defs"].items():
            if defs.setdefault(name, schema) != schema:
                message = f"two SDK libraries state a schema named {name} differently; rename one in the Rust"
                raise RuntimeError(message)
    return defs


def _pointed(schema: Any, inputs: set[str]) -> Any:  # noqa: ANN401  a JSON Schema is any JSON
    """`schema` with each reference pointing among the components, at the read one for a name in `inputs`."""
    if isinstance(schema, list):
        return [_pointed(schema=item, inputs=inputs) for item in schema]
    if not isinstance(schema, dict):
        return schema
    pointed = {key: _pointed(schema=value, inputs=inputs) for key, value in schema.items()}
    ref = pointed.get("$ref")
    if isinstance(ref, str) and ref.startswith(SDK_DEFS):
        name = ref.removeprefix(SDK_DEFS)
        pointed["$ref"] = COMPONENTS + name + (INPUT if name in inputs else "")
    return pointed


def _components() -> tuple[dict[str, Any], set[str]]:
    """Each schema as the SDK writes it under its own name, and as it reads it under `<name>-Input` where the two
    differ, a reference to one read differently included; and the names read differently."""
    written, read = _defs(written=True), _defs(written=False)
    inputs: set[str] = set()
    while True:
        differ = {
            name
            for name in read
            if _pointed(schema=read[name], inputs=inputs) != _pointed(schema=written[name], inputs=set())
        }
        if differ == inputs:
            break
        inputs = differ
    components = {name: _pointed(schema=schema, inputs=set()) for name, schema in written.items()}
    components |= {name + INPUT: _pointed(schema=read[name], inputs=inputs) for name in sorted(inputs)}
    return components, inputs


_COMPONENTS, _INPUTS = _components()


def _referenced(node: Any) -> Any:  # noqa: ANN401  any JSON
    """`node` with each `_typed` marker in it a reference to the component it names."""
    if isinstance(node, list):
        return [_referenced(node=item) for item in node]
    if not isinstance(node, dict):
        return node
    if MARKER in node:
        return {"$ref": COMPONENTS + node[MARKER]}
    return {key: _referenced(node=value) for key, value in node.items()}


def _values(schema: dict[str, Any]) -> list[object] | None:
    """The values an enum's schema allows, as pydantic and the SDK state them; `None` for a schema of anything else."""
    if "enum" in schema:
        return sorted(schema["enum"])
    if "oneOf" in schema and all("const" in option for option in schema["oneOf"]):
        return sorted(option["const"] for option in schema["oneOf"])
    return None


def place(document: dict[str, Any]) -> dict[str, Any]:
    """An OpenAPI document with every schema the SDK states among its components and each route's pointing at them,
    refusing a name the backend's own models already took for another type."""
    schemas = document.setdefault("components", {}).setdefault("schemas", {})
    # An SDK enum a backend model holds as its Python mirror is the one type, whose SDK schema says more.
    taken = {
        name for name in _COMPONENTS.keys() & schemas.keys() if _values(schemas[name]) != _values(_COMPONENTS[name])
    }
    if taken:
        message = f"the backend's models and the SDK both name a schema {', '.join(sorted(taken))}; rename the model"
        raise RuntimeError(message)
    placed = _referenced(node=document)
    placed["components"]["schemas"] |= _COMPONENTS
    return placed


def _typed(names: list[str]) -> Any:  # noqa: ANN401  an Annotated type
    """A JSON object the API takes and gives as one of the SDK's `names` states it, passed through as it is."""
    for name in names:
        if name not in _COMPONENTS:
            message = f"the SDK states no schema named {name}"
            raise KeyError(message)

    def schema(read: bool) -> dict[str, Any]:
        markers = [{MARKER: name + (INPUT if read and name in _INPUTS else "")} for name in names]
        return markers[0] if len(markers) == 1 else {"anyOf": markers}

    return Annotated[
        dict[str, Any],
        WithJsonSchema(schema(read=True), mode="validation"),
        WithJsonSchema(schema(read=False), mode="serialization"),
    ]


# The SDK's own JSON, as the routes take and give it.
Workcell = _typed(names=["WorkcellConfigWire"])
RobotConfig = _typed(names=["RobotConfigWire"])
GripperImport = _typed(names=["GripperImportWire"])
StatedGripper = _typed(names=["StatedGripper"])
ControllerSettings = _typed(
    names=[
        "JointControllerSettings",
        "JointTrajectoryControllerSettings",
        "EePoseControllerSettings",
        "LeaderFollowerControllerSettings",
    ]
)
ForceFeedback = _typed(names=["ForceFeedback"])
ProtectionLimits = _typed(names=["ProtectionLimits"])
QuestConfig = _typed(names=["QuestConfigWire"])
KeyboardConfig = _typed(names=["KeyboardConfigWire"])
CompressSettings = _typed(names=["CompressSettings"])
