from typing import Generic, Literal, TypeVar
from pydantic import BaseModel, ConfigDict, Field

Status = Literal['draft','audioReview','audioReturned','audioApproved']

class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=False)

class Login(Input):
    username: str = Field(min_length=1,max_length=160)
    password: str = Field(min_length=1,max_length=256)

class ChangePassword(Input):
    currentPassword: str = Field(min_length=1,max_length=256)
    newPassword: str = Field(min_length=12,max_length=256)

class NewMember(Input):
    username: str = Field(min_length=1,max_length=160)
    name: str = Field(min_length=1,max_length=200)

class Assignment(Input):
    addVoiceIds: list[str] = Field(max_length=100)
    removeVoiceIds: list[str] = Field(max_length=100)
    expectedRevision: str = Field(pattern=r'^[1-9][0-9]{0,18}$')

class Trim(Input):
    name: str = Field(min_length=1,max_length=200)
    start: float = Field(ge=0, allow_inf_nan=False, strict=True)
    end: float = Field(gt=0, allow_inf_nan=False, strict=True)

class Submit(Input):
    takeId: str | None = Field(max_length=64, pattern=r'^[a-zA-Z0-9_-]+$')

class Review(Input):
    decision: Literal['approve','return']
    note: str | None = Field(default=None,max_length=2000)

class User(BaseModel):
    id: str
    name: str
    username: str
    role: Literal['admin','member']

class Member(User):
    role: Literal['member']
    active: bool

class AuthResult(BaseModel):
    user: User
    csrfToken: str
    passwordChangeRequired: bool

class CredentialResult(BaseModel):
    member: Member
    temporaryPassword: str

class Person(BaseModel):
    id: str
    name: str

class Media(BaseModel):
    playbackUrl: str
    downloadUrl: str
    expiresAt: str | None

class VoiceActions(BaseModel):
    canCreateTake: bool
    canSubmitOriginal: bool
    canReview: bool

class TakeActions(BaseModel):
    canEdit: bool
    canSubmit: bool

class SelectedAudio(BaseModel):
    takeId: str | None
    version: str | None
    media: Media
    duration: float

class Voice(BaseModel):
    id: str
    name: str
    owner: Person
    workAssignee: Person | None
    status: Status
    duration: float
    media: Media
    activeTakeId: str | None
    selectedAudio: SelectedAudio | None
    reviewNote: str | None
    version: str
    createdAt: str
    updatedAt: str
    actions: VoiceActions

class Take(BaseModel):
    id: str
    voiceId: str
    owner: Person
    name: str
    start: float
    end: float
    duration: float
    format: Literal['wav']
    media: Media
    version: str
    createdAt: str
    updatedAt: str
    actions: TakeActions

class AssignmentVoice(Voice):
    locked: bool

T = TypeVar('T')

class Page(BaseModel, Generic[T]):
    items: list[T]
    nextCursor: str | None

class AssignmentPage(Page[AssignmentVoice]):
    revision: str

class AssignmentResult(BaseModel):
    revision: str
    changedVoices: list[Voice]

class FieldError(BaseModel):
    field: str
    code: str

class Error(BaseModel):
    code: str
    message: str
    requestId: str
    fieldErrors: list[FieldError] | None = None
