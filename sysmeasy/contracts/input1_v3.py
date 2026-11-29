"""Simplified, versioned Input1 data contract for the agentic SysmEasy v3 flow."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Requirement(BaseModel):
    """Single traceable system requirement with a unique REQ-XX identifier."""

    id: str = Field(pattern=r"^REQ-\d+$")
    text: str = Field(min_length=1)


class Component(BaseModel):
    """System component with a name and free-text description."""

    name: str = Field(min_length=1)
    description: str = ""


class Input1(BaseModel):
    """Versioned, frozen specification contract exchanged between agents."""

    model_config = ConfigDict(frozen=True)

    version: str = Field(pattern=r"^\d+\.\d+$")
    previous_version: str | None = None
    project_name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    requirements: list[Requirement] = Field(min_length=1)
    components: list[Component] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    clarifications: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def ids_uniques(self) -> "Input1":
        ids = [req.id for req in self.requirements]
        if len(ids) != len(set(ids)):
            raise ValueError("Identifiants d'exigences en double")
        return self
