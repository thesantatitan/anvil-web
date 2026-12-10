"""The error contract every route keeps: one body, one status per code, and a bug answered without dropping the
connection."""

import re
import threading
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

import anvil
import pytest
from fastapi.testclient import TestClient

from anvil_web import app, config, errors, stalls
from anvil_web.models import ErrorCode

PACKAGE = Path(app.__file__).parent
# A refusal the backend states, `ApiError(status_code=409, code="busy", ...)`, a burn-in's mode in an f-string code.
RAISED = re.compile(r'status_code=(\d+),\s*code=(f?)"([a-z_{}.]+)"')
BURN_IN_MODES = ("running", "paused", "frozen")


def test_every_code_raised_is_one_the_schema_lists_and_always_has_one_status() -> None:
    statuses: dict[str, set[int]] = defaultdict(set)
    for source in PACKAGE.rglob("*.py"):
        for status, formatted, code in RAISED.findall(source.read_text(encoding="utf-8")):
            codes = [code.replace("{run.mode}", mode) for mode in BURN_IN_MODES] if formatted else [code]
            for each in codes:
                statuses[each].add(int(status))
    assert statuses
    assert {code for code in statuses if code not in set(ErrorCode)} == set()
    assert {code: seen for code, seen in statuses.items() if len(seen) > 1} == {}


@pytest.mark.parametrize(
    ("raised", "answer", "reported"),
    [
        # A ValueError is a bug unless `anvil` raised it, though `anvil`'s refusals are ValueErrors too.
        (ValueError("no scene"), (500, {"code": "internal", "message": "ValueError: no scene"}), True),
        (anvil.OperationError("no scene"), (422, {"code": "refused", "message": "no scene"}), False),
    ],
)
def test_a_bug_is_answered_as_one_and_reported_and_a_refusal_neither(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    raised: Exception,
    answer: tuple[int, dict[str, str]],
    reported: bool,
) -> None:
    def broken(stand: object) -> list[str]:  # noqa: ARG001  as offered_scenes
        raise raised

    reports: list[object] = []
    monkeypatch.setattr(app, "offered_scenes", broken)
    monkeypatch.setattr(errors, "report", lambda **said: reports.append(said["exceptions"]))
    reply = client.get("/api/v1/robot/sim/scenes")
    assert (reply.status_code, reply.json()) == answer
    assert bool(reports) == reported


def test_a_request_that_stalls_is_reported_once_with_where_it_waits_and_the_rest_still_answer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, released = threading.Event(), threading.Event()

    def stuck(stand: object) -> list[str]:  # noqa: ARG001  as offered_scenes
        entered.set()
        released.wait()
        return []

    # Other work in flight may stall at a threshold this short too, a stream pass; only the request is this test's.
    stalled = "GET /api/v1/robot/sim/scenes"
    reports: list[dict[str, dict[str, object]]] = []
    reported = threading.Event()

    def report(**said: dict[str, dict[str, object]]) -> None:
        if said["contexts"]["stall"]["on"] == stalled:
            reports.append(said["contexts"])
            reported.set()

    monkeypatch.setattr(stalls, "report", report)
    monkeypatch.setattr(app, "offered_scenes", stuck)
    waiting = threading.Thread(target=client.get, args=("/api/v1/robot/sim/scenes",))
    waiting.start()
    try:
        assert entered.wait(timeout=5.0), "the request never reached the route"
        # Stalled from here, and the watcher woken to see it: a request's first call can take a while to reach it.
        monkeypatch.setattr(stalls, "STALLED_S", 0.0)
        stalls.finish(work=stalls.start(on="waking the watcher"))
        assert reported.wait(timeout=5.0), "the stalled request was never reported"
        assert client.get("/api/v1/robot").status_code == 200
    finally:
        released.set()
        waiting.join()
    [contexts] = reports
    assert any("in stuck" in stack for stack in contexts["stall"]["threads"].values())


def test_a_crash_dump_is_said_on_the_next_start_unless_report_exit_said_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = tmp_path / "crash-trace"
    dump = (
        "Fatal Python error: Segmentation fault\n\n"
        "Current thread 0x00007f3a (most recent call first):\n"
        '  File "/srv/anvil_web/robot.py", line 12 in close\n'
    )
    written = f"{errors.TRACE_HEADER}anvil-web 2.0.0 on anvil-robotics 2.0.1\n{dump}"
    reports: list[tuple[str, str, str]] = []

    def report(**said: list[dict[str, object]]) -> None:
        [raised] = said["exceptions"]
        reports.append((str(raised["type"]), str(raised["value"]), str(said["mechanism"])))

    monkeypatch.setattr(config, "CRASH_TRACE_PATH", trace)
    monkeypatch.setattr(errors, "report", report)
    monkeypatch.setenv("SERVICE_RESULT", "core-dump")
    trace.write_text(written)
    errors._report_left()  # noqa: SLF001  what a start does before faulthandler empties the trace
    trace.write_text(written)
    errors.exited()
    errors._report_left()  # noqa: SLF001
    assert reports == [
        (
            "Segmentation fault",
            "anvil-web 2.0.0 on anvil-robotics 2.0.1 died on a signal, said on the next start",
            "faulthandler",
        ),
        ("core-dump", "None None", "systemd"),
    ]


def test_a_sigkill_from_outside_systemd_is_logged_rather_than_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    reports: list[dict[str, object]] = []
    lines: list[str] = []
    monkeypatch.setattr(errors, "report", lambda **said: reports.append(said))
    monkeypatch.setattr(errors, "log", lambda **said: lines.append(said["level"]))
    monkeypatch.setenv("SERVICE_RESULT", "signal")
    monkeypatch.setenv("EXIT_CODE", "killed")
    monkeypatch.setenv("EXIT_STATUS", "KILL")
    errors.exited()
    assert (reports, lines) == ([], ["warn"])


def test_an_error_the_page_caught_is_recorded_in_the_shape_the_sdk_reads(client: TestClient) -> None:
    # The SDK reads the report whether or not telemetry is on, and refuses one in a shape it does not know.
    frame = {"file": "http://box/assets/index-a1b2.js", "function": "Tile", "line": 12}
    crash = {
        "exception": {"type": "TypeError", "value": "joints is undefined", "frames": [frame]},
        "mechanism": "react",
        "path": "/",
        "user_agent": "Mozilla/5.0",
        "component_stack": "\n    at Tile\n    at InfoTab",
    }
    reply = client.post("/api/v1/telemetry/errors", json=crash)
    assert reply.status_code == 204, reply.text


def test_a_path_taken_by_other_methods_answers_405_allowing_each(client: TestClient) -> None:
    for method, path, allowed in (
        ("PATCH", "/api/v1/workcell", "GET, HEAD, PUT"),
        ("GET", "/api/v1/robot/estop", "POST"),
        ("OPTIONS", "/api/v1/burn-in", "DELETE, GET, HEAD, POST"),
    ):
        reply = client.request(method, path)
        assert (reply.status_code, reply.json()["code"], reply.headers["allow"]) == (405, "method_not_allowed", allowed)
    for method in ("GET", "POST"):
        assert client.request(method, "/api/v1/no/such/route").json()["code"] == "not_found", method
    head = client.head("/api/v1/robot")
    assert (head.status_code, head.content) == (200, b"")


def test_a_delete_of_nothing_answers_204_and_a_get_of_nothing_its_idle_state(client: TestClient) -> None:
    for path in ("/robot", "/driver", "/recording", "/burn-in", "/zeroing", "/quest"):
        assert client.delete(f"/api/v1{path}").status_code == 204, path
    assert client.get("/api/v1/policy").json()["commands"] == 0


def test_a_body_is_parsed_strictly(client: TestClient) -> None:
    refused = client.put("/api/v1/robot/sim", json={"sim": "yes"})
    assert (refused.status_code, refused.json()["message"]) == (422, 'sim should be a valid boolean, not "yes"')


def test_a_body_past_the_cap_is_refused_as_it_arrives(client: TestClient) -> None:
    frustums = {f"camera_{index}": True for index in range(app.MAX_BODY_BYTES // 16)}
    refused = client.patch("/api/v1/preferences", json={"view_frustums": frustums})
    assert (refused.status_code, refused.json()["code"]) == (413, "too_large")


def test_a_workcell_stated_over_the_api_is_refused_a_field_it_does_not_have(client: TestClient) -> None:
    workcell = client.get("/api/v1/workcell").json()
    workcell["robot"]["arms"][0]["sid"] = "left"
    refused = client.put("/api/v1/workcell", json=workcell)
    assert refused.status_code == 422
    assert "robot.arms[0].sid is not a field" in refused.json()["message"]


@pytest.mark.parametrize("path", ["/quest/config", "/keyboard/config", "/force-feedback"])
def test_a_config_patched_over_the_api_is_refused_a_field_it_does_not_have(client: TestClient, path: str) -> None:
    refused = client.patch(f"/api/v1{path}", json={"speed": 1.0})
    assert (refused.status_code, refused.json()["code"]) == (422, "refused"), refused.text
    assert refused.json()["message"].startswith("speed"), "names the field"


def test_a_number_json_has_not_is_refused_in_any_body(client: TestClient) -> None:
    for number, said in (("NaN", "NaN"), ("-Infinity", "-Infinity"), ("1e400", "1e400"), ("9" * 5000, "9" * 24 + "…")):
        body = '{"torque": {"clear_share": %s}}' % number  # noqa: UP031  JSON the json module would not write
        refused = client.patch("/api/v1/protection", content=body, headers={"content-type": "application/json"})
        assert (refused.status_code, refused.json()["code"]) == (422, "refused"), said
        assert f"{said} is not a finite number" in refused.json()["message"]


def test_a_preference_keyed_by_names_is_refused_past_its_cap(client: TestClient) -> None:
    frustums = {f"camera_{index}": True for index in range(app.MAX_NAMED_PREFERENCE_BYTES // 16)}
    refused = client.patch("/api/v1/preferences", json={"view_frustums": frustums})
    assert (refused.status_code, refused.json()["code"]) == (422, "refused"), refused.text
    assert "view_frustums would hold" in refused.json()["message"]


def test_head_on_a_streamed_route_answers_its_headers_without_reading_the_stream(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[str] = []

    def stream(root: Path, paths: list[Path]) -> Iterator[bytes]:
        read.append(f"{root} {paths}")
        yield b"tar"

    monkeypatch.setattr(app.recorder, "picked", lambda **_: [])
    monkeypatch.setattr(app.archive, "stream", stream)
    head = client.head("/api/v1/episodes/archive", params={"session": "folds"})
    assert (head.status_code, head.headers["content-type"], head.content) == (200, "application/x-tar", b"")
    assert read == []
