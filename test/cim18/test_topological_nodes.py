"""TopologicalNodes (IEC 61970-301: closed, non-retained switches merge) and bus numbers."""
import pytest

from cimtopology.cim18 import build_topological_nodes, number_buses, stub_hosts


def _buses(model) -> list[list[str]]:
    """Each TopologicalNode as the sorted mRIDs of its ConnectivityNodes."""
    return sorted(sorted(node.mRID for node in bus.ConnectivityNodes)
                  for bus in model.graph[model.cim.TopologicalNode].values())


def _equipment(model, mrid):
    return model.find_by_mRID(mrid)


# --- IEEE13_CDPSM ------------------------------------------------------------------------------

def test_ieee13_closed_switches_merge_their_nodes(ieee13):
    build_topological_nodes(ieee13)
    buses = _buses(ieee13)
    assert len(ieee13.graph[ieee13.cim.ConnectivityNode]) == 22 and len(buses) == 17
    merged = [bus for bus in buses if len(bus) > 1]
    assert merged == [['632', 'mid'], ['633', 'xf1'], ['650', 'brkr'], ['671', '692'], ['684', 'tap']]


def test_an_open_switch_splits_its_bus(ieee13):
    _equipment(ieee13, 'sw_sect1').open = True
    build_topological_nodes(ieee13)
    buses = _buses(ieee13)
    assert len(buses) == 18 and ['684'] in buses and ['tap'] in buses


def test_open_falls_back_to_normal_open(ieee13):
    switch = _equipment(ieee13, 'sw_sect1')
    switch.open, switch.normalOpen = None, True
    build_topological_nodes(ieee13)
    assert len(_buses(ieee13)) == 18


def test_every_association_is_written_both_ways_and_nothing_floats(ieee13):
    cim = ieee13.cim
    build_topological_nodes(ieee13)
    for node in ieee13.graph[cim.ConnectivityNode].values():
        bus = node.TopologicalNode
        assert bus is not None and any(n is node for n in bus.ConnectivityNodes)
        for terminal in node.Terminals:
            assert terminal.TopologicalNode is bus and any(t is terminal for t in bus.Terminal)
    for bus in ieee13.graph[cim.TopologicalNode].values():
        assert any(b is bus for b in bus.ConnectivityNodeContainer.TopologicalNode)


def test_every_bus_gets_its_base_voltage(ieee13):
    cim = ieee13.cim
    build_topological_nodes(ieee13)
    volts = {bus.mRID: float(bus.BaseVoltage.nominalVoltage) for bus in ieee13.graph[cim.TopologicalNode].values()}
    assert volts['tn_sourcebus'] == 115e3 and volts['tn_650z'] == 13.2e3
    assert volts['tn_634'] == 480 and volts['tn_house'] == 240 and volts['tn_675'] == 4160


def test_conflicting_base_voltages_on_one_bus_raise(ieee13):
    cim = ieee13.cim
    [low] = [base for base in ieee13.graph[cim.BaseVoltage].values() if base.mRID == 'bv_480v']
    _equipment(ieee13, 'ln_684611').BaseVoltage = low
    with pytest.raises(ValueError, match='both'):
        build_topological_nodes(ieee13)


def test_rebuilding_replaces_the_old_topology(ieee13):
    """cim17 defect A: topology already in the model (here one-sided) was kept and nothing was rebuilt."""
    cim = ieee13.cim
    stale = cim.TopologicalNode(name='stale')
    first_terminal = next(iter(ieee13.graph[cim.Terminal].values()))
    first_terminal.TopologicalNode = stale
    ieee13.add_to_graph(stale)
    build_topological_nodes(ieee13)
    first = _buses(ieee13)
    build_topological_nodes(ieee13)
    assert _buses(ieee13) == first and len(first) == 17
    in_graph = {id(bus) for bus in ieee13.graph[cim.TopologicalNode].values()}
    assert all(id(t.TopologicalNode) in in_graph for t in ieee13.graph[cim.Terminal].values())


def test_every_bus_gets_one_empty_sv_voltage_and_one_sv_injection(ieee13):
    """This module owns a bus's state variables: it creates them, because nothing else can.

    Neither class has any reference field but ``TopologicalNode``, so neither can be written before
    the buses exist. They are created **empty** -- this slice owns the association, not the solved
    value -- and one per bus, because ``get_node_voltage`` raises on a bus holding two balanced
    ``SvVoltage``s.
    """
    cim = ieee13.cim
    buses = build_topological_nodes(ieee13)
    assert len(buses) == 17
    assert len(ieee13.graph[cim.SvVoltage]) == 17
    assert len(ieee13.graph[cim.SvInjection]) == 17
    for bus in buses:
        [voltage] = bus.SvVoltage
        [injection] = bus.SvInjection
        assert voltage.TopologicalNode is bus and injection.TopologicalNode is bus
        assert voltage.v is None and voltage.angle is None
        assert injection.pInjection is None and injection.qInjection is None


def test_a_rebuild_takes_the_state_variables_with_the_buses(ieee13):
    """An SvVoltage is a state variable *of a bus*, so it cannot outlive the bus it was solved for.

    ``model.delete()`` alone leaves them behind: ``TopologicalNode.SvVoltage`` is a declared field,
    so deleting a node only *nulls* the SvVoltage's reference and the object stays in the graph
    holding a voltage that belongs to no bus. Measured on a 2,678-node node-breaker model before this
    was fixed: all 2,678 SvVoltages survived a rebuild to 280 buses, none of them referencing a live
    bus, and ``get_node_voltage`` then returned None for all 280 real buses -- a PSS/E export reads
    its bus voltages through that getter, so a solved case vanished with no exception raised.

    So a rebuild **replaces** the state variables rather than accumulating them: the count stays at
    one per bus however many times it runs, and the solved values a caller wrote are gone with the
    buses they were solved against.
    """
    cim = ieee13.cim
    build_topological_nodes(ieee13)
    solved = [bus.SvVoltage[0] for bus in ieee13.graph[cim.TopologicalNode].values()]
    for voltage in solved:
        voltage.v, voltage.angle = 1.0, 0.0

    build_topological_nodes(ieee13)

    assert len(ieee13.graph[cim.SvVoltage]) == 17, 'one per bus, not two rebuilds worth'
    assert len(ieee13.graph[cim.SvInjection]) == 17
    assert len(ieee13.graph[cim.TopologicalNode]) == 17
    live = {id(v) for v in ieee13.graph[cim.SvVoltage].values()}
    assert not any(id(v) in live for v in solved), "a bus's solved voltage must not outlive the rebuild"
    assert all(bus.SvVoltage[0].v is None for bus in ieee13.graph[cim.TopologicalNode].values())


def test_a_rebuild_clears_sv_objects_a_caller_added(ieee13):
    """An extra ``Sv*`` object from anywhere else goes too: ``clear_topology`` sweeps the class.

    The builder writes one of each per bus, but a case importer or an incoming file may carry more.
    Clearing is by class rather than by walking each bus's lists, so an orphan already in the graph
    (one whose ``TopologicalNode`` is unset, which ``delete()`` would leave behind) is removed as well.
    """
    cim = ieee13.cim
    build_topological_nodes(ieee13)
    orphan = cim.SvVoltage(v=2.0)
    orphan.uuid()
    ieee13.add_to_graph(orphan)
    extra = cim.SvInjection(pInjection=1.0)
    extra.uuid()
    ieee13.add_to_graph(extra)
    assert len(ieee13.graph[cim.SvVoltage]) == 18 and len(ieee13.graph[cim.SvInjection]) == 18

    build_topological_nodes(ieee13)

    assert len(ieee13.graph[cim.SvVoltage]) == 17 and len(ieee13.graph[cim.SvInjection]) == 17
    assert id(orphan) not in {id(v) for v in ieee13.graph[cim.SvVoltage].values()}
    assert id(extra) not in {id(i) for i in ieee13.graph[cim.SvInjection].values()}


def test_feeder_buses_are_not_numbered(ieee13):
    build_topological_nodes(ieee13)
    assert number_buses(ieee13) == 0


# --- the node-breaker substation (test/test_models/node_breaker_substation.cimtbl) --------------

def _hosts(model) -> dict[str, str]:
    """Stub bus mRID -> host bus mRID."""
    return {stub.mRID: host.mRID for stub, host in stub_hosts(model).items()}


def test_node_breaker_buses(node_breaker):
    build_topological_nodes(node_breaker)
    assert _buses(node_breaker) == [['far'], ['g1'], ['j1', 'j2', 'n1'], ['n2', 't1'], ['n3', 't2'], ['n4']]


def test_a_retained_breaker_does_not_merge(node_breaker):
    """CB_COUPLER is closed but retained, so BB1 and BB2 stay two buses; unretained, it merges them.
    BB4's two open breakers then reach one bus, so the spare section becomes a stub hosted by it."""
    _equipment(node_breaker, 'cb_coupler').retained = False
    build_topological_nodes(node_breaker)
    assert ['j1', 'j2', 'n1', 'n2', 't1'] in _buses(node_breaker)
    assert _hosts(node_breaker)['tn_n4'] == _equipment(node_breaker, 'n1').TopologicalNode.mRID


def test_a_generator_stranded_behind_an_open_breaker_goes_out_of_service(node_breaker):
    """CB_G cuts G1 off radially: G1 goes out of service (PSS/E status 0), and BB3's bus is its host."""
    build_topological_nodes(node_breaker)
    assert _equipment(node_breaker, 'g1m').inService is False
    assert _hosts(node_breaker) == {'tn_g1': 'tn_t2'}


def test_a_stub_keeps_its_own_bus(node_breaker):
    """The stub is a separate electrical node, so its voltage sensor must not land on the live bus
    (0.1.2a3 folded it in, and a dead bay's 0 V clashed with the busbar's reading)."""
    build_topological_nodes(node_breaker)
    stub = _equipment(node_breaker, 'g1').TopologicalNode
    assert stub is not _equipment(node_breaker, 'n3').TopologicalNode
    assert len(stub.SvVoltage) == 1 and stub.SvVoltage[0] is not _equipment(node_breaker, 'n3').TopologicalNode.SvVoltage[0]


def test_the_stranding_is_recorded_with_an_sv_status(node_breaker):
    build_topological_nodes(node_breaker)
    build_topological_nodes(node_breaker)
    [status] = node_breaker.graph[node_breaker.cim.SvStatus].values()
    generator = _equipment(node_breaker, 'g1m')
    assert status.inService is False and status.ConductingEquipment is generator
    assert generator.SvStatus == [status]


def test_closing_the_breaker_puts_the_generator_back_in_service(node_breaker):
    """Closed, CB_G merges G1 by the IEC rule, and the rebuild releases the unit it took out."""
    build_topological_nodes(node_breaker)
    _equipment(node_breaker, 'cb_g').open = False
    build_topological_nodes(node_breaker)
    generator = _equipment(node_breaker, 'g1m')
    assert ['g1', 'n3', 't2'] in _buses(node_breaker)
    assert generator.inService is True
    assert generator.SvStatus == [] and not node_breaker.graph.get(node_breaker.cim.SvStatus)
    assert _hosts(node_breaker) == {}


def test_a_unit_out_of_service_in_the_data_stays_out(node_breaker):
    """Stranding leaves G1 alone and records nothing, so closing the breaker does not switch it on."""
    generator = _equipment(node_breaker, 'g1m')
    generator.inService = False
    build_topological_nodes(node_breaker)
    assert not node_breaker.graph.get(node_breaker.cim.SvStatus)
    _equipment(node_breaker, 'cb_g').open = False
    build_topological_nodes(node_breaker)
    assert generator.inService is False


def test_a_closed_retained_breaker_does_not_strand_its_generator(node_breaker):
    """Retained and closed, CB_G keeps G1 a bus of its own, but G1 is energized, so it is no stub."""
    breaker = _equipment(node_breaker, 'cb_g')
    breaker.open, breaker.retained = False, True
    build_topological_nodes(node_breaker)
    assert ['g1'] in _buses(node_breaker)
    assert _equipment(node_breaker, 'g1m').inService is None
    assert _hosts(node_breaker) == {}


def test_a_stub_between_two_buses_has_no_host(node_breaker):
    """BB4 has nothing on it but open breakers, to BB1 and to BB2: folding would have to pick a side."""
    build_topological_nodes(node_breaker)
    assert 'tn_n4' not in _hosts(node_breaker)


def test_a_split_bus_section_is_not_a_stub(node_breaker):
    """With CB_COUPLER open, BB2's section is dead, but it holds a transformer, so it is a real bus."""
    _equipment(node_breaker, 'cb_coupler').open = True
    build_topological_nodes(node_breaker)
    assert ['n2', 't1'] in _buses(node_breaker) and ['j1', 'j2', 'n1'] in _buses(node_breaker)
    assert 'tn_n2' not in _hosts(node_breaker) and 'tn_n1' not in _hosts(node_breaker)


def test_a_stub_reached_through_another_stub_is_hosted(node_breaker):
    """With CB_T2 open too, BB3 holds only open breakers: a stub, chained to G1's. Together they reach
    one real bus, T1's low side, which hosts both."""
    _equipment(node_breaker, 'cb_t2').open = True
    build_topological_nodes(node_breaker)
    assert _hosts(node_breaker) == {'tn_g1': 'tn_t2', 'tn_n3': 'tn_t2'}
    assert _equipment(node_breaker, 'g1m').inService is False


def test_bus_numbers(node_breaker):
    """Stubs are numbered like any bus: an exporter that folds them drops their numbers, and a bay
    switching never renumbers its neighbours."""
    cim = node_breaker.cim
    build_topological_nodes(node_breaker)
    assert number_buses(node_breaker) == 4
    numbers = {bus.mRID: (bus.busNumber, bus.busName) for bus in node_breaker.graph[cim.TopologicalNode].values()}
    assert numbers == {'tn_n1': (100111, 'ALPHA_115_1'), 'tn_n2': (100112, 'ALPHA_115_2'),
                       'tn_t2': (100121, 'ALPHA_13_1'), 'tn_n4': (100113, 'ALPHA_115_3'),
                       'tn_far': (None, None), 'tn_g1': (None, None)}
