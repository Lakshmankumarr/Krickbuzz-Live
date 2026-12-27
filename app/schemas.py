from typing import Literal, Optional
from pydantic import BaseModel, Field


class SignupRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=200)
    password: str = Field(..., min_length=6, max_length=128)
    name: str = Field(..., min_length=1, max_length=80)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=200)
    password: str = Field(..., min_length=1, max_length=128)


class PredictionRequest(BaseModel):
    innings: int = Field(..., ge=1, le=2)
    over: int = Field(..., ge=1, le=50)
    bucket: Literal["0-5", "6-10", "11+"]


class ChatRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=400)


class AskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=300)


class SimulateRequest(BaseModel):
    action: Optional[Literal["ball", "reset", "pause", "resume"]] = "ball"
    count: Optional[int] = Field(default=1, ge=1, le=12)
