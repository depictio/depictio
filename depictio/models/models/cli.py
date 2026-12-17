import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator

from depictio.api.v1.configs.settings_models import GCSConfig
from depictio.models.models.base import PyObjectId
from depictio.models.models.s3 import S3DepictioCLIConfig
from depictio.models.models.users import Group, TokenBase, UserBase
from depictio.models.s3_access import ProjectS3Config

# The CLI configuration models below ignore keys they do not know: a CLI.yaml
# is written by the server it was downloaded from, which may be newer and carry
# settings this CLI has never heard of (the CLI reports them, then carries on).
# These were ``class ConfigDict:`` blocks, which pydantic v2 never reads, so
# the models' effective behaviour (ignore) is now stated outright. Everything
# that is NOT a CLI configuration model keeps ``extra="forbid"``.


class TokenData(BaseModel):
    name: str
    access_token: str
    expire_datetime: str

    model_config = ConfigDict(extra="ignore")

    @field_validator("access_token")
    def validate_access_token(cls, v):
        if not v:
            raise ValueError("Access token cannot be empty")

        # Basic format check for JWT: should have three dot-separated parts
        parts = v.split(".")
        if len(parts) != 3:
            raise ValueError(
                "Access token is not a valid JWT format (should contain three parts separated by dots)"
            )

        # Validate that each part appears to be a Base64URL encoded string
        base64url_pattern = re.compile(r"^[A-Za-z0-9_-]+$")
        for part in parts:
            if not part or not base64url_pattern.fullmatch(part):
                raise ValueError("One of the JWT parts is not properly Base64URL-encoded")

        return v

    @field_validator("expire_datetime")
    def validate_expire_datetime(cls, v):
        if not v:
            raise ValueError("Expire datetime cannot be empty")
        else:
            try:
                if datetime.strptime(v, "%Y-%m-%d %H:%M:%S") < datetime.now():
                    raise ValueError("Token has expired")
            except ValueError:
                raise ValueError("Incorrect data format, should be YYYY-MM-DD HH:MM:SS")
        return v


class UserCLIConfig(BaseModel):
    email: str
    is_admin: bool
    id: PyObjectId
    groups: list[Group]
    token: TokenData

    model_config = ConfigDict(extra="ignore")

    @field_validator("id")
    # turn the id into a string
    def validate_id(cls, v):
        return str(v)

    @field_validator("email")
    def validate_email(cls, v):
        if not v:
            raise ValueError("Email cannot be empty")
        # check if the email is in the correct format
        # regex pattern from https://emailregex.com/
        pattern = r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$"
        if not re.match(pattern, v):
            raise ValueError("Invalid email format")
        return v


class UserBaseCLIConfig(UserBase):
    # Overrides MongoModel's extra="forbid": this is the ``user`` block of a
    # CLI.yaml, which a newer server may extend with fields this CLI ignores.
    model_config = ConfigDict(extra="ignore")

    token: TokenBase


class CLIConfig(BaseModel):
    api_base_url: str
    user: UserBaseCLIConfig
    s3_storage: S3DepictioCLIConfig
    # Which backend holds the instance bucket (#1358): ``s3`` uses ``s3_storage``,
    # ``gcs`` uses ``gcs_storage``. See ``depictio.models.storage.instance_storage``.
    storage_backend: str = "s3"
    gcs_storage: GCSConfig | None = None
    instance_label: str | None = None  # Friendly CLI instance name for server-side monitoring
    # The project's own storage settings, for *reading* remote s3:// sources
    # (url, manifest and s3_prefix scans). None = no project storage: the read
    # is then public, refused, or, in CLI context only, done with s3_storage
    # (see depictio.models.s3_access). The Delta write target always stays
    # s3_storage: read and write are two different credentials by design
    # (RFC remote-data section 5.3). A dict in the polars spelling still loads.
    remote_storage_options: ProjectS3Config | None = None

    # A CLI.yaml from a newer server may carry whole settings this CLI does not
    # know yet: ignored here, and reported by the CLI's loader.
    model_config = ConfigDict(extra="ignore")

    @field_validator("api_base_url")
    def validate_api_base_url(cls, v):
        """
        Validates that the URL starts with http:// or https:// and,
        optionally, ends with a port number.
        """
        pattern = r"^https?:\/\/[^\/\s]+(?::\d+)?$"
        if not re.match(pattern, v):
            raise ValueError("Invalid URL format")
        return v


class CLIValidationResponse(BaseModel):
    """Response model for CLI config validation.

    Args:
        success: Whether the validation was successful.
        message: A human-readable message about the validation result.
        is_admin: Whether the user is an admin.
        user_id: The user's ID if validation was successful.
        email: The user's email if validation was successful.
    """

    success: bool
    message: str
    is_admin: bool = False
    user_id: str | None = None
    email: str | None = None
