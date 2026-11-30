"""Shared IR tree-manipulation utilities.

Used by transform passes that need to substitute nodes without mutating the
frozen dataclass tree.  Every transform works the same way:

1. Walk the tree and collect ``{id(node): replacement}`` pairs.
2. Call :func:`replace_nodes` to rebuild the tree with substitutions applied.

Both functions are pure and return new objects — the original tree is never
modified.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping

from mkdocs_to_confluence.ir.nodes import IRNode

# A replacement is either a single node, or a tuple of nodes spliced into the
# parent's sequence in place of the original (e.g. a link unwrapped to its text).
Replacement = IRNode | tuple[IRNode, ...]


def replace_nodes(
    nodes: tuple[IRNode, ...],
    replacements: Mapping[int, Replacement],
) -> tuple[IRNode, ...]:
    """Recursively rebuild *nodes*, substituting entries from *replacements*.

    A tuple replacement is spliced into the sequence, and its own nodes are
    rebuilt with the same *replacements*.
    """
    result: list[IRNode] = []
    for node in nodes:
        if id(node) in replacements:
            replacement = replacements[id(node)]
            if isinstance(replacement, tuple):
                result.extend(replace_nodes(replacement, replacements))
            else:
                result.append(replacement)
            continue
        result.append(_rebuild(node, replacements))
    return tuple(result)


def _rebuild(node: IRNode, replacements: Mapping[int, Replacement]) -> IRNode:
    """Return *node* with any matching descendants replaced."""
    changes: dict[str, object] = {}
    for field in dataclasses.fields(node):
        value = getattr(node, field.name)
        if isinstance(value, IRNode):
            # A single-node field cannot take a spliced tuple; rebuild instead.
            candidate = replacements.get(id(value))
            replaced = (
                candidate
                if isinstance(candidate, IRNode)
                else _rebuild(value, replacements)
            )
            if replaced is not value:
                changes[field.name] = replaced
        elif isinstance(value, tuple) and any(isinstance(item, IRNode) for item in value):
            rebuilt = replace_nodes(value, replacements)
            if rebuilt is not value:
                changes[field.name] = rebuilt
        elif isinstance(value, tuple) and any(
            isinstance(item, tuple) and any(isinstance(x, IRNode) for x in item)
            for item in value
        ):
            # tuple[tuple[IRNode, ...], ...] e.g. DefinitionItem.definitions
            new_outer: list[tuple[IRNode, ...]] = []
            changed = False
            for item in value:
                if isinstance(item, tuple) and any(isinstance(x, IRNode) for x in item):
                    new_item = replace_nodes(item, replacements)
                    new_outer.append(new_item)
                    changed = changed or new_item is not item
                else:
                    new_outer.append(item)
            if changed:
                changes[field.name] = tuple(new_outer)
    if changes:
        return dataclasses.replace(node, **changes)
    return node
