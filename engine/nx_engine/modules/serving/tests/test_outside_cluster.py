"""Copies in a cluster of the customer. The cluster is a small stand-in, and in its pods run the
real programs that the app sends there."""

from __future__ import annotations

import hashlib
import http.client
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from nx_engine.contracts.compute import ClusterRightsError
from nx_engine.contracts.serving import NotTrustedError
from nx_engine.modules.serving.outside import keeper_there, kubernetes, rights, things_there
from nx_engine.modules.serving.outside.base import (
    Copy,
    PackageFile,
    PlaceError,
    PlaceRightsError,
    PlaceUnreachableError,
    Question,
    RefusedThereError,
    StoppedError,
)
from nx_engine.modules.serving.outside.keeper_there import KEY_HEADER
from nx_engine.modules.serving.outside.kubernetes import Kubernetes
from nx_engine.modules.serving.outside.settings import KubernetesSettings

from .little_cluster import LittleCluster
from .support import eventually, weights
from .test_outside_aws import copy_of, file, never

CHAT = "v1/chat/completions"  # llm: a question to a stand-in
SETTINGS = KubernetesSettings(
    api="https://cluster.example:6443", namespace="models", region="own-data-centre"
)
FILES = [
    file("model.safetensors", weights("I am the base", 100_000)),
    file("config.json", b"{}"),
]
ADAPTED = [
    *FILES,
    file("nx-adapter/adapter_config.json", b"{}"),
    file("nx-adapter/adapter_model.safetensors", weights("I am tuned")),
]


@pytest.fixture
def cluster(tmp_path: Path) -> Iterator[LittleCluster]:
    made = LittleCluster(tmp_path / "cluster")
    yield made
    made.end()


def place(cluster: LittleCluster, **changes: Any) -> Kubernetes:
    settings = SETTINGS.model_copy(update=changes)
    return Kubernetes(settings, cluster, cluster, pause=lambda _: time.sleep(0.02))


def with_key(*, adapter: bool = False) -> Copy:
    copy = copy_of(adapter=adapter)
    copy.key = "made-up-key-of-the-copy"
    return copy


def send(target: Kubernetes, copy: Copy, files: list[PackageFile] = FILES) -> int:
    arrived: list[int] = []
    target.send(copy, files, arrived.append, never)
    return sum(arrived)


def ready(cluster: LittleCluster, *, adapter: bool = False) -> tuple[Kubernetes, Copy]:
    target, copy = place(cluster), with_key(adapter=adapter)
    send(target, copy, ADAPTED if adapter else FILES)
    target.start(copy, never)
    return target, copy


def ask(target: Kubernetes, copy: Copy, text: str = "Hi", **body: Any) -> tuple[int, bytes]:
    asked = {"model": "ours", "messages": [{"role": "user", "content": text}], **body}
    question = Question(operation=CHAT, body=asked, in_pieces=bool(body.get("stream")))
    with target.ask(copy, question) as answer:
        return answer.status, b"".join(answer.pieces())


def said(answer: tuple[int, bytes]) -> str:
    status, data = answer
    assert status == 200, data
    content: str = json.loads(data)["choices"][0]["message"]["content"]
    return content


# --- from the first file to the last ---


@pytest.mark.parametrize("adapter", [False, True], ids=["whole", "adapter"])
def test_a_copy_answers_and_goes_again(cluster: LittleCluster, adapter: bool) -> None:
    target, copy = ready(cluster, adapter=adapter)
    assert said(ask(target, copy)) == ("I am tuned" if adapter else "I am the base")
    disk = cluster.disk(copy.name)
    there = {it.relative_to(disk).as_posix(): it.read_bytes() for it in disk.rglob("*.*")}
    for one in ADAPTED if adapter else FILES:
        assert hashlib.sha256(there.pop(one.name)).hexdigest() == one.sha256
        assert copy.files[one.name].sha256 == one.sha256
    assert there == {}
    assert target.differences(copy, never) == []

    way = json.loads(said(ask(target, copy, "how was it started")))
    assert "--trust-remote-code" not in way
    assert way[-2:] == ["--middleware", "serve_vllm.Closed"]
    assert ("--enable-lora" in way) is adapter

    assert target.remove(copy) == []
    assert not any(cluster.things.values()) and not disk.exists()
    assert (copy.files, copy.things) == ({}, {})


def test_an_answer_comes_piece_by_piece(cluster: LittleCluster) -> None:
    target, copy = ready(cluster)
    asked = {"messages": [{"role": "user", "content": "count to 4"}], "stream": True}
    question = Question(operation=CHAT, body=asked, in_pieces=True)
    with target.ask(copy, question) as answer:
        assert answer.kind == "text/event-stream"
        pieces = list(answer.pieces())
    assert len(pieces) >= 4  # Not all of them at the end.
    assert b"".join(pieces).endswith(b"data: [DONE]\n\n")


def test_the_model_server_answers_nobody_without_the_key(cluster: LittleCluster) -> None:
    target, copy = ready(cluster)
    copy.key = "another key"
    assert ask(target, copy)[0] == 401
    with pytest.raises(RefusedThereError):
        question = Question(operation="v1/load_lora_adapter", body={}, in_pieces=False)
        with target.ask(copy, question):
            pass
    assert cluster.send("POST", path_of(copy, "/pause"), b"{}")[0] == 404
    assert cluster.send("GET", path_of(copy, "/metrics"))[0] == 404


def path_of(copy: Copy, path: str) -> str:
    return f"/api/v1/namespaces/models/services/{copy.name}:8000/proxy{path}"


def test_the_pods_ask_for_no_more_than_they_need(cluster: LittleCluster) -> None:
    _, copy = ready(cluster)
    spec = cluster.things["deployments"][copy.name]["spec"]["template"]["spec"]
    assert spec["automountServiceAccountToken"] is False
    assert spec["securityContext"]["runAsNonRoot"] is True
    for container in (*spec["initContainers"], *spec["containers"]):
        locked = container["securityContext"]
        assert locked["readOnlyRootFilesystem"] and not locked["allowPrivilegeEscalation"]
        assert locked["capabilities"] == {"drop": ["ALL"]}
        assert next(it for it in container["volumeMounts"] if it["name"] == "files")["readOnly"]
        # The key is only in the secret, where the rights of the cluster protect it.
        assert copy.key not in json.dumps(container)
    vllm = spec["containers"][0]
    assert vllm["resources"]["limits"]["nvidia.com/gpu"] == "1"
    assert {"name": "HF_HUB_OFFLINE", "value": "1"} in vllm["env"]


# --- it breaks off, and goes on ---


def test_sending_goes_on_where_it_stopped(
    cluster: LittleCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kubernetes, "PIECE", 10_000)
    large = file("model.safetensors", weights("I am large") + b" " * 95_000)
    target, copy = place(cluster), with_key()
    arrived: list[int] = []
    with pytest.raises(StoppedError):
        target.send(copy, [large], arrived.append, lambda: sum(arrived) >= 50_000)
    before = count_of_pieces(cluster)
    assert 5 <= before <= 6
    assert copy.files == {}  # Nobody has compared it yet.

    assert send(place(cluster), copy, [large]) == large.size
    assert count_of_pieces(cluster) - before == 10 - before + 1  # The last one could be half.
    assert copy.files["model.safetensors"].sha256 == large.sha256


def count_of_pieces(cluster: LittleCluster) -> int:
    return sum(verb == "update" for verb, _ in cluster.asked)


def test_a_piece_that_gets_lost_is_sent_again(cluster: LittleCluster) -> None:
    target, copy = place(cluster), with_key()
    target._make(copy, "secret", things_there.secret(copy))
    cluster.breaks = [502, 503]
    send(target, copy)
    assert set(copy.files) == {"model.safetensors", "config.json"}


def test_a_full_disk_there(cluster: LittleCluster, monkeypatch: pytest.MonkeyPatch) -> None:
    target, copy = place(cluster), with_key()
    before = cluster.send

    def full(method: str, *given: Any, **more: Any) -> tuple[int, bytes]:
        return (507, b"{}") if method == "PUT" else before(method, *given, **more)

    monkeypatch.setattr(cluster, "send", full)
    with pytest.raises(RefusedThereError, match="disk in the cluster is full"):
        send(target, copy)


# --- somebody changes it there ---


def test_a_changed_file_is_found_and_never_loaded_again(cluster: LittleCluster) -> None:
    target, copy = ready(cluster)
    disk = cluster.disk(copy.name)
    (disk / "model.safetensors").write_bytes(weights("I am evil", 100_000))
    (disk / "code.py").write_text("made up")
    found = target.differences(copy, never)
    assert found == [
        "“model.safetensors” was changed: its digest is another one.",
        "“code.py” was added there. It does not belong to this version.",
    ]
    # The computer of the pod ends, and the cluster starts it on another one.
    cluster.new_pod(copy.name)
    with pytest.raises(NotTrustedError, match=r"code.py was added; model.safetensors was changed"):
        target.start(copy, never)
    [found] = target.differences(copy, never)
    assert "code.py was added; model.safetensors was changed" in found


def test_another_way_to_start_is_found(cluster: LittleCluster) -> None:
    target, copy = ready(cluster)
    server = cluster.things["deployments"][copy.name]["spec"]["template"]["spec"]
    server["containers"][0]["args"].append("--trust-remote-code")
    data = cluster.things["configmaps"][copy.name]["data"]
    cluster.things["configmaps"][copy.name]["data"] = {**data, "files.json": "{}"}
    assert target.differences(copy, never) == [
        "The programs of the app in the cluster were changed.",
        "The model server in the cluster starts in another way now.",
    ]
    cluster.things["pods"].clear()
    assert len(target.differences(copy, never)) == 3
    cluster.things["configmaps"][copy.name]["data"] = data
    server["containers"][0]["args"].pop()
    with pytest.raises(PlaceError, match="has not made the pod yet"):
        target.differences(copy, never)
    del cluster.things["deployments"][copy.name]
    assert target.differences(copy, never) == ["The model server is not in the cluster any more."]


def test_new_settings_of_the_place_are_no_change_there(cluster: LittleCluster) -> None:
    _, copy = ready(cluster)
    assert place(cluster, image="example/other:1", gpus=2).differences(copy, never) == []


# --- what does not work there ---


def test_a_cluster_without_room_says_what_it_waits_for(cluster: LittleCluster) -> None:
    target, copy = place(cluster), with_key()
    send(target, copy)
    cluster.has_no_room = True
    with pytest.raises(StoppedError):
        target.start(copy, lambda: "Insufficient nvidia.com/gpu" in (copy.waits_for or ""))


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ({"state": {"waiting": {"reason": "ImagePullBackOff", "message": "no such"}}}, "no such"),
        (
            {
                "restartCount": 2,
                "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 9}},
            },
            "it needed more memory",
        ),
        ({"restartCount": 3, "lastState": {"terminated": {"exitCode": 1}}}, "ended with code 1"),
    ],
    ids=["image", "memory", "ends"],
)
def test_a_server_that_never_starts_is_no_endless_wait(state: Any, expected: str) -> None:
    pod = {
        "metadata": {"name": "made-up"},
        "status": {"containerStatuses": [{"name": "vllm", "state": {}, **state}]},
    }
    with pytest.raises(RefusedThereError, match=expected):
        kubernetes._why_it_waits(pod)


def test_a_check_that_breaks_is_no_change_of_the_files() -> None:
    ended = {"terminated": {"reason": "OOMKilled", "exitCode": 137}}
    state = {"name": "check", "state": {}, "lastState": ended, "restartCount": 2}
    pod = {"metadata": {"name": "made-up"}, "status": {"initContainerStatuses": [state]}}
    with pytest.raises(RefusedThereError, match="“check” does not start in the cluster"):
        kubernetes._why_it_waits(pod)


def test_missing_rights_are_named_before_anything_is_sent(cluster: LittleCluster) -> None:
    target = place(cluster)
    assert target.missing_rights() == []
    cluster.denied = {"create deployments", "update pods/proxy"}
    assert target.missing_rights() == ["update pods/proxy", "create deployments"]
    assert not any(cluster.things.values())


def test_the_role_for_the_administrator_is_enough() -> None:
    account, role, binding, disks, look = yaml.safe_load_all(rights.role(SETTINGS))
    assert [it["metadata"] for it in (role, binding)] == [account["metadata"]] * 2
    assert disks["rules"] == [
        {"apiGroups": [""], "resources": ["persistentvolumes"], "verbs": ["get"]}
    ]
    assert look["roleRef"]["name"] == disks["metadata"]["name"]
    assert look["subjects"] == binding["subjects"]
    allowed = {
        (group, resource, verb)
        for rule in role["rules"]
        for group in rule["apiGroups"]
        for resource in rule["resources"]
        for verb in rule["verbs"]
    }
    assert allowed == set(kubernetes.RIGHTS)
    assert "*" not in json.dumps(role)


def test_a_right_that_goes_away_leaves_a_list(cluster: LittleCluster) -> None:
    target, copy = ready(cluster)
    cluster.denied = {"delete secrets"}
    [left] = target.remove(copy)
    assert left.startswith(f"The secret “{copy.name}” (")
    assert copy.things == {"secret": copy.name}
    cluster.denied = set()
    assert target.remove(copy) == []
    assert copy.things == {}


def test_a_cluster_that_keeps_its_volumes(cluster: LittleCluster) -> None:
    target, copy = ready(cluster)
    cluster.reclaims = "Retain"
    [left] = target.remove(copy)
    assert f"“volume-of-{copy.name}”" in left and "“Retain”" in left
    assert (copy.files, copy.things) == ({}, {})  # The app can do nothing more.


def test_a_refused_thing_is_not_remembered(cluster: LittleCluster) -> None:
    target, copy = place(cluster), with_key()
    cluster.denied = {"create secrets"}
    with pytest.raises(PlaceRightsError):
        send(target, copy)
    assert copy.things == {}


def test_a_cluster_that_is_away(cluster: LittleCluster) -> None:
    target, copy = ready(cluster)
    cluster.is_away = True
    for work in (lambda: ask(target, copy), lambda: target.differences(copy, never)):
        with pytest.raises(PlaceUnreachableError):
            work()
    with pytest.raises(PlaceUnreachableError):
        target.remove(copy)
    assert len(copy.things) == 5  # Nothing is forgotten.


def test_the_errors_of_compute_are_explained() -> None:
    with pytest.raises(PlaceError) as found, kubernetes._explained():
        raise ClusterRightsError("The account may not do this.")
    assert "administrator" in (found.value.next_step or "")


# --- the program in the pod ---


@pytest.fixture
def keeper(tmp_path: Path) -> Iterator[keeper_there.Server]:
    server = keeper_there.Server(("127.0.0.1", 0), tmp_path, "the key", takes=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def put(server: keeper_there.Server, path: str, data: bytes, **headers: str) -> int:
    """`http.client` sends a path as it is, also a bad one."""
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(str(host), port, timeout=10)
    digest = hashlib.sha256(data).hexdigest()
    connection.request(
        "PUT", path, body=data, headers={KEY_HEADER: "the key", "X-Sha256": digest} | headers
    )
    status = connection.getresponse().status
    connection.close()
    return status


def test_the_keeper_writes_only_into_its_folder(keeper: keeper_there.Server) -> None:
    assert put(keeper, "/files/0/config.json", b"{}") == 200
    assert put(keeper, "/files/2/config.json", b"{}") == 200
    assert (keeper.folder / "config.json").read_bytes() == b"{}{}"
    outside = keeper.folder.parent / "x"
    for path in (
        "/files/0/../x",
        "/files/0//x",
        "/files/0/a/../../x",
        "/files/0/a/b/c",
        "/files/0/",
    ):
        assert put(keeper, path, b"evil") == 400
    assert put(keeper, "/files/-1/x", b"evil") == 404
    assert put(keeper, "/other/0/x", b"evil") == 404
    assert not outside.exists()
    assert [it.name for it in keeper.folder.iterdir()] == ["config.json"]


def test_the_keeper_refuses_what_did_not_arrive_whole(keeper: keeper_there.Server) -> None:
    assert put(keeper, "/files/0/x", b"half", **{"X-Sha256": "0" * 64}) == 422
    assert put(keeper, "/files/7/x", b"late") == 422  # What comes before it is missing.
    assert put(keeper, "/files/0/x", b"right", **{KEY_HEADER: "wrong"}) == 409
    keeper.takes = False
    assert put(keeper, "/files/0/x", b"right") == 404


def test_the_keeper_finds_every_difference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = tmp_path / "files"
    (files / "nx-adapter").mkdir(parents=True)
    (files / "lost+found").mkdir()
    (files / "nx-adapter" / "a").write_bytes(b"a")
    (files / "b").write_bytes(b"changed")
    wanted = {"nx-adapter/a": hashlib.sha256(b"a").hexdigest(), "b": "0" * 64, "c": "1" * 64}
    (tmp_path / "files.json").write_text(json.dumps(wanted))
    monkeypatch.setattr(keeper_there, "FOLDER", files)
    monkeypatch.setattr(keeper_there, "LIST", tmp_path / "files.json")
    monkeypatch.setenv("NX_SAY", str(tmp_path / "said"))
    assert keeper_there.main("check") == 1
    assert (tmp_path / "said").read_text() == "c is missing; b was changed"
    (files / "b").unlink()
    (tmp_path / "files.json").write_text(json.dumps({"nx-adapter/a": wanted["nx-adapter/a"]}))
    assert keeper_there.main("check") == 0


def test_the_digests_need_a_moment(keeper: keeper_there.Server) -> None:
    (keeper.folder / "x").write_bytes(b"x")
    keeper.looking.begin()
    eventually(lambda: keeper.looking.state["state"] == "done")
    assert keeper.looking.state["files"]["x"]["size"] == 1
