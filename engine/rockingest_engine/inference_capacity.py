"""How many native inference calls run at once: one setting for every place that counts them.

Provider admission, the inference lanes, interpretation scheduling, the source-order gate and the
DBOS inference queue each held their own copy of 2; they must agree, or one of them admits work the
others think has no slot. ROCKINGEST_INFERENCE_SLOTS (runtime.env, passed by compose.engine.yaml)
sets it; the default stays 2, and it can only lower it (see MAXIMUM). Bounded, so a typo can never lift the limit.
"""
import os

DEFAULT = 2
# The two inference worker services (inference-a, inference-b) share the slots.
WORKERS = 2
# One call per worker at most. After every call a worker kills every process of its one child UID
# (codex_environment.require_child_uid_reaped, a security boundary), so a second call in the same
# worker had its client SIGKILLed whenever the first finished (rc=-9, the 3-slot trial, 2026-11-20
# 05:23). More slots need more worker containers, or a child UID per concurrent call.
# It is also the sandbox boundary (sidecar-e7, 2026-11-21): two calls in one worker would share a child UID and /tmp, and
# the Grok client could then read the other call's temporary subscription home. Raising it needs train 18's read denials
# proven by probe calls first, never an environment value alone.
MAXIMUM = WORKERS


def slots(environ=None):
    value = (os.environ if environ is None else environ).get('ROCKINGEST_INFERENCE_SLOTS', '')
    try:
        return min(MAXIMUM, max(1, int(value)))
    except ValueError:
        return DEFAULT


def worker_concurrency(total, workers=WORKERS):
    """Calls one worker may run: enough that the workers together can fill every slot."""
    return max(1, -(-total // workers))


SLOTS = slots()
