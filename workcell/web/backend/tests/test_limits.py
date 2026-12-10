"""The limits Settings > Safety shows and sets, over HTTP, in the sim."""

from conftest import ROBOT
from fastapi.testclient import TestClient

LIMITS = "/api/v1/workcell/limits"


def test_speed_limits_are_saved_on_the_arm_and_refused_past_a_top_speed_or_while_the_robot_is_up(
    client: TestClient,
) -> None:
    [arm] = client.get(LIMITS).json()["arms"]
    shipped = [joint["max_dps"] for joint in arm["joints"]]
    assert shipped == [joint["default_max_dps"] for joint in arm["joints"]]
    assert all(joint["top_dps"] >= joint["max_dps"] and joint["min_deg"] < joint["max_deg"] for joint in arm["joints"])
    assert arm["tcp_max_mps"] == arm["default_tcp_max_mps"]

    # A speed past a joint's top speed is refused with what the joint tops out at, and nothing is saved.
    past = {"arms": [{"max_dps": [arm["joints"][0]["top_dps"] + 1, *shipped[1:]], "tcp_max_mps": arm["tcp_max_mps"]}]}
    refused = client.put(LIMITS, json=past)
    assert refused.status_code == 422, refused.text
    assert "top speed" in refused.json()["message"]
    assert client.get(LIMITS).json()["arms"] == [arm]

    slower = [shipped[0] / 2, *shipped[1:]]
    set_down = client.put(LIMITS, json={"arms": [{"max_dps": slower, "tcp_max_mps": 0.5}]})
    assert set_down.status_code == 200, set_down.text
    [limited] = set_down.json()["arms"]
    assert ([joint["max_dps"] for joint in limited["joints"]], limited["tcp_max_mps"]) == (slower, 0.5)
    assert [joint["default_max_dps"] for joint in limited["joints"]] == shipped
    saved = client.get("/api/v1/workcell").json()["robot"]["arms"][0]["description"]["speed_limits"]
    assert saved == {"max_dps": slower, "tcp_max_mps": 0.5}

    # The controllers of a robot that is up hold it to the limits it came up with, so a change waits for it to go down.
    assert client.post(ROBOT).status_code == 200
    while_up = client.put(LIMITS, json={"arms": [{"max_dps": shipped, "tcp_max_mps": 0.75}]})
    assert while_up.status_code == 409, while_up.text
    assert "DELETE /robot" in while_up.json()["message"]
    assert client.get(LIMITS).json()["arms"] == [limited]
