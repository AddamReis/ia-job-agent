import threading

from src.agents import agent_runtime


def test_worker_usa_timeout_configurado_para_trava(monkeypatch):
    vistos: dict[str, object] = {}

    class LockFalso:
        def __init__(
            self,
            repo,
            *,
            name,
            owner,
            wait_seconds,
            poll_seconds,
            stale_after_seconds,
        ):
            vistos["stale"] = stale_after_seconds
            vistos["name"] = name

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(agent_runtime, "RunLock", LockFalso)
    parar = threading.Event()

    def callback():
        parar.set()
        return {"ok": True}

    agent_runtime.run_worker_loop(
        object(),
        name="application",
        callback=callback,
        interval_seconds=0.1,
        stop_event=parar,
        stale_after_seconds=120,
    )

    assert vistos == {"stale": 120, "name": "application"}
