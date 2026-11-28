import pytest
from pydantic import ValidationError

from sysmeasy.contracts.input1_v3 import Component, Input1, Requirement


def _valid_data() -> dict:
    return {
        "version": "1.0",
        "project_name": "Rover",
        "description": "Un rover autonome pour terrain désertique.",
        "requirements": [
            {"id": "REQ-01", "text": "Le rover pèse au plus 25 kg."},
            {"id": "REQ-02", "text": "Autonomie d'au moins 90 minutes."},
        ],
        "components": [{"name": "Batterie", "description": "LiFePO4, 24 V"}],
    }


def test_requirement_valide():
    req = Requirement(id="REQ-01", text="Le robot pèse au plus 25 kg.")
    assert req.id == "REQ-01"


def test_requirement_id_invalide():
    with pytest.raises(ValidationError):
        Requirement(id="01", text="Un texte")


def test_requirement_texte_vide():
    with pytest.raises(ValidationError):
        Requirement(id="REQ-01", text="")


def test_component_valide_sans_description():
    comp = Component(name="Batterie")
    assert comp.description == ""


def test_component_nom_vide():
    with pytest.raises(ValidationError):
        Component(name="")


def test_input1_valide():
    inp = Input1(**_valid_data())
    assert inp.previous_version is None
    assert len(inp.requirements) == 2


def test_input1_sans_exigence():
    data = _valid_data()
    data["requirements"] = []
    with pytest.raises(ValidationError):
        Input1(**data)


def test_input1_ids_en_double():
    data = _valid_data()
    data["requirements"][1]["id"] = "REQ-01"
    with pytest.raises(ValidationError):
        Input1(**data)


def test_input1_version_invalide():
    data = _valid_data()
    data["version"] = "v1"
    with pytest.raises(ValidationError):
        Input1(**data)


def test_input1_version_1_1_pointe_vers_1_0():
    data = _valid_data()
    data["version"] = "1.1"
    data["previous_version"] = "1.0"
    inp = Input1(**data)
    assert inp.previous_version == "1.0"


def test_input1_aller_retour_json():
    original = Input1(**_valid_data())
    texte = original.model_dump_json()
    relu = Input1.model_validate_json(texte)
    assert relu == original


def test_input1_est_fige():
    inp = Input1(**_valid_data())
    with pytest.raises(ValidationError):
        inp.version = "9.9"
