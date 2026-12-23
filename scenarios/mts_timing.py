"""Monotonic Jenkins timings. Never log field values, URLs or exception messages."""
from contextlib import contextmanager
from time import monotonic


@contextmanager
def timed(stage):
    start = monotonic()
    print(f"  [TIMING] start {stage}", flush=True)
    outcome = "end"
    try:
        yield
    except BaseException as exc:
        outcome = type(exc).__name__
        raise
    finally:
        elapsed = round((monotonic() - start) * 1000)
        print(f"  [TIMING] {outcome} {stage} elapsed_ms={elapsed}", flush=True)
