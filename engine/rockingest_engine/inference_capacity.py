"""How many native inference calls run at once: one setting for every place that counts them.

Provider admission, the inference lanes, interpretation scheduling, the source-order gate and the
DBOS inference queue each held their own copy of 2; they must agree, or one of them admits work the
others think has no slot. ROCKINGEST_INFERENCE_SLOTS (runtime.env, passed by compose.engine.yaml)
sets it; the default stays 2. A trial of 3 slots within the two inference workers (2026-11-20) is an
env flip, and so is its revert. Bounded, so a typo can never lift the limit.
"""
import os

DEFAULT = 2
MAXIMUM = 4
# The two inference worker services (inference-a, inference-b) share the slots.
WORKERS = 2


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
