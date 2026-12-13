from sysmeasy.verification.semantic_checks import check_model_semantics
from sysmeasy.verification.sysml_model import parse_model

REQS = [{"id": "REQ-01", "text": "Ouvrir la trappe."}]
COMPS = [
    {"name": "Alimentation"},
    {"name": "Actionneur Moteur"},
    {"name": "CapteursPosition"},
    {"name": "InterfaceCommande"},
    {"name": "TrappeGuidée"},
]

FAULTY = """package TrappeGuideeSystem {
    port def PowerPort;
    port def MechanicalPort;
    port def SignalPort;
    requirement def 'REQ-01' { doc /* Ouvrir la trappe { sans accroc } */ }
    part def Alimentation { out port p_out : PowerPort; }
    part def ActionneurMoteur {
        in port p_power_in : PowerPort;
        in port p_sig_in : SignalPort;
        out port p_mech_out : MechanicalPort;
    }
    part def CapteursPosition { out port p_sig : SignalPort; }
    part def InterfaceCommande { out port p_sig : SignalPort; }
    part def TrappeGuidee { in port p_mech_in : MechanicalPort; }
    part def SystemContext {
        part alimentation : Alimentation;
        part actionneurMoteur : ActionneurMoteur;
        part capteursPosition : CapteursPosition;
        part interfaceCommande : InterfaceCommande;
        part trappeGuidee : TrappeGuidee;
        connect alimentation.p_out to actionneurMoteur.p_power_in;
        connect interfaceCommande.p_sig to actionneurMoteur.p_sig_in;
        connect capteursPosition.p_sig to actionneurMoteur.p_sig_in;
    }
    satisfy 'REQ-01' by SystemContext;
    state def VerinStateMachine {
        state Repos;
        state EnMontee;
        state EnDescente;
        state ButeeAtteinte;
    }
}"""

FIXED = """package TrappeGuideeSystem {
    port def PowerPort;
    port def MechanicalPort;
    port def SignalPort;
    attribute def CmdMonter;
    attribute def CmdDescendre;
    attribute def FinCourse;
    requirement def REQ_01 { doc /* Ouvrir la trappe. */ }
    part def Alimentation { out port p_out : PowerPort; }
    part def ActionneurMoteur {
        in port p_power_in : PowerPort;
        in port p_cmd_in : SignalPort;
        in port p_sensor_in : SignalPort;
        out port p_mech_out : MechanicalPort;
    }
    part def CapteursPosition { out port p_sig : SignalPort; }
    part def InterfaceCommande { out port p_sig : SignalPort; }
    part def TrappeGuidee { in port p_mech_in : MechanicalPort; }
    part def SystemContext {
        part alimentation : Alimentation;
        part actionneurMoteur : ActionneurMoteur;
        part capteursPosition : CapteursPosition;
        part interfaceCommande : InterfaceCommande;
        part trappeGuidee : TrappeGuidee;
        connect alimentation.p_out to actionneurMoteur.p_power_in;
        connect actionneurMoteur.p_mech_out to trappeGuidee.p_mech_in;
        connect interfaceCommande.p_sig to actionneurMoteur.p_cmd_in;
        connect capteursPosition.p_sig to actionneurMoteur.p_sensor_in;
    }
    part systemContext : SystemContext;
    requirement req01 : REQ_01;
    satisfy req01 by systemContext;
    state def VerinStateMachine {
        entry; then Repos;
        state Repos;
        state EnMontee;
        state EnDescente;
        state ButeeAtteinte;
        transition t1 first Repos accept CmdMonter then EnMontee;
        transition t2 first EnMontee accept FinCourse then ButeeAtteinte;
        transition t3 first ButeeAtteinte accept CmdDescendre then EnDescente;
        transition t4 first EnDescente accept FinCourse then Repos;
    }
}"""


def _codes(rep):
    return {i.code for i in rep.errors}


def test_supervisor_feedback_is_detected():
    rep = check_model_semantics(FAULTY, REQS, COMPS)
    codes = _codes(rep)
    assert "IBD-ISOLATED" in codes  # TrappeGuidee déconnectée
    assert "CONN-FANIN" in codes  # deux signaux sur le même port
    assert "STM-NO-TRANSITION" in codes  # états sans transitions
    assert any(i.element == "SystemContext.trappeGuidee" for i in rep.errors)


def test_corrected_model_passes():
    rep = check_model_semantics(FIXED, REQS, COMPS)
    assert rep.ok, rep.errors


def test_satisfy_written_three_ways_is_recognised():
    for line in ("satisfy 'REQ-01' by S;", "satisfy REQ-01 by S;", "satisfy requirement 'REQ-01' by S;"):
        model = parse_model(f"package P {{ part def S; {line} }}")
        assert model.satisfies == [("REQ-01", "S")]


def test_missing_requirement_and_component_are_cited_by_id():
    code = "package P { part def A { } }"
    rep = check_model_semantics(code, [{"id": "REQ-07", "text": "x"}], [{"name": "Batterie"}])
    assert rep.missing_requirement_defs == ["REQ-07"]
    assert rep.missing_satisfy == ["REQ-07"]
    assert rep.missing_components == ["Batterie"]


def test_no_system_block_is_an_error_when_directed_ports_wait_for_an_assembly():
    code = """package P {
    port def S;
    part def A { out port o : S; }
    part def B { in port i : S; }
}"""
    rep = check_model_semantics(code)
    assert "STRUCT-NO-ROOT" in _codes(rep)


def test_definition_library_without_assembly_is_only_a_warning():
    code = "package P { part def A { } part def B { } }"
    rep = check_model_semantics(code)
    assert "STRUCT-NO-ROOT" not in _codes(rep)
    assert "STRUCT-NO-ROOT" in {w.code for w in rep.warnings}


def test_pure_composition_is_not_an_isolation_error():
    code = """package P {
    part def Vehicle { attribute mass : Real; part eng : Engine; part gearbox : Gearbox; ref part driver : Person; }
    part def Engine;
    part def Gearbox;
    part def Person;
}"""
    rep = check_model_semantics(code, [], [{"name": "Engine"}, {"name": "Person"}])
    assert rep.ok, rep.errors
    assert "STRUCT-COMPOSITION-ONLY" in {w.code for w in rep.warnings}


def test_engineer_style_structures_pass_agent4():
    wheel = """package 'Wheel' {
    part def WheelHubAssembly; part def WheelAssembly; part def Tire; part def TireBead;
    part def Wheel; part def TireMountingRim; part def LugBoltMountingHole; part def Hub;
    part def LugBoltThreadableHole; part def LugBoltJoint;
    connection def PressureSeat { end bead : TireBead[1]; end mountingRim : TireMountingRim[1]; }
    part wheelHubAssembly : WheelHubAssembly {
        part wheel : WheelAssembly[1] {
            part t : Tire[1] { part bead : TireBead[2]; }
            part w : Wheel[1] { part rim : TireMountingRim[2]; part mountingHoles : LugBoltMountingHole[5]; }
            connection : PressureSeat connect bead references t.bead to mountingRim references w.rim;
        }
        part lugBoltJoints : LugBoltJoint[0..5];
        part hub : Hub[1] { part h : LugBoltThreadableHole[5]; }
        connect lugBoltJoints to wheel.w;
        connect lugBoltJoints to hub.h;
    }
}"""
    fuel = """package 'Fuel' {
    attribute def Temp; part def Fuel;
    port def FuelOutPort { attribute temperature : Temp; out item fuelSupply : Fuel; in item fuelReturn : Fuel; }
    port def FuelInPort { attribute temperature : Temp; in item fuelSupply : Fuel; out item fuelReturn : Fuel; }
    part def FuelTankAssembly { port fuelTankPort : FuelOutPort; }
    part def Engine { port engineFuelPort : FuelInPort; }
    part def Vehicle;
    interface def FuelInterface { end supplierPort : FuelOutPort; end consumerPort : FuelInPort; }
    part vehicle : Vehicle {
        part tankAssy : FuelTankAssembly;
        part eng : Engine;
        interface : FuelInterface connect supplierPort ::> tankAssy.fuelTankPort to consumerPort ::> eng.engineFuelPort;
        flow of Fuel from eng.engineFuelPort.fuelReturn to tankAssy.fuelTankPort.fuelReturn;
    }
}"""
    for code, comps in ((wheel, [{"name": "Tire"}, {"name": "Hub"}]), (fuel, [{"name": "Fuel tank assembly"}, {"name": "Engine"}])):
        rep = check_model_semantics(code, [], comps)
        assert rep.ok, rep.errors
    model = parse_model(wheel)
    assert model.root().name == "wheelHubAssembly"
    assert model.root().multiplicities["lugBoltJoints"] == "[0..5]"


def test_incompatible_composite_ports_are_rejected():
    code = """package P {
    item def Fuel;
    port def A { out item f : Fuel; }
    port def B { out item f : Fuel; }
    part def X { port a : A; }
    part def Y { port b : B; }
    part s : S { part x : X; part y : Y; connect x.a to y.b; }
    part def S;
}"""
    assert "CONN-TYPE" in _codes(check_model_semantics(code))


def test_component_may_be_modelled_as_any_definition():
    code = "package P { attribute def VehicleStatus { attribute gear : Integer; } action def Focus; }"
    rep = check_model_semantics(code, [], [{"name": "Vehicle status"}, {"name": "Focus"}])
    assert rep.missing_components == []


def test_shorthand_state_transitions_are_understood():
    code = """package P {
    attribute def StartSig; attribute def OnSig; attribute def OffSig;
    state vehicleStates {
        entry; then off;
        state off;
        accept StartSig then starting;
        state starting;
        accept OnSig then on;
        state on { entry action selfTest; do action providePower; }
        accept OffSig then off;
    }
}"""
    rep = check_model_semantics(code)
    assert rep.ok, rep.errors
    sm = parse_model(code).state_machines[0]
    assert sm.initial == "off"
    assert ("on", "OffSig", "off") in sm.transitions


def test_direction_and_type_mismatch():
    code = """package P {
    port def PowerPort;
    port def SignalPort;
    part def A { in port p : PowerPort; }
    part def B { in port q : SignalPort; }
    part def S { part a : A; part b : B; connect a.p to b.q; }
}"""
    codes = _codes(check_model_semantics(code))
    assert {"CONN-DIRECTION", "CONN-TYPE"} <= codes


def test_quoted_names_from_a_real_gemini_model_are_resolved():
    code = """package 'Trappe' {
    port def PowerPort;
    port def SignalPort;
    requirement def REQ_01 { doc /* Arrêt en fin de course. */ }
    part def 'Actionneur moteur (vérin électrique)' {
        in port p_power_in : PowerPort;
        in port p_cmd_in : SignalPort;
    }
    part def AlimentationElectrique { out port p_power_out : PowerPort; }
    part def 'Interface de commande' { out port p_cmd_out : SignalPort; }
    part def SystemTrappe {
        part actionneur : 'Actionneur moteur (vérin électrique)';
        part alimentation : AlimentationElectrique;
        part interfaceCommande : 'Interface de commande';
        connect alimentation.p_power_out to actionneur.p_power_in;
        connect interfaceCommande.p_cmd_out to actionneur.p_cmd_in;
    }
    part 'actionneur principal' : 'Actionneur moteur (vérin électrique)';
    requirement req01 : REQ_01;
    satisfy req01 by 'actionneur principal';
}"""
    rep = check_model_semantics(code, [{"id": "REQ-01"}], [{"name": "Actionneur moteur (vérin électrique)"}])
    assert rep.ok, rep.errors
    model = parse_model(code)
    assert model.satisfies == [("REQ-01", "actionneur principal")]


def test_component_names_with_symbols_and_small_words_match_their_part_def():
    from sysmeasy.verification.sysml_model import sysml_identifier

    assert sysml_identifier("Alimentation & Gestion d'énergie") == "AlimentationGestionEnergie"
    code = "package P { part def AlimentationGestionEnergie { } part def InterfaceHommeMachineIhmSecurite { } }"
    comps = [{"name": "Alimentation & Gestion d'énergie"}, {"name": "Interface Homme-Machine (IHM) & Sécurité"}]
    assert check_model_semantics(code, [], comps).missing_components == []

    missing = check_model_semantics("package P { part def Autre { } }", [], comps[:1])
    err = next(e for e in missing.errors if e.code == "COMP-MISSING")
    assert "part def AlimentationGestionEnergie" in err.fix


def test_self_connection_is_an_error():
    code = """package P {
    port def M;
    part def A { out port o : M; in port i : M; }
    part def S { part a : A; part b : A; connect a.o to a.i; connect b.o to a.i; }
}"""
    assert "CONN-SELF" in _codes(check_model_semantics(code))


def test_unreachable_state():
    code = """package P {
    state def M {
        entry; then A;
        state A; state B; state C;
        transition t1 first A then B;
        transition t2 first B then A;
    }
}"""
    rep = check_model_semantics(code)
    assert any(i.code == "STM-UNREACHABLE" and i.element.endswith(".C") for i in rep.errors)


def test_satisfy_rejects_definitions_and_unknown_req_types_for_lsp_portability():
    part_def_target = """package P {
    requirement def REQ_01 { doc /* R1 */ }
    requirement req01 : REQ_01;
    part def VehiclePowertrainSystem;
    satisfy req01 by VehiclePowertrainSystem;
}"""
    assert "SAT-TARGET-IS-DEF" in _codes(check_model_semantics(part_def_target, [{"id": "REQ-01"}]))

    req_def_source = """package P {
    requirement def REQ_01 { doc /* R1 */ }
    part def VehiclePowertrainSystem;
    part systemInstance : VehiclePowertrainSystem;
    satisfy REQ_01 by systemInstance;
}"""
    assert "SAT-REQ-IS-DEF" in _codes(check_model_semantics(req_def_source, [{"id": "REQ-01"}]))

    bad_req_type = """package P {
    requirement def REQ_01 { doc /* R1 */ }
    requirement req01 : Req01;
    part def VehiclePowertrainSystem;
    part systemInstance : VehiclePowertrainSystem;
    satisfy req01 by systemInstance;
}"""
    assert "REQ-TYPE-UNKNOWN" in _codes(check_model_semantics(bad_req_type, [{"id": "REQ-01"}]))

    portable = """package P {
    requirement def REQ_01 { doc /* R1 */ }
    requirement req01 : REQ_01;
    part def VehiclePowertrainSystem;
    part systemInstance : VehiclePowertrainSystem;
    satisfy req01 by systemInstance;
}"""
    rep = check_model_semantics(portable, [{"id": "REQ-01"}])
    assert rep.ok, rep.errors
