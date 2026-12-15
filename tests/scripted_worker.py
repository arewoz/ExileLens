"""A child process that speaks the PoB worker's JSON-lines protocol from a script (``tests/test_worker_client_protocol.py``).

``python -I -S scripted_worker.py <plan.json>``; standard library only, so it starts in milliseconds. The plan maps a method
name to the actions done when a request for it arrives, each ``[name, argument]``:

* ``answer`` -- ``{"id": <request id>, "ok": true, "result": argument}``; ``echo`` answers with the request's own params
* ``error`` -- the same with ``"ok": false, "error": argument``
* ``line`` -- the argument as it is, ``%ID%`` and ``%PREVIOUS_ID%`` replaced
* ``stderr`` -- the argument on stderr; ``close_stdin`` -- stop accepting requests; ``exit`` -- end with this code
* ``sleep`` -- wait this many seconds; ``hang`` -- do nothing until killed; ``chatter`` -- send ``line`` again and again until killed

``ping`` and ``shutdown`` answer like the real worker unless the plan says otherwise. Nothing here outlives a broken test:
``hang`` and ``chatter`` give up after ``MAX_LIFE_S``, and the loop ends when stdin closes.
"""

import json
import os
import sys
import time

MAX_LIFE_S = 60.0
DEFAULTS = {
    "ping": [["answer", {"pong": True}]],
    "shutdown": [["answer", {"shutting_down": True}], ["exit", 0]],
}


def _send(text):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _run(action, argument, request):
    request_id = request["id"]
    if action == "answer":
        _send(json.dumps({"id": request_id, "ok": True, "result": argument}, ensure_ascii=False))
    elif action == "echo":
        _send(json.dumps({"id": request_id, "ok": True, "result": request["params"]}))
    elif action == "error":
        _send(json.dumps({"id": request_id, "ok": False, "error": argument}))
    elif action == "line":
        _send(argument.replace("%ID%", str(request_id)).replace("%PREVIOUS_ID%", str(request_id - 1)))
    elif action == "stderr":
        sys.stderr.write(argument + "\n")
        sys.stderr.flush()
    elif action == "close_stdin":
        os.close(0)
    elif action == "exit":
        os._exit(argument)
    elif action == "sleep":
        time.sleep(float(argument))
    elif action in ("hang", "chatter"):
        end = time.monotonic() + MAX_LIFE_S
        while time.monotonic() < end:
            if action == "chatter":
                _run("line", argument, request)
            time.sleep(0.01)
        os._exit(99)
    else:
        raise ValueError(action)


def main():
    with open(sys.argv[1], encoding="utf-8") as stream:
        plan = {**DEFAULTS, **json.load(stream)}
    for line in sys.stdin:
        request = json.loads(line)
        for action, argument in plan[request["method"]]:
            _run(action, argument, request)


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    main()
