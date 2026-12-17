"""Residue contacts and breadth-first expansion from visible contact endpoints."""

from collections import defaultdict
from itertools import product
from math import floor


def network_depth(value):
    """Parse the number of extra contact steps, or all reachable steps."""
    if str(value).lower() == "all":
        return "all"
    if not str(value).isascii() or not str(value).isdigit():
        raise ValueError("Choose a non-negative number of interaction steps or all")
    return int(value)


def _nearby_stacks(left, right):
    from .view_geometry import STACKING_CUTOFF, stacking_pairs

    # Index ring centers so a full molecule never needs an all-pairs ring scan.
    def cell(center):
        return tuple(floor(x / STACKING_CUTOFF) for x in center)

    cells = defaultdict(list)
    for ring in right:
        cells[cell(ring[0])].append(ring)
    for ring in left:
        neighbors = product(*(range(i - 1, i + 2) for i in cell(ring[0])))
        candidates = (other for key in neighbors for other in cells.get(key, ()))
        yield from stacking_pairs([ring], candidates)


def _edges(model, sites, typed, stacking, first, second):
    """Keep atom identities for both ends, including whole rings for π contacts."""
    from .view_geometry import aromatic_rings

    if typed:
        bonded = {tuple(sorted(model.atom[i].index for i in bond.index)) for bond in model.bond}
        for kind, pairs in typed.items():
            for a, b in pairs - bonded:
                if sites[a] != sites[b]:
                    yield kind, (a,), (b,), None
    if not stacking:
        return
    rings = list(aromatic_rings(model))
    left = (ring for ring in rings if first.intersection(ring[2]))
    right = (ring for ring in rings if second.intersection(ring[2]))
    seen = set()
    for a, b, a_ids, b_ids in _nearby_stacks(left, right):
        key = tuple(sorted((tuple(sorted(a_ids)), tuple(sorted(b_ids)))))
        if sites[a_ids[0]] != sites[b_ids[0]] and key not in seen:
            seen.add(key)
            yield "pi_stacks", a_ids, b_ids, (a, b)


def _reachable(edges, sites, seeds, backbone, depth):
    # A backbone endpoint may be visible, but cannot receive or relay a step.
    frontier = {sites[i] for i in seeds - backbone if i in sites}
    if not frontier:
        return
    adjacency = defaultdict(list)
    for number, edge in enumerate(edges):
        _, first, second, _ = edge
        for start, end in ((first, second), (second, first)):
            if backbone.isdisjoint(start):
                adjacency[sites[start[0]]].append((number, edge, end))
    visited, emitted = set(), set()
    step = 0
    while frontier and (depth == "all" or step < depth):
        visited.update(frontier)
        following = set()
        for site in frontier:
            for number, edge, end in adjacency.get(site, ()):
                if number not in emitted:
                    emitted.add(number)
                    yield edge
                if backbone.isdisjoint(end):
                    following.add(sites[end[0]])
        frontier = following - visited
        step += 1


def _stack_key(points):
    return tuple(sorted(tuple(point) for point in points))


def residue_contacts(model, first, second, typed, stacking, *, base=None, seeds=None,
                     backbone=None, depth=0):
    """Collect unique polar, ionic and stacking contacts, optionally extending a base view."""
    from .view_geometry import residue_key

    sites = {atom.index: residue_key(atom)[:3] for atom in model.atom}
    edges = _edges(model, sites, typed, stacking, first, second)
    if base is None:
        coords = {atom.index: atom.coord for atom in model.atom}
        endpoints, polar, salts, stacks = set(), set(), set(), {}
    else:
        coords, endpoints, polar, salts, pi = base
        coords, endpoints, polar, salts = dict(coords), set(endpoints), set(polar), set(salts)
        stacks = {_stack_key(pair): pair for pair in pi}
        edges = _reachable(edges, sites, seeds, backbone, depth)
    for kind, left, right, points in edges:
        endpoints.update(left)
        endpoints.update(right)
        if kind == "pi_stacks":
            stacks.setdefault(_stack_key(points), points)
        elif kind == "salt_bridges":
            salts.add((left[0], right[0]))
        else:
            polar.add((left[0], right[0]))
    if base is not None:
        coords.update((atom.index, atom.coord) for atom in model.atom if atom.index in endpoints)
    return coords, endpoints, polar, salts, list(stacks.values())
