"""Stranded stubs: dead radial bays folded into the bus they hang from (a PSS/E export convention).

A bay switched off at its breaker -- busbar, closed disconnector, **open breaker**, closed
disconnector, generator -- is a bus of its own under the IEC rule, and an island of its own. That is
topologically right, but power-flow solvers read each such bus as islanded (PSS/E type 4) and
complain; the Cascadia recording has ~80 of them. So the stub's nodes join the bus it hangs from, and
its equipment is set out of service instead.

A bus is a **stub** when everything on it is one of:

- a Connector (Junction, BusbarSection). Every node in a PSM export carries a Junction, so a
  connector says nothing about whether a bus is real;
- a Switch, provided every switch leading off the bus is open;
- single-terminal equipment: a generator, load, shunt compensator or inverter.

A line, a transformer, or a closed (retained) switch to another bus makes it a real bus.

Stubs joined by open switches are one cluster (a node between two open switches is a stub too). A
cluster that reaches **exactly one** real bus across its open switches is radial, and folds into it.
One that reaches none or several is left alone and logged: folding it would have to pick a side.
That rule is what keeps a genuinely split bus apart. An energized section always holds a branch, and
a dead section between two open couplers reaches two buses, so neither one folds.

**Service state, both directions.** ``inService`` is the real-time state (``normallyInService`` is the
planning case), and the PSS/E export writes status 0 from it. :func:`strand` sets a folded unit
``inService=False`` and records that with an ``SvStatus(inService=False)`` -- CIM's state variable for
"out of service as a result of topology processing". :func:`release_stranded` runs first on every
rebuild: each unit an SvStatus took out goes back to ``inService=True`` and the SvStatus is deleted,
so a closed breaker brings its unit back, and a bay still open is stranded again.

A unit that is already out of service is not touched and gets no SvStatus, so a rebuild never puts it
back: that state belongs to the data. (The Cascadia recording ships 146 cold-load NonConformLoads out
of service on live buses; resetting every unit to True would switch all of them on.) Like the other
state variables, every SvStatus belongs to this processor and is deleted on a rebuild.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from cimtopology.cim18.index import ModelIndex, label
from cimtopology.cim18.switching import is_open

if TYPE_CHECKING:
    from cimgraph.models import GraphModel

_log = logging.getLogger(__name__)


def strand(model: GraphModel, units: list) -> None:
    """Take each unit out of service, recorded with an ``SvStatus`` so a rebuild can put it back.

    A unit already out of service is left alone, with no SvStatus: :func:`release_stranded` must not
    put it back in service.
    """
    cim = model.cim
    for unit in units:
        if unit.inService is False:
            continue
        unit.inService = False
        status = cim.SvStatus(inService=False, ConductingEquipment=unit)
        status.uuid()
        unit.SvStatus.append(status)
        model.add_to_graph(status)


def release_stranded(model: GraphModel) -> None:
    """Undo :func:`strand`: each unit an SvStatus took out goes back in service, and every SvStatus is deleted."""
    cim = model.cim
    for status in list(model.graph.get(cim.SvStatus, {}).values()):
        unit = status.ConductingEquipment
        if status.inService is False and unit is not None:
            unit.inService = True
        model.delete(status)


def fold_stranded_stubs(index: ModelIndex, roots: list[int], cim) -> list:
    """Re-root every radial stub cluster onto the bus it hangs from, in place in *roots*.

    *roots* maps each LinkNet node to the node that roots its bus (``bus_roots``). Returns the
    single-terminal equipment of the folded stubs, for :func:`strand`.
    """
    members: dict[int, list[int]] = {}
    for node in range(1, index.linknet.node_count + 1):
        members.setdefault(roots[node], []).append(node)

    neighbours: dict[int, set[int]] = {}
    """stub root -> the roots of the buses across its open switches"""
    for root, nodes in members.items():
        found = _stub_neighbours(index, roots, root, nodes, cim)
        if found is not None:
            neighbours[root] = found

    stranded = []
    seen: set[int] = set()
    for start in neighbours:
        if start in seen:
            continue
        seen.add(start)
        cluster, real, queue = [], set(), [start]
        while queue:
            root = queue.pop()
            cluster.append(root)
            for other in neighbours[root]:
                if other not in neighbours:
                    real.add(other)
                elif other not in seen:
                    seen.add(other)
                    queue.append(other)
        if len(real) != 1:
            _log.info(f"stub at {label(index.nodes[start])} reaches {len(real)} buses across open switches; "
                      f"left as its own bus")
            continue
        [target] = real
        for root in cluster:
            for node in members[root]:
                roots[node] = target
                stranded += _shunts(index, node, cim)
    return stranded


def _stub_neighbours(index: ModelIndex, roots: list[int], root: int, nodes: list[int], cim) -> set[int] | None:
    """The buses across this bus's open switches if it is a stub, else None."""
    linknet = index.linknet
    found: set[int] = set()
    for node in nodes:
        for terminal in linknet.terminals(node):
            number = linknet.terminal_equipment[terminal]
            equipment = index.equipment[number]
            ends = linknet.equipment_terminals[number]
            if isinstance(equipment, cim.Connector) or (len(ends) == 1 and not isinstance(equipment, cim.Switch)):
                continue
            if not isinstance(equipment, cim.Switch):
                return None
            others = {roots[linknet.terminal_node[end]] for end in ends} - {root}
            if others and not is_open(equipment):
                return None
            found |= others
    return found


def _shunts(index: ModelIndex, node: int, cim) -> list:
    """The single-terminal equipment on *node*, connectors excepted."""
    linknet = index.linknet
    shunts = []
    for terminal in linknet.terminals(node):
        number = linknet.terminal_equipment[terminal]
        equipment = index.equipment[number]
        if len(linknet.equipment_terminals[number]) == 1 and not isinstance(equipment, (cim.Connector, cim.Switch)):
            shunts.append(equipment)
    return shunts
