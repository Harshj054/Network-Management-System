from pydantic import BaseModel, Field

# SNMPv3 (Task 6.1). `username` is the USM user, `password` the auth key.
_LEVEL = "^(noAuthNoPriv|authNoPriv|authPriv)$"
_AUTH = "^(MD5|SHA|SHA224|SHA256|SHA384|SHA512)$"
_PRIV = "^(DES|3DES|AES|AES192|AES256|AES192C|AES256C)$"


class CredentialCreate(BaseModel):
    name: str
    type: str  # snmp_v2c, snmp_v3, ssh
    username: str | None = None
    password: str | None = None
    community_string: str | None = None
    security_level: str | None = Field(None, pattern=_LEVEL)
    auth_protocol: str | None = Field(None, pattern=_AUTH)
    priv_protocol: str | None = Field(None, pattern=_PRIV)
    priv_password: str | None = Field(None, max_length=200)
    context_name: str | None = Field(None, max_length=64)


class CredentialUpdate(BaseModel):
    name: str | None = None
    type: str | None = None
    username: str | None = None
    password: str | None = None
    community_string: str | None = None
    security_level: str | None = Field(None, pattern=_LEVEL)
    auth_protocol: str | None = Field(None, pattern=_AUTH)
    priv_protocol: str | None = Field(None, pattern=_PRIV)
    priv_password: str | None = Field(None, max_length=200)
    context_name: str | None = Field(None, max_length=64)


class CredentialOut(BaseModel):
    id: int
    name: str
    type: str
    username: str | None = None
    security_level: str | None = None
    auth_protocol: str | None = None
    priv_protocol: str | None = None
    context_name: str | None = None

    model_config = {"from_attributes": True}


class CredentialDeviceAssign(BaseModel):
    """The complete set of devices this credential should be attached to.

    Declarative rather than add/remove verbs: the client sends the list it
    wants and the server works out the difference, so repeating a request is
    harmless and two operators editing the same profile cannot drift into an
    inconsistent state.
    """

    device_ids: list[int] = []


class ReplacedSsh(BaseModel):
    device_id: int
    device: str
    previous_credential_id: int
    previous_credential: str


class CredentialDeviceAssignResult(BaseModel):
    credential_id: int
    attached: list[int] = []
    detached: list[int] = []
    unchanged: list[int] = []
    # Only ever populated for SSH, where one credential per device is a hard
    # limit rather than a preference.
    replaced: list[ReplacedSsh] = []
    unknown_device_ids: list[int] = []
