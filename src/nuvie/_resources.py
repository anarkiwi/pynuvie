"""Access to the data files bundled with the package (``nuvie/data``)."""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files


@cache
def data_bytes(name: str) -> bytes:
    """Contents of the bundled data file ``name``."""
    return (files("nuvie") / "data" / name).read_bytes()


@cache
def data_json(name: str):
    """The bundled JSON data file ``name``, parsed. The result is shared: do not mutate it."""
    return json.loads(data_bytes(name).decode("utf-8"))
