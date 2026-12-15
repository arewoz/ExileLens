"""The real ``SubprocessWorkerClient`` against a scripted child process (``tests/scripted_worker.py``): no PoB, no fakes of
the protocol loop itself. Every wait that matters ends on an event; the deadlines under test are the only timeouts spent."""

from __future__ import annotations

import io
import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from exilelens import engine as engine_module
from exilelens import worker as worker_module
from exilelens.config import PobConfig
from exilelens.engine import SubprocessWorkerClient
from exilelens.errors import (
    WORKER_NOT_RUNNING,
    WORKER_STATE,
    CalcFailed,
    PobBootFailed,
    RestoreFailed,
    WorkerUnhealthy,
)

SCRIPT = Path(__file__).with_name("scripted_worker.py")
#: Long enough for a loaded CI machine; only a broken client ever waits this long.
SAFE_S = 30.0
#: The deadline of the tests that must hit one.
SHORT_S = 0.3

Plan = dict[str, list[list[Any]]]


class _ScriptedClient(SubprocessWorkerClient):
    """The client as shipped, except for the command it starts."""

    def __init__(self, plan_path: Path) -> None:
        super().__init__(PobConfig(pob_path=plan_path.parent), request_timeout_s=SAFE_S, boot_timeout_s=SAFE_S)
        self._plan_path = plan_path
        self.processes: list[subprocess.Popen[str]] = []

    def _command(self) -> tuple[list[str], dict[str, str]]:
        _cmd, env = super()._command()
        return [sys.executable, "-I", "-S", str(SCRIPT), str(self._plan_path)], env

    def start(self) -> None:
        try:
            super().start()
        finally:
            if self._proc is not None and self._proc not in self.processes:
                self.processes.append(self._proc)


@pytest.fixture
def started(tmp_path: Path):
    """``started(plan)`` -> a client whose worker follows the plan. Every process is gone when the test ends."""
    clients: list[_ScriptedClient] = []

    def make(plan: Plan | None = None, *, boot: bool = True) -> _ScriptedClient:
        path = tmp_path / f"plan-{len(clients)}.json"
        path.write_text(json.dumps(plan or {}), encoding="utf-8")
        client = _ScriptedClient(path)
        clients.append(client)
        if boot:
            client.start()
        return client

    yield make
    leaked = []
    for client in clients:
        for proc in client.processes:
            if proc.poll() is None:
                leaked.append(proc.pid)
                proc.kill()
            proc.wait(timeout=SAFE_S)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if pipe is not None:
                        pipe.close()
                except OSError:
                    pass
    # A test that leaves its worker running on purpose shuts it down itself.
    assert leaked == []


def _ended(client: _ScriptedClient) -> bool:
    return client.processes[-1].poll() is not None


def _wait(condition: Callable[[], bool], what: str) -> None:
    end = time.monotonic() + SAFE_S
    while not condition():
        assert time.monotonic() < end, f"timed out waiting for {what}"
        time.sleep(0.005)


# --- ordinary answers ------------------------------------------------------------------------------------------------


def test_answers_come_back_in_order_with_their_text_intact(started) -> None:
    client = started({"echo": [["echo", None]], "name": [["answer", {"name": "Łódź 龍"}]]})
    assert client.request("echo", {"n": 1}) == {"n": 1}
    assert client.request("name") == {"name": "Łódź 龍"}
    assert client.request("echo", {"n": 2}) == {"n": 2}
    client.shutdown()


def test_an_error_payload_becomes_its_typed_error_and_the_worker_stays_usable(started) -> None:
    client = started({
        "evaluate": [["error", {"code": "RESTORE_FAILED", "message": "not restored", "details": {"field": "Life"}}]],
        "unknown": [["error", {"code": "NOT_A_KNOWN_CODE", "message": "boom"}]],
    })
    with pytest.raises(RestoreFailed) as raised:
        client.request("evaluate")
    assert raised.value.message == "not restored" and raised.value.details == {"field": "Life"}
    with pytest.raises(CalcFailed, match="boom"):
        client.request("unknown")
    assert client.request("ping") == {"pong": True}
    client.shutdown()


def test_parallel_callers_each_get_their_own_answer(started) -> None:
    client = started({"echo": [["echo", None]]})
    wrong: list[Any] = []

    def call(caller: int) -> None:
        for n in range(20):
            try:
                answer = client.request("echo", {"caller": caller, "n": n})
            except Exception as exc:  # noqa: BLE001 - reported by the assertion below
                answer = exc
            if answer != {"caller": caller, "n": n}:
                wrong.append((caller, n, answer))

    threads = [threading.Thread(target=call, args=(caller,)) for caller in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(SAFE_S)
    assert wrong == [] and not any(thread.is_alive() for thread in threads)
    assert client._request_id == 1 + 4 * 20          # one id per request, the boot ping included
    client.shutdown()


def test_lines_that_are_not_json_objects_are_ignored(started) -> None:
    client = started({"evaluate": [["line", "LOADING tree 0_4"], ["line", ""], ["line", "[1, 2]"], ["answer", {"dps": 5}]]})
    assert client.request("evaluate") == {"dps": 5}
    client.shutdown()


def test_a_flood_on_stderr_does_not_block_the_answer_and_only_the_tail_is_kept(started) -> None:
    flood = "\n".join(f"line {n} " + "x" * 400 for n in range(1000))      # several times a pipe's buffer
    client = started({"evaluate": [["stderr", flood], ["answer", {"dps": 5}]]})
    assert client.request("evaluate") == {"dps": 5}
    _wait(lambda: bool(client.stderr_tail) and client.stderr_tail[-1].startswith("line 999 "), "the stderr tail")
    assert len(client.stderr_tail) == engine_module.STDERR_TAIL_LINES
    client.shutdown()


# --- which answer belongs to the request (PB-07) -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("foreign", "got"),
    [
        ('{"id": %PREVIOUS_ID%, "ok": true, "result": {"dps": 1}}', None),                     # a late answer
        ('{"id": 99999, "ok": false, "error": {"code": "CALC_FAILED", "message": "x"}}', "99999"),
        ('{"ok": true, "result": {"dps": 1}}', "NoneType"),                                    # no id at all
        ('{"ok": false, "error": {"code": "CALC_FAILED", "message": "x"}}', "NoneType"),
        ('{"id": null, "ok": true, "result": {"dps": 1}}', "NoneType"),
        ('{"id": "%ID%", "ok": true, "result": {"dps": 1}}', "str"),
        ('{"secret": "character name"}', "NoneType"),                                          # something PoB printed
    ],
    ids=["late", "unknown-id", "no-id", "no-id-error", "null-id-success", "text-id", "printed-object"],
)
def test_an_answer_that_is_not_for_this_request_is_skipped_with_a_warning(started, caplog, foreign, got) -> None:
    client = started({"evaluate": [["line", foreign], ["answer", {"dps": 5}]], "echo": [["echo", None]]})
    with caplog.at_level(logging.WARNING, logger="exilelens.engine"):
        assert client.request("evaluate") == {"dps": 5}
    (message,) = [m for m in caplog.messages if m.startswith("pob_worker_foreign_response_skipped")]
    assert message == (
        f"pob_worker_foreign_response_skipped method=evaluate expected_id=2 got_id={got if got is not None else 1}"
    )
    # The next request is not shifted by one.
    assert client.request("echo", {"n": 3}) == {"n": 3}
    client.shutdown()


def test_foreign_answers_do_not_extend_the_deadline(started) -> None:
    client = started({"evaluate": [["chatter", '{"id": %PREVIOUS_ID%, "ok": true, "result": {}}']]})
    with pytest.raises(WorkerUnhealthy, match="did not answer 'evaluate'"):
        client.request("evaluate", timeout_s=SHORT_S)
    assert _ended(client)


def test_a_failure_whose_id_the_worker_could_not_read_still_reaches_the_caller(started) -> None:
    client = started({
        "ping": [["line", '{"id": null, "ok": false, "error": {"code": "POB_BOOT_FAILED", "message": "no lua51.dll"}}'], ["exit", 2]],
    }, boot=False)
    with pytest.raises(PobBootFailed, match="no lua51.dll"):
        client.start()
    client.shutdown()


# --- fatal protocol errors ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("line", ['{"id": %ID%, "ok": true, "result": {"dps"', "{not json}"], ids=["cut-off", "not-json"])
def test_a_malformed_answer_stops_the_worker(started, caplog, line) -> None:
    client = started({"evaluate": [["line", line], ["hang", None]]})
    with caplog.at_level(logging.ERROR, logger="exilelens.engine"), pytest.raises(WorkerUnhealthy) as raised:
        client.request("evaluate")
    assert _ended(client)
    assert raised.value.message == "PoB worker sent an unreadable answer to 'evaluate' and was stopped"
    assert raised.value.details["method"] == "evaluate" and WORKER_STATE not in raised.value.details
    assert not any("dps" in message or "not json" in message for message in caplog.messages)


def test_a_worker_that_does_not_answer_in_time_is_stopped_and_can_be_started_again(started) -> None:
    client = started({"evaluate": [["hang", None]], "echo": [["echo", None]]})
    before = time.monotonic()
    with pytest.raises(WorkerUnhealthy, match="did not answer 'evaluate' within"):
        client.request("evaluate", timeout_s=SHORT_S)
    assert time.monotonic() - before >= SHORT_S
    assert _ended(client)
    with pytest.raises(WorkerUnhealthy) as raised:
        client.request("echo")
    assert raised.value.details[WORKER_STATE] == WORKER_NOT_RUNNING

    client.start()
    assert len(client.processes) == 2
    assert client.request("echo", {"n": 1}) == {"n": 1}
    client.shutdown()


def test_a_worker_that_ends_during_a_request_is_reported_with_its_last_stderr_lines(started) -> None:
    client = started({"warn": [["stderr", "lua: out of memory"], ["answer", None]], "evaluate": [["exit", 3]]})
    assert client.request("warn") is None
    _wait(lambda: client.stderr_tail == ["lua: out of memory"], "the stderr line")
    with pytest.raises(WorkerUnhealthy, match="ended unexpectedly during 'evaluate'") as raised:
        client.request("evaluate")
    assert raised.value.details["stderr_tail"] == ["lua: out of memory"]
    assert WORKER_STATE not in raised.value.details                 # it was running when the request was sent
    _wait(lambda: _ended(client), "the worker to end")
    assert client.processes[-1].returncode == 3


def test_a_worker_that_stopped_reading_is_stopped(started) -> None:
    client = started({"last": [["close_stdin", None], ["answer", None], ["hang", None]]})
    client.request("last")
    with pytest.raises(WorkerUnhealthy, match="stopped accepting requests"):
        client.request("evaluate")
    assert _ended(client)
    client.shutdown()


# --- shutdown ----------------------------------------------------------------------------------------------------------


def test_shutdown_ends_the_worker_and_is_idempotent(started) -> None:
    client = started()
    client.shutdown()
    assert _ended(client) and client.pid is None
    client.shutdown()
    with pytest.raises(WorkerUnhealthy):
        client.request("ping")


def test_shutdown_stops_a_worker_that_ignores_the_request(started, monkeypatch) -> None:
    monkeypatch.setattr(engine_module, "SHUTDOWN_TIMEOUT_S", 1.0)
    client = started({"shutdown": [["hang", None]]})
    client.shutdown()
    assert _ended(client) and client.pid is None


def test_shutdown_kills_a_worker_that_survives_terminate(started, monkeypatch) -> None:
    client = started({"shutdown": [["answer", {"shutting_down": True}], ["hang", None]]})
    proc = client.processes[0]
    steps: list[str] = []
    real_wait, real_kill = proc.wait, proc.kill

    def wait(timeout: float | None = None) -> int:
        steps.append("wait")
        if "kill" not in steps:
            raise subprocess.TimeoutExpired(proc.args, timeout or 0)       # it ignored terminate()
        return real_wait(timeout=SAFE_S)

    def kill() -> None:
        steps.append("kill")
        real_kill()

    monkeypatch.setattr(proc, "terminate", lambda: steps.append("terminate"))
    monkeypatch.setattr(proc, "wait", wait)
    monkeypatch.setattr(proc, "kill", kill)
    client.shutdown()
    assert steps == ["wait", "terminate", "wait", "kill", "wait"]   # a moment to exit by itself, then the hard stops
    assert _ended(client) and client.pid is None


def test_shutdown_lets_a_worker_that_answered_end_by_itself(started, monkeypatch) -> None:
    """PB-05: the worker closes PoB after answering. ``terminate()`` right after the answer cut that short every time."""
    client = started({"shutdown": [["answer", {"shutting_down": True}], ["sleep", 0.3], ["exit", 0]]})
    proc = client.processes[0]
    terminated: list[bool] = []
    real_terminate = proc.terminate
    monkeypatch.setattr(proc, "terminate", lambda: terminated.append(True) or real_terminate())
    client.shutdown()
    assert terminated == []
    assert proc.returncode == 0 and client.pid is None


def test_shutdown_does_not_wait_for_a_call_in_flight(started, monkeypatch) -> None:
    """PB-05: quitting during a long Lua call used to wait for that call's whole timeout before even asking to stop."""
    monkeypatch.setattr(engine_module, "SHUTDOWN_TIMEOUT_S", SHORT_S)
    client = started({"slow": [["hang", None]]})
    errors: list[Exception] = []

    def call() -> None:
        try:
            client.request("slow")
        except WorkerUnhealthy as exc:
            errors.append(exc)

    caller = threading.Thread(target=call, name="slow-call")
    caller.start()
    _wait(lambda: client._lock.locked(), "the slow call to hold the worker")
    began = time.monotonic()
    client.shutdown()
    elapsed = time.monotonic() - began
    caller.join(SAFE_S)
    assert elapsed < SAFE_S / 3, f"shutdown waited {elapsed:.1f} s for the call in flight"
    assert not caller.is_alive() and len(errors) == 1, "the call in flight ends with WorkerUnhealthy"
    assert _ended(client) and client.pid is None


def test_a_started_worker_is_bound_to_the_life_of_this_process(started, monkeypatch) -> None:
    """PB-10: the worker goes into this process's kill-on-close job as soon as it exists."""
    bound: list[subprocess.Popen[str]] = []
    monkeypatch.setattr(engine_module, "end_with_this_process", lambda proc: bound.append(proc) or True)
    client = started()
    assert bound == client.processes
    client.shutdown()


# --- the worker's side: which id an answer carries ---------------------------------------------------------------------


def _serve(monkeypatch, lines: list[str], dispatch: Callable[[str], str], *, boot_error: Exception | None = None):
    """Run the real ``run_worker_stdio`` loop on these request lines with a scripted Lua host."""
    closed: list[bool] = []

    def boot() -> None:
        if boot_error is not None:
            raise boot_error

    host = SimpleNamespace(boot=boot, dispatch_json=dispatch, close=lambda: closed.append(True))
    monkeypatch.setattr(worker_module, "validate_pob_path", lambda _config: None)
    monkeypatch.setattr(worker_module, "WorkerSession", lambda _config: SimpleNamespace(host=host))
    out = io.StringIO()
    monkeypatch.setattr(worker_module.sys, "stdin", io.StringIO("".join(line + "\n" for line in lines)))
    monkeypatch.setattr(worker_module.sys, "stdout", out)
    monkeypatch.setattr(worker_module.sys, "stderr", io.StringIO())
    code = worker_module.run_worker_stdio(PobConfig(pob_path=Path(".")))
    return code, [json.loads(line) for line in out.getvalue().splitlines()], closed


def _bridge(line: str) -> str:
    request = json.loads(line)                              # an undecodable line raises, as the Lua host does
    if request["method"] == "break":
        raise WorkerUnhealthy("Lua error during dispatch: boom")
    result = {"shutting_down": True} if request["method"] == "shutdown" else {"method": request["method"]}
    return json.dumps({"id": request["id"], "ok": True, "result": result})


def test_the_worker_answers_every_line_once_and_echoes_the_id_also_when_the_bridge_breaks(monkeypatch) -> None:
    code, answers, closed = _serve(monkeypatch, [
        '{"id": 1, "method": "ping"}', "", '{"id": 2, "method": "break"}', "garbage", '{"id": 4, "method": "shutdown"}',
        '{"id": 5, "method": "ping"}',
    ], _bridge)
    assert code == 0 and closed == [True]
    assert [(answer["id"], answer["ok"]) for answer in answers] == [(1, True), (2, False), (None, False), (4, True)]
    assert answers[1]["error"]["code"] == "WORKER_UNHEALTHY" and "boom" in answers[1]["error"]["message"]
    assert answers[2]["error"]["code"] == "CALC_FAILED"     # not an engine error: the decoder's own exception


@pytest.mark.parametrize(("line", "answered_id"), [('{"id": 1, "method": "ping"}', 1), ("garbage", None)])
def test_a_worker_that_cannot_start_answers_the_first_request_with_the_reason(monkeypatch, line, answered_id) -> None:
    code, answers, closed = _serve(monkeypatch, [line], _bridge, boot_error=OSError("no lua51.dll"))
    assert code == 2 and closed == [True]
    (answer,) = answers
    assert answer["id"] == answered_id and answer["ok"] is False
    assert answer["error"]["code"] == "POB_BOOT_FAILED" and "no lua51.dll" in answer["error"]["message"]
