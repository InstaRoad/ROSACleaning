"""The restricted unpickler, for the adjacency pickles.

A pickle can name any importable callable and run it while it loads. The
adjacency graphs need only ``dict``, ``list``, ``tuple``, ``float`` and
``int``, and pickle builds all of those without importing anything. So the
unpickler refuses every import, which stops a payload before it can run, and
then rejects any other type in the result.
"""

import io
import pickle
from pathlib import Path
from typing import Any

from rosa_contract.errors import ContractError, UnsafePickleError

ALLOWED_TYPES = (dict, list, tuple, float, int)

Node = tuple[float, float]
Adjacency = dict[Node, list[Node]]


class RestrictedUnpickler(pickle.Unpickler):
    """An unpickler whose ``load`` returns only ``ALLOWED_TYPES``.

    Raises ``UnsafePickleError`` on any other type, before any code it names runs.
    """

    def find_class(self, module: str, name: str) -> Any:
        raise UnsafePickleError(f"pickle refers to {module}.{name}; only {_allowed()} are allowed")

    def persistent_load(self, pid: Any) -> Any:
        raise UnsafePickleError("pickle holds a persistent reference")

    def load(self) -> Any:
        obj = super().load()
        _check_types(obj)
        return obj


def load_pickle(path: str | Path) -> Any:
    """Load the pickle at ``path`` with the ``RestrictedUnpickler``."""
    return RestrictedUnpickler(io.BytesIO(Path(path).read_bytes())).load()


def load_adjacency(path: str | Path) -> Adjacency:
    """Load an adjacency pickle: a dict of node to its list of neighbour nodes.

    A node is an ``(x, y)`` tuple in tile pixel coordinates. Raises
    ``UnsafePickleError`` for a disallowed type and ``ContractError`` for any
    other shape.
    """
    adj = load_pickle(path)
    if not isinstance(adj, dict):
        raise ContractError(f"adjacency is a {type(adj).__name__}, expected a dict")
    for node, neighbours in adj.items():
        if not _is_node(node):
            raise ContractError(f"adjacency key {node!r} is not an (x, y) node")
        if not isinstance(neighbours, list) or not all(_is_node(n) for n in neighbours):
            raise ContractError(f"neighbours of {node!r} are not a list of (x, y) nodes")
    return adj


def _is_node(value: Any) -> bool:
    return isinstance(value, tuple) and len(value) == 2 and all(type(v) in (float, int) for v in value)


def _allowed() -> str:
    return ", ".join(t.__name__ for t in ALLOWED_TYPES)


def _check_types(obj: Any) -> None:
    stack, seen = [obj], set()
    while stack:
        value = stack.pop()
        if type(value) not in ALLOWED_TYPES:
            raise UnsafePickleError(f"pickle holds a {type(value).__name__}; only {_allowed()} are allowed")
        if id(value) in seen:
            continue
        seen.add(id(value))
        if isinstance(value, dict):
            stack.extend(value.keys())
            stack.extend(value.values())
        elif isinstance(value, (list, tuple)):
            stack.extend(value)
