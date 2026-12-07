"""
processing_log.py
=================
Collects plain-language descriptions of the processing steps applied to one
data file, for the "Processing" section of the data release report.

read_and_standardize() calls start() for a file; each processing function
then calls record() with its stock description (a module-level
PROCESSING_DESCRIPTION constant kept next to the code it describes) plus any
details from the run; write_dataset() calls finish() and saves the entries
to the ResultsStore.

record() is a no-op when no log is active, so instrumented functions still
work when called outside the pipeline.

This module has no imports so both datacleansing and qckit can use it
without circular-import risk.
"""

_active = None   # {"dataset": str, "steps": [dict, ...]} while a file is being processed


def start(dataset):
    """Begin a fresh log for *dataset*, discarding any unfinished log."""
    global _active
    _active = {"dataset": dataset, "steps": []}


def record(key, text, detail=None):
    """
    Add a step to the active log.

    key (str):    Identifies the step type, so the same step run on several
                  files is merged into one bullet in the report.
    text (str):   Stock description of what the step does.
    detail (str): Optional run-specific details (counts, field names).
    """
    if _active is None:
        return
    _active["steps"].append({"key": key, "text": text, "detail": detail})


def finish():
    """Return the active log's steps and clear it."""
    global _active
    steps = _active["steps"] if _active is not None else []
    _active = None
    return steps
