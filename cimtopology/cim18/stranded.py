"""Stranded stubs: dead radial bays, and the one bus each hangs from.

A bay switched off at its breaker -- busbar, closed disconnector, **open breaker**, closed
disconnector, generator -- is a bus of its own under the IEC rule, and an island of its own, with
nothing to energize it. Power-flow solvers read each such bus as islanded (PSS/E type 4) and
complain; the Cascadia recording has ~80 of them.

**The bus stays a bus.** A stub keeps its own TopologicalNode: it is a separate electrical node, and
its sensors say so. Every node in a PSM export carries a Junction with its own voltage sensor, so a
stub folded into the live bus would put its 0 V reading on that bus's SvVoltage next to the live
one (0.1.2a3 did, and cimgraph's ``apply_measurements`` rightly refused the disagreement). Folding
the stub into its host is a PSS/E convention, so the RAW exporter does it, with :func:`stub_hosts`.

A bus is a **stub** when everything on it is one of:

- a Connector (Junction, BusbarSection). Every node in a PSM export carries a Junction, so a
  connector says nothing about whether a bus is real;
- a Switch, provided every switch leading off the bus is open;
- single-terminal equipment: a generator, load, shunt compensator or inverter.

A line, a transformer, or a closed (retained) switch to another bus makes it a real bus.

Stubs joined by open switches are one cluster (a node between two open switches is a stub too). A
cluster that reaches **exactly one** real bus across its open switches is radial, and that bus is
its host. One that reaches none or several has no host and is logged: folding it would have to pick
a side. That rule is what keeps a genuinely split bus apart. An energized section always holds a
branch, and a dead section between two open couplers reaches two buses, so neither one is a stub.

**Service state, both directions.** ``inService`` is the real-time state (``normallyInService`` is the
planning case), and the PSS/E export writes status 0 from it. :func:`strand` sets each unit of a
hosted stub ``inService=False`` and records that with an ``SvStatus(inService=False)`` -- CIM's
state variable for "out of service as a result of topology processing". :func:`release_stranded`
runs first on every rebuild: each unit an SvStatus took out goes back to ``inService=True`` and the
SvStatus is deleted, so a closed breaker brings its unit back, and a bay still open is stranded again.

A unit that is already out of service is not touched and gets no SvStatus, so a rebuild never puts it
back: that state belongs to the data. (The Cascadia recording ships 146 cold-load NonConformLoads out
of service on live buses; resetting every unit to True would switch all of them on.) Like the other
state variables, every SvStatus belongs to this processor and is deleted on a rebuild.

Stubs are found from the TopologicalNodes as built, through ``TopologicalNode.Terminal``, so
:func:`stub_hosts` works on any model with buses: node-breaker, bus-branch (where it finds none) or
a mix of the two, as the RAW exporter meets them.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from cimtopology.cim18.index import label
from cimtopology.cim18.switching import is_open

if TYPE_CHECKING:
    from cimgraph.models import GraphModel

_log = logging.getLogger(__name__)


def stub_hosts(model: GraphModel) -> dict:
    """Stranded stub TopologicalNode -> the one real bus it hangs from.

    The stubs are found from the buses the model holds (``build_topological_nodes``), so the answer
    matches its TopologicalNodes even if a switch has moved since.
    """
    cim = model.cim
    neighbours = {}
    """stub -> the buses across its open switches"""
    for bus in model.graph.get(cim.TopologicalNode, {}).values():
        found = _stub_neighbours(bus, cim)
        if found is not None:
            neighbours[bus] = found

    hosts = {}
    seen = set()
    for start in neighbours:
        if start in seen:
            continue
        seen.add(start)
        cluster, real, queue = [], set(), [start]
        while queue:
            stub = queue.pop()
            cluster.append(stub)
            for other in neighbours[stub]:
                if other not in neighbours:
                    real.add(other)
                elif other not in seen:
                    seen.add(other)
                    queue.append(other)
        if len(real) != 1:
            _log.info(f"stub {label(start)} reaches {len(real)} buses across open switches; no host")
            continue
        [host] = real
        for stub in cluster:
            hosts[stub] = host
    return hosts


def stranded_units(model: GraphModel) -> list:
    """The single-terminal equipment on every hosted stub: the units a dead bay cuts off."""
    cim = model.cim
    units = []
    for stub in stub_hosts(model):
        for terminal in stub.Terminal:
            if _is_unit(terminal.ConductingEquipment, cim):
                units.append(terminal.ConductingEquipment)
    return units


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


def _stub_neighbours(bus, cim) -> set | None:
    """The buses across this bus's open switches if it is a stub, else None."""
    found = set()
    for terminal in bus.Terminal:
        equipment = terminal.ConductingEquipment
        if isinstance(equipment, cim.Connector) or _is_unit(equipment, cim):
            continue
        if not isinstance(equipment, cim.Switch):
            return None
        others = {end.TopologicalNode for end in equipment.Terminals} - {bus}
        if others and not is_open(equipment):
            return None
        found |= others
    return found


def _is_unit(equipment, cim) -> bool:
    """Single-terminal equipment other than a connector or switch: a generator, load, shunt or inverter."""
    return len(equipment.Terminals) == 1 and not isinstance(equipment, (cim.Connector, cim.Switch))
