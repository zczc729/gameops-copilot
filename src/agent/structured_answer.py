from typing import Annotated, Literal, Union, List
from pydantic import model_validator
from pydantic import BaseModel, ConfigDict, Field


class SQLEvidenceReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    source: Literal["sql"]
    row_index: int = Field(ge=0)
    column_name: str = Field(min_length=1)


class RAGEvidenceReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    source: Literal["rag"]
    document_number: int = Field(ge=1)


class SQLValueClaim(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["sql_value"]
    label: str = Field(min_length=1)
    evidence_ref: SQLEvidenceReference


LimitationReason = Literal[
    "sql_unavailable",
    "rag_unavailable",
    "sql_incomplete",
    "rag_incomplete",
    "scope_mismatch",
    "insufficient_evidence",
]


class AnswerLimitation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    reason: LimitationReason
    subject: str = Field(min_length=1)


class SQLResultReference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    source: Literal["sql_result"]


EvidenceReference = Annotated[
    Union[SQLEvidenceReference, RAGEvidenceReference, SQLResultReference],
    Field(discriminator="source"),
]


class TextClaim(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Literal["text"]
    text: str = Field(min_length=1)
    evidence_refs: List[EvidenceReference] = Field(min_length=1)


AnswerClaim = Annotated[Union[SQLValueClaim, TextClaim], Field(discriminator="kind")]

Answerability = Literal["full", "partial", "none"]


class StructuredAnswer(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    answerability: Answerability
    claims: List[AnswerClaim]
    limitations: List[AnswerLimitation]

    @model_validator(mode="after")
    def validate_answerability(self) -> "StructuredAnswer":
        if self.answerability == "full":
            if not self.claims or self.limitations:
                raise ValueError("Full answer must contain claims and no limitations.")
        elif self.answerability == "partial":
            if not self.claims or not self.limitations:
                raise ValueError(
                    "Partial answer must contain both claims and limitations."
                )
        elif self.answerability == "none":
            if self.claims or not self.limitations:
                raise ValueError(
                    "Unanswerable response must contain limitations and no claims."
                )

        return self
