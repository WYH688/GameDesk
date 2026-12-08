import json

import pytest

from game_desktop.runtime import DockerRuntime, RuntimeUnavailable


def test_create_confines_ports_resources_and_labels(tmp_path, monkeypatch):
    runtime = DockerRuntime(tmp_path)
    commands = []

    def command(args, **kwargs):
        commands.append(args)
        if args[0] == "run":
            return "a" * 64
        if args[0] == "inspect":
            return json.dumps([{
                "NetworkSettings": {"Ports": {
                    "8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "31001"}],
                    "6080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "31002"}],
                }},
            }])
        raise AssertionError(args)

    monkeypatch.setattr(runtime, "_command", command)
    monkeypatch.setattr(runtime, "_wait_ready", lambda handle: None)
    handle = runtime.create("test-session")
    run = commands[0]
    assert "127.0.0.1::8000" in run
    assert "127.0.0.1::6080" in run
    assert run[run.index("--memory") + 1] == "2g"
    assert run[run.index("--cpus") + 1] == "2"
    assert run[run.index("--shm-size") + 1] == "512m"
    assert "--privileged" not in run
    assert not any("docker.sock" in part for part in run)
    assert "io.virtual-game-agent.managed=true" in run
    assert handle["api_url"] == "http://127.0.0.1:31001"
    assert "view_only=1" in handle["viewer_url"]
    assert handle["token"] not in handle["viewer_url"]


def test_destroy_refuses_an_unmanaged_container(tmp_path, monkeypatch):
    runtime = DockerRuntime(tmp_path)
    commands = []

    def command(args, **kwargs):
        commands.append(args)
        return json.dumps([{"Config": {"Labels": {}}}])

    monkeypatch.setattr(runtime, "_command", command)
    with pytest.raises(RuntimeUnavailable, match="managed"):
        runtime.destroy({"container_id": "abc123"})
    assert len(commands) == 1


def test_create_cleans_up_after_readiness_failure(tmp_path, monkeypatch):
    runtime = DockerRuntime(tmp_path)
    removed = []

    def command(args, **kwargs):
        if args[0] == "run":
            return "a" * 64
        return json.dumps([{"NetworkSettings": {"Ports": {
            "8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "31001"}],
            "6080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "31002"}],
        }}}])

    monkeypatch.setattr(runtime, "_command", command)
    monkeypatch.setattr(runtime, "destroy", lambda handle: removed.append(handle))

    def fail(_):
        raise RuntimeUnavailable("not ready")

    monkeypatch.setattr(runtime, "_wait_ready", fail)
    with pytest.raises(RuntimeUnavailable, match="not ready"):
        runtime.create("test")
    assert removed[0]["container_id"] == "a" * 64


def test_container_id_cannot_be_a_cli_option(tmp_path):
    with pytest.raises(ValueError):
        DockerRuntime(tmp_path).destroy({"container_id": "--all"})


def saved_desktop(runtime, *, running=True, project=None):
    return {
        "State": {"Running": running},
        "Config": {
            "Labels": {
                "io.virtual-game-agent.managed": "true",
                "io.virtual-game-agent.session": "saved-session",
                "io.virtual-game-agent.project": project or runtime.project_id,
            },
            "Env": ["VGA_DRIVER_TOKEN=private-driver", "VGA_VNC_PASSWORD=private-vnc"],
        },
        "NetworkSettings": {"Ports": {
            "8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "31001"}],
            "6080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "31002"}],
        }},
    }


def test_recover_exact_saved_desktop_without_persisting_driver_secret(tmp_path, monkeypatch):
    runtime = DockerRuntime(tmp_path)
    commands = []

    def command(args, **kwargs):
        commands.append(args)
        return "abc123" if args[0] == "ps" else json.dumps([saved_desktop(runtime)])

    monkeypatch.setattr(runtime, "_command", command)
    handle = runtime.recover("saved-session")
    assert "label=io.virtual-game-agent.session=saved-session" in commands[0]
    assert handle["token"] == "private-driver"
    assert handle["running"]
    assert handle["api_url"] == "http://127.0.0.1:31001"
    assert "private-driver" not in handle["viewer_url"]
    assert "view_only=1" in handle["viewer_url"]


def test_recover_stopped_container_still_allows_explicit_delete(tmp_path, monkeypatch):
    runtime = DockerRuntime(tmp_path)
    inspection = saved_desktop(runtime, running=False)
    inspection["NetworkSettings"]["Ports"] = None
    monkeypatch.setattr(runtime, "_command", lambda args, **kwargs: "abc123" if args[0] == "ps" else json.dumps([inspection]))
    assert runtime.recover("saved-session") == {"container_id": "abc123", "session_id": "saved-session", "running": False}


def test_recover_and_destroy_refuse_other_project(tmp_path, monkeypatch):
    runtime = DockerRuntime(tmp_path)
    commands = []

    def command(args, **kwargs):
        commands.append(args)
        return "abc123" if args[0] == "ps" else json.dumps([saved_desktop(runtime, project="another-project")])

    monkeypatch.setattr(runtime, "_command", command)
    with pytest.raises(RuntimeUnavailable, match="different project"):
        runtime.recover("saved-session")
    with pytest.raises(RuntimeUnavailable, match="another project"):
        runtime.destroy({"container_id": "abc123"})
    assert not any(args[0] == "rm" for args in commands)
