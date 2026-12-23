import functools
import os
import re
import secrets
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Optional
from urllib.parse import urlsplit

from pydantic import (
    AliasChoices,
    BaseModel,
    Field,
    SecretStr,
    computed_field,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

# Import kept to the dependency-free constants module on purpose — this file is
# the earliest import in every context and must not pull in httpx.
from depictio.base_path import normalize_base_url
from depictio.telemetry.constants import DEFAULT_API_KEY as DEFAULT_TELEMETRY_API_KEY
from depictio.telemetry.constants import DEFAULT_ENDPOINT as DEFAULT_TELEMETRY_ENDPOINT

if TYPE_CHECKING:
    from depictio.models.local_access import LocalDataPolicy

# Passwords we refuse to accept on a server boot. Lower-cased before comparison.
_WEAK_PASSWORDS: frozenset[str] = frozenset(
    {
        "",
        "minio",
        "minio123",
        "password",
        "passw0rd",
        "admin",
        "admin123",
        "depictio",
        "test_pwd",
        "test",
        "secret",
        "12345678",
        "letmein",
    }
)
# "changeme" / "change_me" are intentionally NOT in _WEAK_PASSWORDS so they
# remain usable as a dev/default admin password for quick local starts.
_WEAK_PASSWORDS_S3: frozenset[str] = _WEAK_PASSWORDS | frozenset(
    {"changeme", "change_me", "seaweedfs", "seaweed", "secret"}
)
_MIN_SECRET_LEN = 8


def _warn(message: str) -> None:
    """Log a config warning without importing the logger at module scope.

    ``logging_init`` reads these settings, so a module-level import would be
    circular. Everything here runs once, off the hot path.
    """
    try:
        from depictio.api.v1.configs.logging_init import logger

        logger.warning(message)
    except Exception:  # pragma: no cover - logging must never break config load
        import warnings

        warnings.warn(message, stacklevel=2)


# Storage settings were read from ``DEPICTIO_MINIO_*`` before the bundled store
# moved to SeaweedFS. Those names are still honoured as a fallback so existing
# ``.env`` files and Helm values keep working; ``DEPICTIO_S3_*`` wins when both
# are set.
S3_ENV_PREFIX = "DEPICTIO_S3_"
LEGACY_S3_ENV_PREFIX = "DEPICTIO_MINIO_"
_legacy_s3_env_warned = False


def _warn_legacy_s3_env() -> None:
    """Log one deprecation warning per process when legacy S3 env vars are set."""
    global _legacy_s3_env_warned
    if _legacy_s3_env_warned:
        return
    legacy = sorted(k for k in os.environ if k.upper().startswith(LEGACY_S3_ENV_PREFIX))
    if not legacy:
        return
    _legacy_s3_env_warned = True
    _warn(
        f"Deprecated {LEGACY_S3_ENV_PREFIX}* environment variables found: {', '.join(legacy)}. "
        f"Rename them to {S3_ENV_PREFIX}* (for example {S3_ENV_PREFIX}ROOT_PASSWORD); "
        f"the {S3_ENV_PREFIX}* value wins when both are set."
    )


def default_s3_checksums_when_required() -> None:
    """Make every boto3/aiobotocore client send checksums only when an API requires them.

    boto3 >= 1.36 adds CRC checksums to every upload by default, which Google Cloud
    Storage's S3 API and several on-premise gateways reject. ``when_required`` is the
    pre-1.36 behaviour and still works on AWS. Set in the environment, so it also
    reaches the s3fs clients; an explicit ``AWS_*`` value wins.
    """
    os.environ.setdefault("AWS_REQUEST_CHECKSUM_CALCULATION", "when_required")
    os.environ.setdefault("AWS_RESPONSE_CHECKSUM_VALIDATION", "when_required")


default_s3_checksums_when_required()


# ── Core Services ─────────────────────────────────────────────────────────────


class ServiceConfig(BaseSettings):
    """Base class for service configurations with internal/external URL handling."""

    service_name: str
    service_port: int
    external_host: str = Field(default="localhost", description="Hostname for external access")
    external_port: int
    external_protocol: str = Field(
        default="http", description="Protocol for external access (http/https)"
    )
    public_url: Optional[str] = Field(
        default=None,
        description="Override URL for external access (e.g. reverse-proxy or CDN endpoint)",
    )
    external_service: bool = Field(
        default=False, description="True when the service is outside the Docker Compose network"
    )

    @property
    def internal_url(self) -> str:
        """URL for internal service-to-service communication."""
        return f"http://{self.service_name}:{self.service_port}"

    @property
    def external_url(self) -> str:
        """URL for external access."""
        if self.public_url:
            return self.public_url
        return f"{self.external_protocol}://{self.external_host}:{self.external_port}"

    @property
    def url(self) -> str:
        context = os.getenv("DEPICTIO_CONTEXT", "server")

        if context == "server":
            # Use public_url only for truly external services
            if self.public_url and self.external_service:
                return self.public_url

            return self.internal_url

        return self.external_url

    @property
    def port(self) -> int:
        return self.external_port


class FastAPIConfig(ServiceConfig):
    """FastAPI backend server configuration."""

    service_name: str = Field(default="depictio-backend")
    service_port: int = Field(default=8058)
    external_port: int = Field(default=8058)
    host: str = Field(default="0.0.0.0", description="Bind address for the FastAPI server")
    workers: int = Field(default=4, description="Number of Gunicorn worker processes")
    ssl: bool = Field(default=False, description="Enable SSL/TLS")
    logging_level: str = Field(
        default="INFO", description="Logging level (DEBUG, INFO, WARNING, ERROR)"
    )
    cors_allowed_origins: list[str] | str = Field(
        default_factory=list,
        description=(
            "Allowed CORS origins for the API. Set via DEPICTIO_FASTAPI_CORS_ALLOWED_ORIGINS "
            "as a comma-separated list (e.g. 'https://app.example.com,https://example.com'). "
            "An empty list disables credentialed cross-origin requests. The wildcard '*' is "
            "rejected when combined with credentialed CORS — supply explicit origins instead."
        ),
    )
    cors_allow_credentials: bool = Field(
        default=True,
        description="Whether the CORS layer attaches credentials (cookies / Authorization).",
    )
    base_path: str = Field(
        default="",
        description=(
            "URL path a proxy serves the app under, e.g. /user/<name>/proxy/8058 on "
            "JupyterHub. Empty at the root of a host. Set by `depictio local up`."
        ),
    )

    @field_validator("base_path")
    @classmethod
    def _normalize_base_path(cls, value: str) -> str:
        return normalize_base_url(value)

    embed_enabled: bool = Field(
        default=False,
        description=(
            "Enable the component export/embed API (/depictio/api/v1/export). Off by "
            "default because serving embeds relaxes X-Frame-Options and CSP "
            "frame-ancestors on that path, and lets anonymous callers read PUBLIC "
            "projects even on instances that are not in public mode."
        ),
    )
    embed_allowed_origins: list[str] | str = Field(
        default_factory=list,
        description=(
            "Origins permitted to frame an exported component, as a comma-separated "
            "list in DEPICTIO_FASTAPI_EMBED_ALLOWED_ORIGINS (e.g. "
            "'https://lab.example.org'). Becomes the CSP frame-ancestors list. Empty "
            "means frame-ancestors 'none' — embeds render standalone but cannot be "
            "iframed. The wildcard '*' is rejected; list explicit origins."
        ),
    )
    embed_csp_unsafe_inline: bool = Field(
        default=False,
        description=(
            "Fall back to script-src 'unsafe-inline' for embed HTML instead of "
            "per-script SHA-256 hashes. Escape hatch for when a bundled dependency "
            "injects a script tag we cannot hash ahead of time."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_FASTAPI_")

    @model_validator(mode="after")
    def _normalise_cors_origins(self) -> "FastAPIConfig":
        # Pydantic-settings parses lists from env via JSON by default; accept the
        # friendlier comma-separated form so deployments can set
        # DEPICTIO_FASTAPI_CORS_ALLOWED_ORIGINS=https://a,https://b
        for field in ("cors_allowed_origins", "embed_allowed_origins"):
            value = getattr(self, field)
            if isinstance(value, str):
                object.__setattr__(
                    self,
                    field,
                    [o.strip() for o in value.split(",") if o.strip()],
                )
        # A wildcard frame-ancestors would let any site frame a public dashboard's
        # component; that is a decision to make per-origin, never implicitly.
        if "*" in self.embed_allowed_origins:
            raise ValueError(
                "DEPICTIO_FASTAPI_EMBED_ALLOWED_ORIGINS contains '*'. Frame-ancestors "
                "must list explicit origins (e.g. https://lab.example.org)."
            )
        return self


class ViewerConfig(ServiceConfig):
    """Viewer frontend server configuration."""

    service_name: str = Field(default="depictio-viewer")
    service_port: int = Field(default=80)
    external_port: int = Field(default=5080)
    host: str = Field(default="0.0.0.0", description="Bind address for the viewer server")
    workers: int = Field(default=4, description="Number of Gunicorn worker processes")
    debug: bool = Field(default=True, description="Enable debug mode with hot reload")
    auto_generate_figures: bool = Field(
        default=False, description="Enable automatic figure generation in UI mode"
    )
    inspector_enabled: bool = Field(
        default=False,
        description="Show the dashboard inspector: a docked right-hand panel carrying "
        "the selected component's info and notes. Off by default while it is validated "
        "against the reference dashboards; with it off those surfaces stay in the "
        "popovers and drawers they live in today.",
    )

    code_figures_locked: bool = Field(
        default=False,
        description="Refuse new figure code from non-admin users: Code Mode is off in "
        "the builder and the API refuses code it does not already trust. The code "
        "figures a dashboard already has keep rendering, and so do catalogue figures. "
        "For a deployment open to people it does not know.",
    )

    code_figures_for_dashboard_owners: bool = Field(
        default=False,
        description="Let the owner of a dashboard run figure code in it even without "
        "editor rights on its project (the owner of a copy of a dashboard, for "
        "instance). Off by default: figure code runs Python on the server's shared "
        "workers, so with this on any registered user who owns a dashboard copy can "
        "do so. Meant for supervised workshops. Never applies in public or demo mode "
        "(visitors there are temporary users who own the copies they make), nor to "
        "temporary users or anonymous / internal readers: those need editor rights on "
        "the project. Code_figures_locked wins over it: with the lock on, only an "
        "administrator writes new figure code.",
    )

    dashboards_default_view: Literal["thumbnails", "table"] = Field(
        default="table",
        description="Which view /dashboards opens in for someone who has never "
        "picked one: 'thumbnails' for the card grid with screenshot previews, "
        "'table' for sortable columns with bulk selection. A view chosen in the "
        "browser, or named by a shared link, always wins over this.",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_VIEWER_")


class MongoDBConfig(ServiceConfig):
    """MongoDB database connection configuration."""

    service_name: str = Field(default="mongo")
    service_port: int = Field(default=27018)
    external_port: int = Field(default=27018)
    db_name: str = Field(default="depictioDB", description="MongoDB database name")
    wipe: bool = Field(
        default=False, description="Wipe the database on startup (destructive — development only)"
    )
    username: str | None = Field(
        default=None, description="MongoDB username (operator-managed RS auth)"
    )
    password: SecretStr | None = Field(
        default=None, description="MongoDB password (operator-managed RS auth)"
    )
    replica_set: str | None = Field(default=None, description="MongoDB replica set name, e.g. rs0")
    auth_source: str = Field(default="admin", description="MongoDB authentication source database")

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_MONGODB_")

    class Collections(BaseSettings):
        data_collection: str = Field(default="data_collections")
        workflow_collection: str = Field(default="workflows")
        runs_collection: str = Field(default="runs")
        files_collection: str = Field(default="files")
        users_collection: str = Field(default="users")
        tokens_collection: str = Field(default="tokens")
        groups_collection: str = Field(default="groups")
        deltatables_collection: str = Field(default="deltatables")
        jbrowse_collection: str = Field(default="jbrowse")
        dashboards_collection: str = Field(default="dashboards")
        dashboard_versions_collection: str = Field(default="dashboard_versions")
        #: One counter document per dashboard family, holding the next `seq`.
        #: Kept apart from the versions themselves so the allocation is a single
        #: atomic $inc rather than a max()+1 read that two concurrent saves
        #: could both win.
        dashboard_version_counters_collection: str = Field(default="dashboard_version_counters")
        initialization_collection: str = Field(default="initialization")
        projects_collection: str = Field(default="projects")
        multiqc_collection: str = Field(default="multiqc")
        multiqc_prerender_collection: str = Field(default="multiqc_prerender")
        task_events_collection: str = Field(default="task_events")
        ingestion_runs_collection: str = Field(default="ingestion_runs")
        project_storage_collection: str = Field(default="project_storage_configs")
        app_logs_collection: str = Field(default="app_logs")
        # Instance branding: the singleton overrides document and the uploaded
        # logo bytes. Named here so backup/restore can reach them like any other
        # collection — a restored deployment that kept every dashboard's
        # `brand_theme` but lost the instance brand they inherit from is worse
        # than one that kept neither.
        instance_settings_collection: str = Field(default="instance_settings")
        branding_assets_collection: str = Field(default="branding_assets")
        # Profile pictures: one document per user, keyed by the user's own id.
        # Apart from `users` so the picture bytes never ride along on a user
        # read (every auth check loads that document), and so a user delete or
        # a backup reaches them by name like the branding assets.
        user_avatars_collection: str = Field(default="user_avatars")
        # Holds the anonymous installation identity and the per-day send guards.
        # Deliberately its own collection: the wipe path in lifespan.py clears
        # everything except the init lock out of `initialization`, so an identity
        # stored there would be regenerated on every dev wipe and inflate the
        # project's installation count.
        telemetry_collection: str = Field(default="telemetry")
        # Comment threads (and the annotations they carry) pinned to dashboard components. Stored
        # apart from `dashboards` so a dashboard save never rewrites or drops them.
        comment_threads_collection: str = Field(default="comment_threads")
        cli_agents_collection: str = Field(default="cli_agents")
        jobs_collection: str = Field(default="jobs")
        # Server-to-server push (#1303). Target side: inbound requests waiting
        # for an admin decision. Source side: UI-added targets (keys encrypted)
        # and the log of outbound pushes.
        migration_requests_collection: str = Field(default="migration_requests")
        migration_targets_collection: str = Field(default="migration_targets")
        migration_pushes_collection: str = Field(default="migration_pushes")
        # Target side: invite codes an admin issued so a source can push without
        # a pre-shared pairing key. Only the sha256 of each code is stored.
        migration_invites_collection: str = Field(default="migration_invites")
        # Files copied from a lab data platform, and the projects made from them.
        lab_imports_collection: str = Field(default="lab_imports")
        # Encrypted platform tokens users keep in their profile. Never backed up.
        lab_connections_collection: str = Field(default="lab_connections")
        static_exports_collection: str = Field(default="static_exports")
        # One document per dashboard family whose project lets visitors download
        # the offline bundle (#1480): `_id` is the main tab's id, so no index.
        public_bundles_collection: str = Field(default="public_bundles")
        test_collection: str = Field(default="test")

    collections: Collections = Field(default_factory=Collections)


class StorageConfig(BaseSettings):
    """Which backend holds the instance's own bucket (#1358).

    ``s3`` (default): any S3-compatible store, configured by ``DEPICTIO_S3_*``.
    ``gcs``: Google Cloud Storage, natively (``gs://`` locations), configured by
    ``DEPICTIO_GCS_*``, with no static keys. The names are those of the storage
    backends registered in ``depictio.models.storage``.
    """

    backend: str = Field(
        default="s3",
        description="Instance storage backend: 's3' (DEPICTIO_S3_*) or 'gcs' (DEPICTIO_GCS_*).",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_STORAGE_")


class GCSConfig(BaseSettings):
    """Google Cloud Storage as the instance's own bucket (``DEPICTIO_STORAGE_BACKEND=gcs``).

    Credentials come from Application Default Credentials unless
    ``service_account_path`` names a key file: the GKE / GCE metadata server
    (Workload Identity), ``GOOGLE_APPLICATION_CREDENTIALS``, or the gcloud user
    credentials. No HMAC key is involved. The bucket must exist: creating one
    needs a project and a location, which are the operator's choice.
    """

    bucket: str = Field(default="", description="Existing GCS bucket holding the instance's data.")
    service_account_path: str | None = Field(
        default=None,
        description="Service-account key file. Unset: Application Default Credentials.",
    )
    anonymous: bool = Field(
        default=False,
        description="Read without credentials (public buckets only; tests and demos).",
    )
    endpoint_url: str | None = Field(
        default=None,
        description=(
            "Emulator base URL (fake-gcs-server), for tests only: requests go there "
            "unauthenticated, over HTTP if the URL says so."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_GCS_")


class S3DepictioCLIConfig(ServiceConfig):
    """S3-compatible object storage configuration.

    The bundled store is SeaweedFS (``weed mini``, compose service ``s3``);
    any S3 endpoint (AWS, NetApp, MinIO, …) works via ``DEPICTIO_S3_PUBLIC_URL``
    + ``DEPICTIO_S3_EXTERNAL_SERVICE``. Every field also accepts the legacy
    ``DEPICTIO_MINIO_<FIELD>`` name as a fallback (see ``settings_customise_sources``).
    """

    service_name: str = Field(default="s3")
    service_port: int = Field(default=9000)
    external_port: int = Field(default=9000)
    root_user: str = Field(
        default="minio",
        description="S3 access key (not a secret on its own).",
    )
    root_password: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "S3 secret key. REQUIRED in server context — set via "
            "DEPICTIO_S3_ROOT_PASSWORD (legacy DEPICTIO_MINIO_ROOT_PASSWORD is still "
            "accepted). The server refuses to start when this is unset, "
            "shorter than 8 characters, or matches a well-known default."
        ),
    )
    bucket: str = Field(
        default="depictio-bucket", description="Default S3 bucket name for Depictio data"
    )
    verify_tls: bool = Field(
        default=True,
        description=(
            "Verify TLS certificates when talking to S3. Only set to false for local "
            "development against self-signed dev S3 instances."
        ),
    )
    browser_access: Literal["presigned", "proxy"] = Field(
        default="presigned",
        description=(
            "How browsers read indexed files (3D structures, GenomeSpy VCF/BAM/BigWig "
            "tracks). 'presigned': a URL signed for the S3 public URL, so S3 must be "
            "reachable from browsers, with CORS for Range. 'proxy': the API streams the "
            "object, by byte range, for instances whose S3 is internal only (IP-only "
            "installs, Serve apps)."
        ),
    )

    model_config = SettingsConfigDict(env_prefix=S3_ENV_PREFIX)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # A second env source on the legacy prefix, ranked just below the
        # primary one: DEPICTIO_S3_* wins, DEPICTIO_MINIO_* fills the gaps.
        # Field names are unchanged, so kwargs and YAML dicts keep working.
        _warn_legacy_s3_env()
        legacy_env = EnvSettingsSource(settings_cls, env_prefix=LEGACY_S3_ENV_PREFIX)
        return init_settings, env_settings, legacy_env, dotenv_settings, file_secret_settings

    @property
    def endpoint_url(self) -> str:
        """Returns URL for Polars and other S3 clients."""
        return self.url

    @property
    def host(self) -> str:
        return self.external_host

    # Aliases for S3 compatibility
    @property
    def aws_access_key_id(self) -> str:
        return self.root_user

    @property
    def aws_secret_access_key(self) -> str:
        # Single chokepoint that unwraps the secret for boto3/polars callers so
        # tokens never appear in `repr(settings)` / `model_dump()` output.
        # Tolerates plain-str values: direct attribute assignment (tests, legacy
        # callers) bypasses pydantic coercion, leaving a raw str in the field.
        pw = self.root_password
        return pw.get_secret_value() if isinstance(pw, SecretStr) else pw


#: Public OIDC discovery document of Google accounts, used by the legacy
#: ``DEPICTIO_AUTH_GOOGLE_OAUTH_*`` mapping (Google is a plain OIDC provider).
GOOGLE_OIDC_DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"

_OIDC_PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class OIDCClaimMapping(BaseModel):
    """Which ``id_token`` / userinfo claims feed a Depictio account.

    Every value is a claim name. A dotted name (``realm_access.roles``) is read
    as a path into nested objects when no top-level claim carries the whole
    name. Claim values may be a string or a list of strings. A mapping left
    unset disables that part of the sync (see ``sso_sync.sync_sso_user``).
    """

    model_config = {"extra": "forbid"}

    email: str = Field(default="email", description="Claim carrying the email address")
    groups: Optional[str] = Field(
        default=None,
        description="Claim carrying group memberships. When set, sso_managed groups are "
        "mirrored from it on every login, and a login without it leaves every SSO group.",
    )
    display_name: Optional[str] = Field(default=None, description="e.g. 'name'")
    login: Optional[str] = Field(default=None, description="e.g. 'preferred_username'")
    title: Optional[str] = Field(default=None, description="Claim carrying the user's title")
    picture: Optional[str] = Field(
        default="picture", description="Claim carrying a profile picture URL"
    )

    @field_validator("groups", "display_name", "login", "title", "picture", mode="before")
    @classmethod
    def _empty_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v


class OIDCProviderConfig(BaseModel):
    """One OpenID Connect identity provider (Keycloak, Google, Entra ID, ...).

    Declared in ``DEPICTIO_AUTH_OIDC_PROVIDERS`` as a JSON list. ``client_id``
    and ``client_secret`` may be left out of the list and supplied instead as
    ``DEPICTIO_AUTH_OIDC_<ID>_CLIENT_ID`` / ``DEPICTIO_AUTH_OIDC_<ID>_CLIENT_SECRET``
    (``<ID>`` upper-cased, ``-`` as ``_``), so credentials can come from a
    secret store while the rest stays in plain configuration.
    """

    model_config = {"extra": "forbid"}

    id: str = Field(description="Stable identifier, used in URLs: [a-z0-9_-], max 32 chars")
    label: Optional[str] = Field(default=None, description="Sign-in button text")
    enabled: bool = True
    issuer: Optional[str] = Field(
        default=None,
        description="Expected issuer, e.g. https://idp.example.org/realms/example. "
        "Discovery defaults to <issuer>/.well-known/openid-configuration",
    )
    discovery_url: Optional[str] = Field(
        default=None, description="Explicit discovery document URL (overrides the issuer default)"
    )
    client_id: Optional[str] = None
    client_secret: Optional[SecretStr] = None
    scopes: list[str] = Field(default_factory=lambda: ["openid", "email", "profile"])
    redirect_uri: Optional[str] = Field(
        default=None,
        description="Callback URL registered at the provider. Defaults to "
        "<fastapi external url>/depictio/api/v1/auth/oidc/<id>/callback. Never taken "
        "from the request.",
    )
    claims: OIDCClaimMapping = Field(default_factory=OIDCClaimMapping)
    sso_provider: Optional[str] = Field(
        default=None, description="Value stored as user.sso_provider; defaults to the id"
    )
    assume_email_verified: bool = Field(
        default=False,
        description="Trust the email claim even without email_verified=true. Only for "
        "providers that assert verified emails and never send the claim.",
    )
    token_endpoint_auth_method: Literal["client_secret_basic", "client_secret_post", "none"] = (
        "client_secret_basic"
    )
    authorize_params: dict[str, str] = Field(
        default_factory=dict,
        description="Extra authorization request parameters (e.g. prompt, hd, acr_values)",
    )
    fetch_userinfo: bool = Field(
        default=True, description="Also read the userinfo endpoint (claims merged under the token)"
    )

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        v = v.strip().lower()
        if not _OIDC_PROVIDER_ID_RE.match(v):
            raise ValueError("OIDC provider id must match [a-z0-9][a-z0-9_-]{0,31}")
        return v

    @field_validator("scopes", mode="before")
    @classmethod
    def _split_scopes(cls, v: Any) -> Any:
        if isinstance(v, str):
            return [s for s in v.replace(",", " ").split() if s]
        return v

    @field_validator("scopes")
    @classmethod
    def _openid_scope(cls, v: list[str]) -> list[str]:
        if "openid" not in v:
            v = ["openid", *v]
        return v

    @field_validator(
        "label",
        "issuer",
        "discovery_url",
        "client_id",
        "redirect_uri",
        "sso_provider",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("client_secret", mode="before")
    @classmethod
    def _empty_secret_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @property
    def env_prefix(self) -> str:
        """Prefix of this provider's credential env vars."""
        return f"DEPICTIO_AUTH_OIDC_{self.id.upper().replace('-', '_')}_"

    @property
    def display_label(self) -> str:
        return self.label or f"Sign in with {self.id}"

    @property
    def stored_provider_name(self) -> str:
        return self.sso_provider or self.id

    @property
    def resolved_discovery_url(self) -> Optional[str]:
        if self.discovery_url:
            return self.discovery_url
        if self.issuer:
            return f"{self.issuer.rstrip('/')}/.well-known/openid-configuration"
        return None

    def missing_settings(self) -> list[str]:
        """Names of the settings this provider still needs before it can be used."""
        missing = []
        if not self.client_id:
            missing.append("client_id")
        if not self.resolved_discovery_url:
            missing.append("issuer or discovery_url")
        if self.token_endpoint_auth_method != "none" and not self.client_secret:
            missing.append("client_secret")
        return missing


class AuthConfig(BaseSettings):
    """Authentication and authorisation configuration."""

    keys_dir: Path = Field(
        default_factory=lambda: Path(__file__).parent.parent.parent.parent / "keys",
        description="Directory for JWT public/private key files",
    )
    keys_algorithm: Literal["RS256", "RS512", "ES256", "SHA256"] = Field(
        default="RS256", description="JWT signing algorithm"
    )
    cli_config_dir: Path = Field(
        default_factory=lambda: Path(__file__).parent.parent.parent.parent / ".depictio",
        description="Directory for CLI configuration files (admin token, etc.)",
    )
    internal_api_key_env: Optional[str] = Field(
        default=None,
        description="Internal API key for service-to-service communication (auto-generated if unset)",
    )
    provisioning_api_key_env: Optional[str] = Field(
        default=None,
        description="Shared secret used by pipelines to auto-provision user accounts "
        "(POST /auth/provision_user). Scoped to provisioning only; kept separate from "
        "internal_api_key. The provisioning endpoints are disabled when this is unset.",
    )
    magic_link_expiry_minutes: int = Field(
        default=15,
        description="Lifetime, in minutes, of a single-use magic-link login ticket",
    )
    unauthenticated_mode: bool = Field(default=False, description="Enable unauthenticated mode")
    single_user_mode: bool = Field(
        default=False,
        description="Enable single-user mode for personal/self-hosted instances. "
        "Grants admin privileges to the anonymous user for full functionality without authentication.",
    )
    public_mode: bool = Field(
        default=False,
        description="Enable public mode for public Depictio instances with sign-in modal",
        validation_alias=AliasChoices("public_mode", "unauthenticated_mode"),
    )
    demo_mode: bool = Field(
        default=False,
        description="Enable demo mode with guided tour tooltips for first-time users. "
        "Extends public mode with interactive onboarding hints.",
    )
    registration_disabled: bool = Field(
        default=False,
        description="Block self-service registration. When True, the /register "
        "endpoint returns 403 and the Register UI is hidden, so only "
        "pre-provisioned accounts can log in. Independent of public/single-user "
        "mode — use for private, login-required public-facing instances.",
    )
    password_login_disabled: bool = Field(
        default=False,
        description="Block email + password sign-in. When True the /auth/login "
        "endpoint returns 403 and the password form is hidden, leaving the "
        "OIDC providers as the only door in. /auth/register is refused too: "
        "a password account could never sign in, while SSO still creates "
        "accounts on first login (unlike registration_disabled, which stops "
        "that as well). Ignored unless at least one OIDC provider is enabled "
        "and configured, so a half-done configuration cannot lock every user out.",
    )
    public_admin_sign_in: bool = Field(
        default=True,
        description="Offer guests of a public instance an 'Admin sign-in' link to the "
        "password form, so its admins can get in without single sign-on. On by "
        "default; set DEPICTIO_AUTH_PUBLIC_ADMIN_SIGN_IN=false to hide it. Only the "
        "link: on a public instance /auth/login accepts admins only, fails closed "
        "when the rate limiter is down, and locks an account after repeated "
        "wrong passwords, whether the link is shown or not.",
    )
    public_access_code: Optional[SecretStr] = Field(
        default=None,
        description="Shared access code gating public mode. Public mode otherwise "
        "hands a temporary session to anyone who loads the page; with this set, a "
        "visitor must enter the code first, so a deployment can be link-shareable "
        "without being world-open. Ignored outside public/demo mode. It is a shared "
        "secret, not an account: everyone who passes it still gets their own "
        "throwaway user.",
    )
    # Anonymous read-only access from internal networks (#1526). An instance
    # behind single sign-on lets a visitor who has no session, but whose
    # address is in `internal_anonymous_allowed_networks`, read the projects
    # whose owner opted in (`Project.internal_anonymous_read`), and nothing
    # else. Off by default, and ignored in public and single-user mode (which
    # already answer token-less requests). See docs/internal-readonly-access.md.
    internal_anonymous_enabled: bool = Field(
        default=False,
        description="Let token-less visitors from internal_anonymous_allowed_networks read "
        "the projects whose owner opted in (Project.internal_anonymous_read), read-only. "
        "Off by default; needs a non-empty internal_anonymous_allowed_networks and a non-empty "
        "internal_anonymous_allowed_hosts (either one empty: the feature stays off). Ignored "
        "in public and single-user mode.",
    )
    internal_anonymous_trusted_proxies: list[str] | str = Field(
        default_factory=list,
        description="CIDRs of the reverse proxies (ingress controllers) whose "
        "X-Forwarded-For / X-Real-IP header names the visitor, as a comma-separated list "
        "in DEPICTIO_AUTH_INTERNAL_ANONYMOUS_TRUSTED_PROXIES. A request from any other peer "
        "is judged by its own TCP address and its forwarded headers are ignored. Empty: "
        "no forwarded header is trusted. A /0 range is refused.",
    )
    internal_anonymous_allowed_networks: list[str] | str = Field(
        default_factory=list,
        description="CIDRs of the internal clients that may read opted-in projects "
        "without signing in, as a comma-separated list in "
        "DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_NETWORKS (e.g. "
        "'10.0.0.0/8,192.168.0.0/16'). Empty: the feature stays off. A /0 range is refused.",
    )
    internal_anonymous_allowed_hosts: list[str] | str = Field(
        default_factory=list,
        description="Host names internal visitors reach the instance by (the Host header, "
        "port ignored), comma-separated in DEPICTIO_AUTH_INTERNAL_ANONYMOUS_ALLOWED_HOSTS. "
        "Required when internal_anonymous_enabled is on (e.g. 'depictio.intranet.example.org'): "
        "a request addressed to any other name is not an internal reader. This is what "
        "defeats DNS rebinding (a foreign page whose name was re-pointed at the instance, "
        "read from a browser on the internal network). Empty: the feature stays off.",
    )
    internal_anonymous_exports_enabled: bool = Field(
        default=False,
        description="Also let those internal visitors take offline copies of what they "
        "read: the static HTML export (the public build: no figure source) and, where "
        "reports render, the HTML report. A file leaves the network boundary, so this is "
        "a second opt-in. Limited per address, failing closed.",
    )
    # Project visibility in three positions: Private, Instance (every
    # signed-in account) and Public (anyone, without an account). Behind
    # sign-in, "Public" needs this switch: off, an owner cannot choose it and
    # projects already Public are read by signed-in accounts only. Ignored in
    # public mode (where `is_public` already means everyone) and single-user
    # mode. See docs/project-visibility.md.
    anonymous_public_projects_enabled: bool = Field(
        default=False,
        description="Let project owners choose the Public visibility on an instance behind "
        "sign-in: anyone, without an account and from any network, reads such a project "
        "read-only (its dashboards and data; no edits, comments, tokens or exports). Off by "
        "default. Ignored in public mode, where a public project is already open to "
        "everyone, and in single-user mode.",
    )
    anonymous_user_email: str = Field(
        default="anonymous@depict.io",
        description="Default anonymous user email",
    )
    temporary_user_expiry_hours: int = Field(
        default=24,
        description="Number of hours until temporary users expire",
    )
    temporary_user_expiry_minutes: int = Field(
        default=0,
        description="Number of minutes until temporary users expire",
    )

    # OpenID Connect SSO: one or more providers, one sign-in button each.
    oidc_providers: list[OIDCProviderConfig] = Field(
        default_factory=list,
        description="OIDC identity providers, JSON list in DEPICTIO_AUTH_OIDC_PROVIDERS. "
        "See OIDCProviderConfig for the keys.",
    )

    # Google OAuth (DEPRECATED): still read for one release and mapped onto an
    # OIDC provider with id "google" (see _resolve_oidc_providers). Declare
    # Google in oidc_providers instead.
    google_oauth_enabled: bool = Field(
        default=False, description="Deprecated: declare Google in oidc_providers"
    )
    google_oauth_client_id: Optional[str] = Field(
        default=None, description="Deprecated: see google_oauth_enabled"
    )
    google_oauth_client_secret: Optional[str] = Field(
        default=None, description="Deprecated: see google_oauth_enabled"
    )
    google_oauth_redirect_uri: Optional[str] = Field(
        default=None, description="Deprecated: see google_oauth_enabled"
    )

    @field_validator("oidc_providers", mode="after")
    @classmethod
    def _unique_provider_ids(cls, v: list[OIDCProviderConfig]) -> list[OIDCProviderConfig]:
        ids = [p.id for p in v]
        if len(ids) != len(set(ids)):
            raise ValueError("oidc_providers ids must be unique")
        return v

    @field_validator(
        "trusted_proxies",
        "internal_anonymous_trusted_proxies",
        "internal_anonymous_allowed_networks",
        mode="after",
    )
    @classmethod
    def _cidr_list(cls, v: list[str] | str) -> list[str]:
        """Comma-separated or JSON list of CIDRs, each one checked.

        A malformed entry stops the server rather than being skipped: an
        allowlist that silently lost a line, or a trusted-proxy list that
        silently kept one, is worse than a failed start. ``/0`` would make the
        feature public, or trust every peer's forwarded header, so it is refused.
        """
        import ipaddress

        entries = [e.strip() for e in v.split(",")] if isinstance(v, str) else list(v)
        cleaned: list[str] = []
        for entry in entries:
            if not entry:
                continue
            try:
                network = ipaddress.ip_network(str(entry).strip(), strict=False)
            except ValueError as exc:
                raise ValueError(f"Not a network (CIDR): {entry!r}") from exc
            if network.prefixlen == 0:
                raise ValueError(
                    f"{entry!r} covers every address; list the internal ranges explicitly"
                )
            cleaned.append(str(network))
        return cleaned

    @field_validator("internal_anonymous_allowed_hosts", mode="after")
    @classmethod
    def _host_list(cls, v: list[str] | str) -> list[str]:
        """Comma-separated or JSON list of bare host names, lowercased."""
        entries = [e.strip() for e in v.split(",")] if isinstance(v, str) else list(v)
        cleaned: list[str] = []
        for entry in entries:
            host = str(entry).strip().lower().rstrip(".")
            if not host:
                continue
            if "/" in host or "*" in host or " " in host:
                raise ValueError(f"Not a host name: {entry!r} (no scheme, path or wildcard)")
            cleaned.append(host)
        return cleaned

    trusted_proxies: list[str] | str = Field(
        default_factory=list,
        description="CIDRs of the reverse proxies (ingress controllers, the viewer's nginx) "
        "whose X-Forwarded-For / X-Real-IP header names the visitor, as a comma-separated list "
        "in DEPICTIO_AUTH_TRUSTED_PROXIES. The per-address rate limits (login, access code, "
        "registration) and the usage statistics key on that address. A request from any other "
        "peer is keyed by its own TCP address and its forwarded headers are ignored; empty: "
        "no forwarded header is trusted, so everything behind a proxy shares the proxy's "
        "address. List the proxies only, never the clients' own range (an EMBL-wide 10.0.0.0/8 "
        "would let any internal client forge its address). The internal read-only access "
        "setting `internal_anonymous_trusted_proxies` is added to this list. A /0 range is refused.",
    )
    login_failures_per_ip_max: int = Field(
        default=10,
        ge=1,
        description=(
            "Wrong passwords one address may submit to `/auth/login` per `login_window_s` "
            "before further attempts are refused with a 429. Successful sign-ins are not "
            "counted. The address is the visitor's, read from the proxy headers."
        ),
    )
    login_window_s: int = Field(
        default=60, ge=1, description="Window of the per-address login failure limit, in seconds."
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_AUTH_", case_sensitive=False)

    def __init__(self, **data: Any) -> None:
        super().__init__(**data)

        import os

        # Manually read environment variables if not set
        # This is needed because Pydantic v2 nested BaseSettings don't automatically
        # read environment variables when instantiated via default_factory
        if self.internal_api_key_env is None:
            self.internal_api_key_env = os.getenv("DEPICTIO_AUTH_INTERNAL_API_KEY")

        if self.provisioning_api_key_env is None:
            self.provisioning_api_key_env = os.getenv("DEPICTIO_AUTH_PROVISIONING_API_KEY")

        # Read auth mode environment variables
        env_public_mode = os.getenv("DEPICTIO_AUTH_PUBLIC_MODE", "").lower()
        if env_public_mode in ("true", "1", "yes"):
            object.__setattr__(self, "public_mode", True)

        env_single_user_mode = os.getenv("DEPICTIO_AUTH_SINGLE_USER_MODE", "").lower()
        if env_single_user_mode in ("true", "1", "yes"):
            object.__setattr__(self, "single_user_mode", True)

        env_unauthenticated_mode = os.getenv("DEPICTIO_AUTH_UNAUTHENTICATED_MODE", "").lower()
        if env_unauthenticated_mode in ("true", "1", "yes"):
            object.__setattr__(self, "unauthenticated_mode", True)

        env_demo_mode = os.getenv("DEPICTIO_AUTH_DEMO_MODE", "").lower()
        if env_demo_mode in ("true", "1", "yes"):
            object.__setattr__(self, "demo_mode", True)

        env_registration_disabled = os.getenv("DEPICTIO_AUTH_REGISTRATION_DISABLED", "").lower()
        if env_registration_disabled in ("true", "1", "yes"):
            object.__setattr__(self, "registration_disabled", True)

        env_password_login_disabled = os.getenv("DEPICTIO_AUTH_PASSWORD_LOGIN_DISABLED", "").lower()
        if env_password_login_disabled in ("true", "1", "yes"):
            object.__setattr__(self, "password_login_disabled", True)

        # On by default, so unlike the flags above this one must also read "off".
        env_public_admin_sign_in = os.getenv("DEPICTIO_AUTH_PUBLIC_ADMIN_SIGN_IN", "").lower()
        if env_public_admin_sign_in in ("true", "1", "yes"):
            object.__setattr__(self, "public_admin_sign_in", True)
        elif env_public_admin_sign_in in ("false", "0", "no"):
            object.__setattr__(self, "public_admin_sign_in", False)

        object.__setattr__(self, "oidc_providers", self._resolve_oidc_providers())

    def _resolve_oidc_providers(self) -> list[OIDCProviderConfig]:
        """Apply per-provider credential env vars and the legacy Google mapping.

        ``DEPICTIO_AUTH_OIDC_<ID>_CLIENT_ID`` / ``_CLIENT_SECRET`` win over the
        values in the JSON list, so credentials can live in a secret store.

        The deprecated ``DEPICTIO_AUTH_GOOGLE_OAUTH_*`` variables become a
        provider with id ``google`` unless the list already declares one. Its
        redirect URI is kept as configured: it is the one registered at Google
        (historically the viewer's ``/auth/google/callback``, which forwards to
        the OIDC callback), so an existing deployment keeps working unchanged.
        """
        import os

        resolved: list[OIDCProviderConfig] = []
        for provider in self.oidc_providers:
            updates: dict[str, Any] = {}
            env_id = os.getenv(f"{provider.env_prefix}CLIENT_ID", "").strip()
            if env_id:
                updates["client_id"] = env_id
            env_secret = os.getenv(f"{provider.env_prefix}CLIENT_SECRET", "").strip()
            if env_secret:
                updates["client_secret"] = SecretStr(env_secret)
            resolved.append(provider.model_copy(update=updates) if updates else provider)

        if self.google_oauth_enabled and not any(p.id == "google" for p in resolved):
            resolved.append(
                OIDCProviderConfig(
                    id="google",
                    label="Sign in with Google",
                    issuer="https://accounts.google.com",
                    discovery_url=GOOGLE_OIDC_DISCOVERY_URL,
                    client_id=self.google_oauth_client_id or None,
                    client_secret=(
                        SecretStr(self.google_oauth_client_secret)
                        if self.google_oauth_client_secret
                        else None
                    ),
                    redirect_uri=self.google_oauth_redirect_uri or None,
                    sso_provider="google",
                )
            )
        return resolved

    @property
    def enabled_oidc_providers(self) -> list[OIDCProviderConfig]:
        """Providers that are switched on and fully configured, in declared order."""
        return [p for p in self.oidc_providers if p.enabled and not p.missing_settings()]

    def get_oidc_provider(self, provider_id: str) -> Optional[OIDCProviderConfig]:
        """An enabled, fully configured provider by id, or None."""
        for provider in self.enabled_oidc_providers:
            if provider.id == provider_id:
                return provider
        return None

    @property
    def sso_enabled(self) -> bool:
        """True when at least one OIDC provider can be used to sign in."""
        return bool(self.enabled_oidc_providers)

    @computed_field
    @property
    def is_single_user_mode(self) -> bool:
        """Returns True if single-user mode is enabled.

        Single-user mode provides full admin functionality for personal instances.
        """
        return self.single_user_mode

    @computed_field
    @property
    def is_public_mode(self) -> bool:
        """Returns True if public mode is enabled.

        Public mode allows anonymous access with optional sign-in for interactive features.
        """
        return self.public_mode or self.unauthenticated_mode

    @computed_field
    @property
    def is_demo_mode(self) -> bool:
        """Returns True if demo mode is enabled.

        Demo mode extends public mode with guided tour tooltips for first-time users.
        """
        return self.demo_mode

    @computed_field
    @property
    def requires_anonymous_user(self) -> bool:
        """Returns True if any mode requiring anonymous user is enabled."""
        return self.is_single_user_mode or self.is_public_mode

    @computed_field
    @property
    def is_public_access_code_required(self) -> bool:
        """Returns True if public mode should ask for the shared access code.

        Only meaningful in public mode: outside it the code gates nothing, and
        reporting it as required would put a lock on a door that is not there.
        """
        return bool(self.public_access_code and self.is_public_mode)

    def verify_public_access_code(self, candidate: str | None) -> bool:
        """Constant-time check of a submitted access code."""
        if not self.is_public_access_code_required:
            return True
        if not candidate:
            return False
        return secrets.compare_digest(
            candidate,
            self.public_access_code.get_secret_value(),  # type: ignore[possibly-unbound-attribute]
        )

    @computed_field
    @property
    def is_password_login_disabled(self) -> bool:
        """Returns True if email + password sign-in should be refused.

        Conditioned on an SSO door (an enabled, configured OIDC provider)
        actually existing: the flag on its own would leave a deployment with no way in
        at all, and an operator who sets it while forgetting the SSO vars should
        get their password form back rather than a locked front door. Read this,
        not the raw flag.
        """
        return self.password_login_disabled and self.sso_enabled

    @computed_field
    @property
    def internal_api_key(self) -> str:
        """
        Get the internal API key using the existing key_utils_base functions.
        This maintains consistency and avoids code duplication.
        """
        if self.internal_api_key_env:
            return self.internal_api_key_env

        from depictio.api.v1.key_utils_base import _load_or_generate_api_internal_key

        return _load_or_generate_api_internal_key(
            keys_dir=self.keys_dir,
            algorithm=self.keys_algorithm,
        )

    @computed_field
    @property
    def provisioning_api_key(self) -> str | None:
        """Shared secret for pipeline-side user provisioning.

        Unlike ``internal_api_key`` this is never auto-generated: when it is
        unset the provisioning endpoints are disabled, so an instance does not
        silently expose account creation.
        """
        return self.provisioning_api_key_env or None


class AuthBootstrapConfig(BaseSettings):
    """First-boot admin (and optional CI test user) seeding.

    Replaces the legacy ``initial_users.yaml`` file. On startup the bootstrap
    creates the admin user *only* when no admin exists in MongoDB; on
    subsequent boots it is a no-op so operator-set passwords survive
    container restarts and Helm wipe-jobs.
    """

    admin_email: str = Field(
        default="",
        description=(
            "Email address used to seed the initial admin. REQUIRED in server context "
            "when no admin yet exists in MongoDB. Set via DEPICTIO_BOOTSTRAP_ADMIN_EMAIL."
        ),
    )
    admin_password: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Password for the bootstrap admin. REQUIRED, ≥8 characters. "
            "Set via DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD."
        ),
    )
    admin_password_generated: bool = Field(
        default=False,
        description=(
            "The bootstrap password was made up by a tool, not chosen by a person "
            "(`depictio local up` and `local export` set this). The admin then starts "
            "unclaimed: in single-user mode its owner sets an email and a password "
            "without being asked for one nobody saw."
        ),
    )

    # Optional CI / dev test user. Off by default; CI sets the flag to true and
    # the existing fixture credentials keep working so the Cypress + workflow
    # tests are zero-touch.
    seed_test_user: bool = Field(
        default=False,
        description=(
            "When true, also seed a non-admin user for CI/Cypress fixtures. Disabled by "
            "default — production deployments must leave this off."
        ),
    )
    test_user_email: str = Field(
        default="test_user@example.com",
        description="Email for the seeded CI test user (only consulted when seed_test_user=true).",
    )
    test_user_password: SecretStr = Field(
        default=SecretStr("test_pwd"),
        description=(
            "Password for the seeded CI test user. Only used when seed_test_user=true. "
            "Override via DEPICTIO_BOOTSTRAP_TEST_USER_PASSWORD."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_BOOTSTRAP_", case_sensitive=False)


# ── Infrastructure ────────────────────────────────────────────────────────────


class LoggingConfig(BaseSettings):
    """Application logging configuration."""

    verbosity_level: str = Field(
        default="ERROR", description="Log verbosity level (DEBUG, INFO, WARNING, ERROR, CRITICAL)"
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_LOGGING_")


class CacheConfig(BaseSettings):
    """Redis cache configuration settings."""

    # Redis connection settings
    redis_host: str = Field(default="redis", description="Redis server hostname")
    redis_port: int = Field(default=6379, description="Redis server port")
    redis_password: str | None = Field(default=None, description="Redis password")
    redis_db: int = Field(default=0, description="Redis database number")
    redis_ssl: bool = Field(default=False, description="Use SSL for Redis connection")

    # Cache behavior settings
    enable_redis_cache: bool = Field(
        default=True, description="Enable Redis caching for DataFrames"
    )
    fallback_to_memory: bool = Field(
        default=True, description="Fallback to in-memory cache if Redis fails"
    )

    # Cache expiration settings
    default_ttl: int = Field(default=3600, description="Default cache TTL in seconds (1 hour)")
    dataframe_ttl: int = Field(
        default=1800, description="DataFrame cache TTL in seconds (30 minutes)"
    )

    # Cache limits
    max_dataframe_size_mb: int = Field(
        default=100, description="Maximum DataFrame size to cache (MB)"
    )
    redis_max_memory_mb: int = Field(default=1024, description="Redis max memory limit (MB)")

    # Cache key settings
    cache_key_prefix: str = Field(default="depictio:df:", description="Prefix for cache keys")
    cache_version: str = Field(default="v1", description="Cache version for key namespacing")

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_CACHE_")


class CeleryConfig(BaseSettings):
    """Celery task queue configuration for background processing."""

    # Redis broker settings (uses same Redis as cache but different DB)
    broker_host: str = Field(default="redis", description="Redis broker hostname")
    broker_port: int = Field(default=6379, description="Redis broker port")
    broker_password: Optional[str] = Field(default=None, description="Redis broker password")
    broker_db: int = Field(default=1, description="Redis database for Celery broker")

    # Result backend settings
    result_backend_host: str = Field(default="redis", description="Redis result backend hostname")
    result_backend_port: int = Field(default=6379, description="Redis result backend port")
    result_backend_password: Optional[str] = Field(
        default=None, description="Redis result backend password"
    )
    result_backend_db: int = Field(default=2, description="Redis database for Celery results")

    # Worker settings
    # NOTE: these two fields document the intended worker topology but are NOT
    # currently wired into worker startup — ``docker-images/run_celery_worker.sh``
    # passes ``--concurrency=$DEPICTIO_CELERY_WORKERS`` and no ``--pool`` (so the
    # worker runs Celery's default ``prefork``). Defaults are kept aligned with
    # that reality; raise throughput via ``DEPICTIO_CELERY_WORKERS``.
    worker_concurrency: int = Field(default=4, description="Number of concurrent worker processes")
    worker_pool: str = Field(
        default="prefork", description="Worker pool type (prefork, threads, processes)"
    )
    worker_prefetch_multiplier: int = Field(default=1, description="Worker prefetch multiplier")
    worker_max_tasks_per_child: int = Field(
        default=50, description="Max tasks per worker before restart"
    )

    # Task settings
    task_soft_time_limit: int = Field(
        default=300, description="Task soft time limit in seconds (5min)"
    )
    task_time_limit: int = Field(default=600, description="Task hard time limit in seconds (10min)")
    result_expires: int = Field(default=3600, description="Task result expiration in seconds (1hr)")

    # Queue settings
    default_queue: str = Field(
        default="dashboard_tasks",
        description=(
            "Historical value only — NOT applied. celery_app pins "
            "task_default_queue to 'celery', which is the queue the shipped "
            "worker command actually consumes. Applying this value would route "
            "every task to a queue nothing listens on."
        ),
    )
    ingestion_queue: str = Field(
        default="ingestion",
        description="Queue for offloaded ingestion tasks, consumed by the dedicated "
        "ingestion worker so a 20-minute table read cannot starve dashboard callbacks.",
    )
    export_queue: str = Field(
        default="export",
        description="Queue for the notebook export's headless browser passes "
        "(`depictio.embed.extract_figure`). Its own queue because each pass can "
        "dispatch a compute task (an embedding, a heatmap) on the default queue and "
        "wait for it: on one shared pool the two wait for each other's slots.",
    )
    report_queue: str = Field(
        default="report",
        description="Queue for rendered notebook reports (`render_notebook_report`). "
        "A report holds its slot for minutes while its tiles' browser passes run on "
        "the export queue, so the two must not share a pool of one.",
    )

    # Monitoring settings
    worker_send_task_events: bool = Field(default=True, description="Enable task event monitoring")
    task_send_sent_event: bool = Field(default=True, description="Send task sent events")

    # FastAPI offload settings — wraps preview/render endpoints with a
    # non-blocking poll on a Celery task so heavy Polars/Plotly work runs on
    # the worker process instead of pinning an API worker.
    offload_preview: bool = Field(
        default=True,
        description="Always offload component-design preview endpoints (/figure/preview etc.) to Celery",
    )
    offload_rendering: bool = Field(
        default=False,
        description=(
            "Force-offload ALL dashboard render endpoints (/dashboards/render_*) to "
            "Celery regardless of cost. Off by default: renders offload adaptively by "
            "size/type (see offload_size_threshold_bytes) so cheap interactive figures "
            "stay inline and skip the broker + result-backend round-trip."
        ),
    )
    offload_size_threshold_bytes: int = Field(
        default=50 * 1024 * 1024,
        description=(
            "Source Delta-table size (bytes) at/above which a dashboard render is "
            "offloaded to Celery even when offload_rendering is off; below it renders "
            "run inline. Coarse proxy for build cost pending the #4 render benchmark. "
            "Set to 0 to disable size-based offload."
        ),
    )
    offload_timeout_seconds: float = Field(
        default=30.0,
        description="Per-request Celery offload timeout (seconds) before HTTP 504",
    )

    @computed_field
    @property
    def _redis_password(self) -> str:
        """Get Redis password from environment, fallback to cache password or default."""
        if self.broker_password:
            return self.broker_password
        import os

        redis_password = os.getenv("REDIS_PASSWORD", "")
        return redis_password

    @computed_field
    @property
    def broker_url(self) -> str:
        """Construct Redis broker URL."""
        password = self._redis_password
        if password and password != "":
            return f"redis://:{password}@{self.broker_host}:{self.broker_port}/{self.broker_db}"
        return f"redis://{self.broker_host}:{self.broker_port}/{self.broker_db}"

    @computed_field
    @property
    def result_backend_url(self) -> str:
        """Construct Redis result backend URL."""
        result_password = self.result_backend_password or self._redis_password
        if result_password and result_password != "":
            return f"redis://:{result_password}@{self.result_backend_host}:{self.result_backend_port}/{self.result_backend_db}"
        return f"redis://{self.result_backend_host}:{self.result_backend_port}/{self.result_backend_db}"

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_CELERY_")


class S3CacheConfig(BaseSettings):
    """S3 file caching configuration for MultiQC and other S3 operations.

    The cache directory stores downloaded S3 files locally to avoid repeated downloads.
    Default location is ~/.depictio/s3_cache (persistent across restarts).

    Environment variable: DEPICTIO_S3_CACHE_DIR
    Example: export DEPICTIO_S3_CACHE_DIR=/data/depictio_s3_cache

    Note: The previous default /tmp/depictio_s3_cache was ephemeral and caused
    repeated downloads after system restarts.
    """

    cache_dir: str = Field(
        default="~/.depictio/s3_cache",
        description="Local directory for S3 file cache. Use DEPICTIO_S3_CACHE_DIR to override.",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_S3_")


class MultiQCPrerenderConfig(BaseSettings):
    """Disk-persistent storage for pre-rendered MultiQC Plotly figures.

    Phase 2 of the MultiQC caching story: the Celery build task writes each
    rendered figure as a gzipped JSON dict under
    ``<prerender_dir>/<dc_id>/<sha>.json.gz``. The render endpoint reads from
    here on Redis miss so a FLUSHALL / container restart never re-pays the
    76s parse+build cost.

    Environment variable: DEPICTIO_MULTIQC_PRERENDER_DIR
    Example (compose): DEPICTIO_MULTIQC_PRERENDER_DIR=/app/multiqc_prerender
    """

    prerender_dir: str = Field(
        default="~/.depictio/multiqc_prerender",
        description=(
            "Local directory for pre-rendered MultiQC figures. Use "
            "DEPICTIO_MULTIQC_PRERENDER_DIR to override (the dev compose mounts "
            "./${DATA_DIR}/multiqc_prerender to /app/multiqc_prerender)."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_MULTIQC_")


class RemoteConfig(BaseSettings):
    """Policy for fetching user-supplied remote URLs (scan modes url/manifest).

    Source of truth for the SSRF gateway in ``depictio.api.v1.remote_fetch``.
    The gateway instantiates this section on every call instead of reading the
    ``settings`` singleton, so the CLI and the Celery worker apply the very same
    policy without importing the full API configuration.

    Environment variables: ``DEPICTIO_REMOTE_<FIELD>`` (upper-cased field name).
    A malformed value fails validation at the first fetch instead of silently
    falling back to a default.
    """

    allow_http: bool = Field(
        default=False,
        description=(
            "Accept plain http:// URLs in addition to https:// and s3://. Off by "
            "default: the gateway and the models reject http:// locations. Turn on "
            "for local or airgapped deployments that serve data without TLS."
        ),
    )
    url_allowlist: str = Field(
        default="",
        description=(
            "Comma-separated host names the gateway may fetch from. Exclusive while "
            "set: any host not listed is rejected, and a listed host skips the "
            "private/loopback address rejection (this is how internal deployments "
            "and tests opt a 127.0.0.1 or intranet host in). Empty accepts every "
            "public host."
        ),
    )
    url_denylist: str = Field(
        default="",
        description=(
            "Comma-separated host names the gateway always rejects. Checked before "
            "the allowlist, so a host present in both lists is denied."
        ),
    )
    max_download_bytes: int = Field(
        default=500 * 1024 * 1024,
        ge=1,
        description=(
            "Size cap in bytes for a single remote download (data file or manifest). "
            "Downloads stream and abort, removing the partial file, once the cap is "
            "exceeded."
        ),
    )
    public_s3_buckets: str = Field(
        default="",
        description=(
            "Comma-separated S3 locations readable without credentials, each either "
            "'bucket' or 'bucket/prefix'. Empty by default, so unsigned access is "
            "opt-in. A bucket listed here is read with the signature disabled; every "
            "other s3:// URL needs the project's storage settings (or, on the server, "
            "an entry in credentialed_s3_buckets). The list is consulted before any "
            "request goes out, so naming a bucket that is not on it never turns into "
            "an existence or region oracle."
        ),
    )
    credentialed_s3_buckets: str = Field(
        default="",
        description=(
            "Comma-separated S3 locations the API and the Celery worker may read with "
            "their own ambient credentials (the AWS default chain: environment, IAM "
            "role, web identity), same 'bucket' or 'bucket/prefix' syntax as "
            "public_s3_buckets. Empty by default. Without an entry here, a server-side "
            "read of an s3:// location that is neither public nor covered by the "
            "project's storage settings is refused, and the instance's own S3 "
            "credentials are never used for a user-supplied location. Any user of "
            "the instance can read what is listed here, so list only data every user "
            "may see."
        ),
    )
    timeout_s: float = Field(
        default=30.0,
        gt=0,
        description=(
            "httpx timeout in seconds applied to each connect/read/write operation "
            "of a remote fetch (not a total download time)."
        ),
    )
    max_redirects: int = Field(
        default=3,
        ge=0,
        description=(
            "Maximum redirect hops followed for a remote URL. The gateway re-validates "
            "every Location against this policy before following it."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_REMOTE_")


class LocalDataConfig(BaseSettings):
    """Folders on the server's own disk that a project may be created from.

    For ``depictio local``, where the server is the user's own computer: the
    browser can then name a run folder on it, and list folders to pick one.
    Off unless ``roots`` is set, and even then only in single-user mode and in
    server context (see :func:`local_data_policy`): a shared server must never
    read its own disk for whoever asks.

    Environment variable: ``DEPICTIO_LOCAL_DATA_ROOTS``.
    """

    roots: str = Field(
        default="",
        description=(
            "Comma-separated absolute folders (or '~/...') a run folder may be read from, "
            "e.g. '~,/Volumes/data'. Empty, the default, turns local folders off. Even "
            "below a root, hidden folders and the folders Depictio keeps for itself "
            "(keys, admin token, backups, the local home) are never read. Honoured only "
            "with DEPICTIO_AUTH_SINGLE_USER_MODE."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_LOCAL_DATA_")

    @property
    def root_list(self) -> list[str]:
        """``roots`` as a list, blanks dropped."""
        return [root.strip() for root in self.roots.split(",") if root.strip()]


# Every environment variable the local-data policy is built from: the cache key
# of `_local_data_policy_for`, so a changed setting builds a new policy.
_LOCAL_POLICY_ENV: tuple[str, ...] = (
    "DEPICTIO_CONTEXT",
    "DEPICTIO_AUTH_SINGLE_USER_MODE",
    "DEPICTIO_LOCAL_DATA_ROOTS",
    "DEPICTIO_LOCAL_HOME",
    "DEPICTIO_AUTH_KEYS_DIR",
    "DEPICTIO_AUTH_CLI_CONFIG_DIR",
    "DEPICTIO_BACKUP_BASE_DIR",
    "DEPICTIO_BACKUP_BACKUP_DIR",
    "DEPICTIO_BACKUP_S3_LOCAL_BACKUP_DIR",
    "HOME",
    "TMPDIR",
)


def local_data_policy() -> "LocalDataPolicy | None":
    """The policy local folders are read under, or None when they are off.

    On only in server context, in single-user mode, and with at least one root
    in ``DEPICTIO_LOCAL_DATA_ROOTS``. Built from the environment rather than
    the ``settings`` singleton, like :class:`RemoteConfig`, so the API, the
    Celery worker and the CLI read paths judge a path alike; cached on that
    environment, since the read paths ask once per file.
    """
    return _local_data_policy_for(tuple(os.environ.get(name) for name in _LOCAL_POLICY_ENV))


def local_data_roots_enabled() -> bool:
    """Whether this server reads run folders on its own disk (see :func:`local_data_policy`)."""
    return local_data_policy() is not None


#: The reference projects, which ship their data files inside the package.
BUNDLED_PROJECTS_DIR: Path = Path(__file__).parents[3] / "projects"


def server_may_read_local_file(path: str) -> bool:
    """Whether the server may open a local path a user registered, as is.

    Below the bundled reference projects, inside one of the server's own
    ``depictio_*`` upload folders of the temporary directory (uploads are
    written and scanned there, whatever the local-data policy), or wherever
    that policy lets the server read (``depictio local``). Not the rest of the
    temporary directory: other processes leave files there, configurations
    with credentials among them. Anywhere else the path is only a string from
    a project's configuration or a CLI scan, and opening it would hand back
    whatever the server process can read, its own keys included.
    """
    if not isinstance(path, str) or "\x00" in path or not os.path.isabs(path):
        return False
    real = os.path.realpath(path)
    bundled = os.path.realpath(BUNDLED_PROJECTS_DIR)
    if real.startswith(bundled + os.sep):
        return True
    tmp = os.path.realpath(tempfile.gettempdir())
    if real.startswith(tmp + os.sep):
        parts = os.path.relpath(real, tmp).split(os.sep)
        if len(parts) >= 2 and parts[0].startswith("depictio_"):
            return True
    policy = local_data_policy()
    return policy is not None and policy.allows_read(path)


def remote_browse_enabled() -> bool:
    """Whether an administrator listed S3 locations every user may browse for a run
    folder: ``DEPICTIO_REMOTE_PUBLIC_S3_BUCKETS`` or ``..._CREDENTIALED_S3_BUCKETS``.

    Read from the environment like the gateway reads it. A malformed
    ``DEPICTIO_REMOTE_*`` value turns browsing off here, logged, rather than
    failing the page-load request that carries the flag; the reads themselves
    still fail on it loudly.
    """
    from pydantic import ValidationError

    from depictio.models.s3_access import parse_bucket_list

    try:
        remote = RemoteConfig()
    except ValidationError as exc:
        _warn(f"Remote S3 browsing is off: the DEPICTIO_REMOTE_* settings are invalid ({exc})")
        return False
    return bool(
        parse_bucket_list(remote.public_s3_buckets)
        or parse_bucket_list(remote.credentialed_s3_buckets)
    )


@functools.lru_cache(maxsize=8)
def _local_data_policy_for(_env: tuple[str | None, ...]) -> "LocalDataPolicy | None":
    # Imported here: this module is the earliest import in every context.
    from depictio.models.local_access import LocalDataPolicy
    from depictio.models.utils import get_depictio_context

    if get_depictio_context().strip().lower() == "cli":
        return None
    roots = LocalDataConfig().root_list
    if not roots:
        return None
    auth = AuthConfig()
    if not auth.is_single_user_mode:
        return None
    backup = BackupConfig()
    home = os.path.expanduser("~")
    denied = [
        os.path.join(home, ".depictio"),
        os.environ.get("DEPICTIO_LOCAL_HOME", ""),
        str(auth.keys_dir),
        str(auth.cli_config_dir),
        backup.backup_path,
        backup.s3_local_backup_path,
    ]
    # Read by the server itself: uploads are written to the temporary directory
    # and scanned from there, and the reference projects ship their data files
    # inside the package. Never browsable, never a data root.
    server_dirs = [tempfile.gettempdir(), str(BUNDLED_PROJECTS_DIR)]
    return LocalDataPolicy.build(roots, denied=denied, server_dirs=server_dirs, home=home)


# ── Optional Features ─────────────────────────────────────────────────────────


class JBrowseConfig(BaseSettings):
    """JBrowse genome browser (``jbrowse`` component, ``genomic_tracks`` DCs).

    The browser is embedded in the viewer and every track byte goes through the
    API's Range proxy, so there is no JBrowse server to deploy. Tracks stored
    in Depictio's own bucket are always served; tracks *read in place* from a
    remote ``https://`` host or ``s3://`` bucket are refused unless that host or
    bucket is allow-listed here.
    """

    enabled: bool = Field(default=True, description="Enable the genome browser component")
    # The nf-core AWS megatest bucket is public, anonymous and read-only: the
    # shipped examples and the nf-core templates' TRACKS_URI read it in place.
    remote_https_hosts: str = Field(
        default="nf-core-awsmegatests.s3-eu-west-1.amazonaws.com",
        description="Comma-separated hostnames the track proxy may read https:// tracks "
        "from (exact match, e.g. 'nf-core-awsmegatests.s3-eu-west-1.amazonaws.com')",
    )
    remote_s3_buckets: str = Field(
        default="nf-core-awsmegatests",
        description="Comma-separated S3 buckets the track proxy may read s3:// tracks from "
        "with the server's credentials. Any user who can open a DC pointing at a listed "
        "bucket can read it; Depictio's own data bucket is never readable by URL.",
    )
    remote_s3_endpoint_url: str | None = Field(
        default=None,
        description="Endpoint for remote s3:// tracks (default: AWS). Public buckets are "
        "read anonymously when no credentials are configured for them.",
    )
    remote_s3_region: str = Field(default="eu-west-1", description="Region for remote s3://")
    remote_s3_access_key: str | None = Field(
        default=None, description="Access key for remote s3:// buckets (anonymous if unset)"
    )
    remote_s3_secret_key: SecretStr | None = Field(
        default=None, description="Secret key for remote s3:// buckets"
    )
    preset_access: Literal["proxy", "direct"] = Field(
        default="proxy",
        description="How the browser reads the built-in assemblies' UCSC files: 'proxy' "
        "through the API (one origin, works behind browser-side firewalls, small files "
        "cached), or 'direct' from hgdownload.soe.ucsc.edu (CORS + Range, no API load)",
    )
    ucsc_tracks_enabled: bool = Field(
        default=True,
        description="Resolve components' `ucsc_tracks` through the UCSC REST API",
    )
    ucsc_api_url: str = Field(
        default="https://api.genome.ucsc.edu",
        description="UCSC REST API the UCSC track catalogue is read from",
    )
    ucsc_catalog_ttl_s: int = Field(
        default=24 * 3600,
        ge=60,
        description="How long a genome's UCSC track catalogue is cached in the API process",
    )
    remote_timeout_s: float = Field(default=30.0, gt=0, description="Remote read timeout")
    max_range_mb: int = Field(
        default=64,
        ge=1,
        description="Largest byte range served in one request (JBrowse reads in small "
        "blocks; this caps an open-ended 'bytes=0-' on a large BAM)",
    )
    max_full_read_mb: int = Field(
        default=256,
        ge=1,
        description="Largest file served whole when the browser sends no Range header "
        "(plain BED/GFF/VCF are read whole; index them for larger files)",
    )
    url_ttl_s: int = Field(
        default=6 * 3600,
        ge=60,
        description="Lifetime of the signed track URLs handed to the browser",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_JBROWSE_")

    @property
    def https_hosts(self) -> frozenset[str]:
        return frozenset(h.strip().lower() for h in self.remote_https_hosts.split(",") if h.strip())

    @property
    def s3_buckets(self) -> frozenset[str]:
        return frozenset(b.strip() for b in self.remote_s3_buckets.split(",") if b.strip())


class StructureResolverSettings(BaseSettings):
    """Server-side lookup of protein structures for the molecule_3d viz kind.

    When enabled, ``POST /advanced_viz/structure/resolve`` turns a UniProt
    accession, a gene name plus taxon, or an amino-acid sequence into a PDB
    file: AlphaFold DB for known proteins, ESMFold for short sequences. What
    leaves the server is exactly that identifier or sequence, sent to EBI
    (AlphaFold DB), UniProt or Meta's ESM Atlas. Off by default for that reason.
    Resolved files are cached in the deployment's bucket under ``cache_prefix``.
    """

    enabled: bool = Field(
        default=False,
        description=(
            "Allow the structure resolver to call AlphaFold DB, UniProt and ESMFold. "
            "Off by default: accessions, gene names or sequences leave the server."
        ),
    )
    afdb_base_url: str = Field(
        default="https://alphafold.ebi.ac.uk", description="AlphaFold DB base URL"
    )
    uniprot_base_url: str = Field(
        default="https://rest.uniprot.org", description="UniProt REST base URL"
    )
    esmfold_url: str = Field(
        default="https://api.esmatlas.com/foldSequence/v1/pdb/",
        description="ESMFold endpoint: POST a sequence as text/plain, get PDB text back",
    )
    timeout_s: float = Field(
        default=60.0,
        gt=0,
        description="Timeout of each upstream request; a cold ESMFold fold takes tens of seconds",
    )
    total_timeout_s: float = Field(
        default=120.0,
        gt=0,
        description=(
            "Wall-time budget of one resolve request across every upstream call and retry; "
            "bounds how long a request holds a worker thread"
        ),
    )
    max_bytes: int = Field(
        default=20 * 1024 * 1024, gt=0, description="Largest structure file accepted upstream"
    )
    esmfold_max_length: int = Field(
        default=400, gt=0, description="Longest sequence sent to ESMFold"
    )
    cache_prefix: str = Field(
        default="structures/resolved", description="Bucket prefix of resolved structures"
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_STRUCTURE_RESOLVER_")

    @property
    def allowed_hosts(self) -> frozenset[str]:
        """Hosts the resolver may talk to, redirects included: the three upstreams."""
        urls = (self.afdb_base_url, self.uniprot_base_url, self.esmfold_url)
        return frozenset(h for h in (urlsplit(u).hostname for u in urls) if h)


class BackupConfig(BaseSettings):
    """Backup and restore configuration settings."""

    base_dir: Path = Field(default_factory=lambda: Path(__file__).parent.parent.parent.parent)
    backup_dir: str = Field(default="backups")
    s3_backup_strategy: str = Field(
        default="s3_to_s3",
        description="Strategy for S3 data backup: 's3_to_s3', 'local', or 'both'",
    )
    s3_local_backup_dir: str = Field(default="backups/s3_data_backups")
    backup_s3_enabled: bool = Field(default=False, description="Enable separate backup S3 bucket")
    backup_s3_bucket: str = Field(default="depictio-backups", description="Backup S3 bucket name")
    backup_s3_endpoint_url: Optional[str] = Field(
        default=None, description="Backup S3 endpoint URL"
    )
    backup_s3_access_key: Optional[str] = Field(default=None, description="Backup S3 access key")
    backup_s3_secret_key: Optional[str] = Field(default=None, description="Backup S3 secret key")
    backup_s3_region: str = Field(default="us-east-1", description="Backup S3 region")
    compress_local_backups: bool = Field(default=True, description="Compress local S3 data backups")
    backup_file_retention_days: int = Field(
        default=30,
        description=(
            "Days to keep every backup file. First tier of the retention policy, applied "
            "to the MongoDB backup directory after every backup (scheduled or manual). "
            "Set to 0 to keep backups forever."
        ),
    )
    backup_retention_weekly_weeks: int = Field(
        default=0,
        ge=0,
        description=(
            "Second retention tier: after backup_file_retention_days, keep one backup per "
            "ISO week for this many weeks. 0 disables the tier, which makes retention a "
            "plain age cutoff."
        ),
    )
    backup_retention_monthly_months: int = Field(
        default=0,
        ge=0,
        description=(
            "Third retention tier: after the weekly tier, keep one backup per calendar "
            "month for this many months. 0 disables the tier."
        ),
    )
    auto_backup_enabled: bool = Field(
        default=False,
        description=(
            "Run scheduled MongoDB backups in the background. Opt-in: a deployment that "
            "has not sized its backup volume should not start filling it on upgrade."
        ),
    )
    auto_backup_interval_hours: int = Field(
        default=24,
        ge=1,
        description="Hours between scheduled backups when auto_backup_enabled is true.",
    )
    auto_backup_time_of_day: Optional[str] = Field(
        default=None,
        description=(
            "Time of day to anchor scheduled backups to, as 'HH:MM' on a 24-hour clock "
            "in UTC (e.g. '03:00'). Slots then sit on a fixed grid from that time, so a "
            "daily backup lands at it every day. Unset leaves the schedule rolling: due "
            "whenever an interval has passed since the last run."
        ),
    )
    migration_allowed_s3_endpoints: list[str] | str = Field(
        default_factory=list,
        description=(
            "Opt-in allowlist of external S3 endpoint URLs that project migration "
            "(/export-project) is permitted to push data to. Set via "
            "DEPICTIO_BACKUP_MIGRATION_ALLOWED_S3_ENDPOINTS as a comma-separated list "
            "(e.g. 'https://s3.partner.example.com,https://minio.other.example.com:9000'). "
            "Empty by default — when empty, ALL caller-supplied external endpoints are "
            "rejected and only the deployment's own configured S3 endpoint is allowed "
            "(self-migration). Each entry is matched exactly on normalized scheme+host+port. "
            "This is a server-side SSRF / data-exfiltration guard: only add operator-vetted "
            "endpoints you trust the server to connect to."
        ),
    )

    @model_validator(mode="after")
    def _normalise_migration_endpoints(self) -> "BackupConfig":
        # Accept the friendlier comma-separated form for the env var in addition to
        # pydantic-settings' default JSON list parsing, mirroring cors_allowed_origins.
        if isinstance(self.migration_allowed_s3_endpoints, str):
            object.__setattr__(
                self,
                "migration_allowed_s3_endpoints",
                [e.strip() for e in self.migration_allowed_s3_endpoints.split(",") if e.strip()],
            )
        return self

    @computed_field
    @property
    def backup_path(self) -> str:
        """Get absolute backup directory path for MongoDB backups."""
        return str(self.base_dir / self.backup_dir)

    @computed_field
    @property
    def s3_local_backup_path(self) -> str:
        """Get absolute local backup directory path for S3 data."""
        return str(self.base_dir / self.s3_local_backup_dir)

    @computed_field
    @property
    def backup_s3_config(self) -> Optional[dict]:
        """Get backup S3 configuration if enabled."""
        if not self.backup_s3_enabled:
            return None

        config = {
            "region_name": self.backup_s3_region,
            "verify": False,  # Disable SSL verification for play.minio.io
        }

        if self.backup_s3_endpoint_url:
            config["endpoint_url"] = self.backup_s3_endpoint_url
        if self.backup_s3_access_key:
            config["aws_access_key_id"] = self.backup_s3_access_key
        if self.backup_s3_secret_key:
            config["aws_secret_access_key"] = self.backup_s3_secret_key

        return config

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_BACKUP_")


class EventsConfig(BaseSettings):
    """Configuration for real-time event system (WebSocket notifications).

    Enables automatic dashboard updates when backend data changes.
    Supports MongoDB change streams for data_collection updates.
    """

    enabled: bool = Field(default=False, description="Enable real-time event system")
    redis_host: str = Field(default="redis", description="Redis server hostname for pub/sub")
    redis_port: int = Field(default=6379, description="Redis server port")
    redis_password: Optional[str] = Field(default=None, description="Redis password")
    redis_db: int = Field(
        default=3, description="Redis database number (separate from cache=0, celery=1,2)"
    )
    mongodb_change_streams_enabled: bool = Field(
        default=True, description="Enable MongoDB change streams for data_collections"
    )
    ws_heartbeat_interval: int = Field(
        default=30, description="WebSocket heartbeat/ping interval in seconds"
    )
    ws_connection_timeout: int = Field(
        default=60, description="WebSocket connection timeout in seconds"
    )
    debounce_ms: int = Field(
        default=1000, description="Debounce interval in milliseconds for rapid updates"
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_EVENTS_")

    @computed_field
    @property
    def redis_url(self) -> str:
        """Construct Redis URL for pub/sub."""
        if self.redis_password:
            return f"redis://:{self.redis_password}@{self.redis_host}:{self.redis_port}/{self.redis_db}"
        return f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"


class MonitoringConfig(BaseSettings):
    """Configuration for the admin "Log & Task" monitoring feature.

    Backs the admin-only monitoring tab that surfaces Celery task history, CLI
    ingestion runs, and recent application logs. Persistence is a durable
    MongoDB ledger; live updates ride the real-time events WebSocket when
    ``settings.events.enabled`` is also true.
    """

    enabled: bool = Field(default=True, description="Enable the admin monitoring feature")
    retention_days: int = Field(
        default=14, description="TTL (days) for task_events records before automatic expiry"
    )
    app_log_min_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="WARNING", description="Minimum level captured into the app_logs collection"
    )
    app_log_capped_mb: int = Field(
        default=64, description="Size cap (MB) of the capped app_logs collection"
    )
    agent_ttl_seconds: int = Field(
        default=300,
        description="How long a CLI agent's heartbeat stays valid. Several beats "
        "long, so one missed heartbeat does not evict a healthy watcher.",
    )
    live_updates: bool = Field(
        default=True,
        description="Push live task/ingestion status changes over the events WebSocket "
        "(only active when events.enabled is also true)",
    )
    ingestion_stale_after_hours: int = Field(
        default=24,
        description="Mark a 'running' ingestion run as 'abandoned' once its record has seen no "
        "write for this many hours (the CLI was killed or lost its connection). Every live "
        "step update counts as a write, so a run that is still reporting progress is never "
        "swept; keep this above the longest silent stretch of one step (a single large "
        "Delta write, for instance). 0 disables the sweep.",
    )
    ingestion_step_stale_after_minutes: int = Field(
        default=240,
        description="Mark a browser-triggered ingestion step still 'running' as 'failed' once "
        "its run has seen no write for this many minutes (the worker was lost, e.g. the local "
        "stack was restarted), so the UI stops showing it as running. The task's watchdog "
        "heartbeats while it waits on a step (threads pool), and the effective value is never below "
        "`DEPICTIO_INGESTION_STEP_DEADLINE_SECONDS` + 30 min, so a slow step is the task's "
        "to fail, not the sweep's. CLI-driven runs are not covered (see "
        "`ingestion_stale_after_hours`). 0 disables it.",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_MONITORING_")


class DashboardVersionsConfig(BaseSettings):
    """Version history for dashboards — the timeline, pins, and restore.

    Retention is a prune function rather than a Mongo TTL index, for two
    reasons: a TTL index cannot exempt pinned versions, and the thinning
    policy below (keep one per day past a threshold) is application logic no
    index can express. The prune runs opportunistically after a capture,
    because this deployment has no Celery beat schedule — anything scheduled
    would simply never fire.
    """

    enabled: bool = Field(default=True, description="Capture a version on each dashboard save")
    coalesce_window_seconds: int = Field(
        default=300,
        description="How long consecutive autosaves by the same author fold into one "
        "version. Anchored at the version's creation, not sliding, so a long "
        "editing session yields a reviewable series rather than one entry.",
    )
    max_versions_per_family: int = Field(
        default=100, description="Cap on retained unpinned autosave versions per dashboard family"
    )
    retention_days: int = Field(
        default=90, description="Age cap for unpinned versions. Pinned versions never expire."
    )
    keep_daily_for_days: int = Field(
        default=30,
        description="Past this age, thin unpinned versions to the last one of each day",
    )
    max_snapshot_bytes: int = Field(
        default=8 * 1024 * 1024,
        description="Skip (and log) a capture larger than this rather than risk the "
        "16 MB BSON document limit. A version must never break a save.",
    )
    changes_since_enabled: bool = Field(
        default=False,
        description="Show readers what changed since their last visit: the viewer pill "
        "and panel, the marks on changed components, the figure before/after, the "
        "project's new runs and timeline, and the notifications bell. Off by default.",
    )
    changes_since_mark_mode: Literal["sticky", "previous_visit"] = Field(
        default="sticky",
        description="Default for readers who have not chosen: 'sticky' keeps the marks "
        "until the reader marks them as seen, 'previous_visit' shows what changed "
        "since the visit before this one.",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_DASHBOARD_VERSIONS_")


class CommentsConfig(BaseSettings):
    """Who may use the comment threads of a dashboard.

    Threads are internal to a project's editors and owners by default: the
    discussion can name people and unreleased results. A showcase instance
    wants the opposite: reviewers who can open a dashboard should be able to
    comment on it without being able to edit it.
    """

    viewers_can_comment: bool = Field(
        default=False,
        description="Let anyone with viewer access to a project read and write its comment "
        "threads. They still cannot resolve or reopen a thread, edit or publish an "
        "annotation, or see an agent's proposals; those stay with editors and owners. "
        "Anonymous visitors never comment (outside single-user mode).",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_COMMENTS_")


class IngestionConfig(BaseSettings):
    """Server-side limits and opt-ins for the data-ingestion path.

    Everything that changes *behaviour* defaults to off, so an existing
    deployment upgrades without any change in what it does. Only the step
    throttle, which merely makes an implicit ceiling explicit, is active by
    default.
    """

    step_updates_per_minute: int = Field(
        default=60,
        description="Non-terminal ingestion-step updates accepted per run per minute. "
        "Terminal steps always pass, so a run's final tally is never throttled away.",
    )
    async_deltatable_upsert: bool = Field(
        default=False,
        description=(
            "Offload the expensive half of /deltatables/upsert (column specs, row "
            "hash, Delta history read) to a Celery task and return a job_id. "
            "Requires DEPICTIO_JOBS_ENABLED=true — without it the API has nowhere "
            "to record the job and stays on the synchronous path."
        ),
    )
    browser_trigger: bool = Field(
        default=False,
        description=(
            "Allow project owners and editors to start an ingestion from the "
            "project page. Only meaningful where the API can read the same "
            "filesystem the data sits on (a shared PVC, a mounted export) — on a "
            "deployment whose data lives on an HPC node the API cannot see, the "
            "endpoint rejects the request. Requires DEPICTIO_JOBS_ENABLED=true and "
            "DEPICTIO_INGESTION_ALLOWED_DATA_ROOTS."
        ),
    )
    allowed_data_roots: list[str] | str = Field(
        default_factory=list,
        description=(
            "Server directories a browser-triggered ingestion may read. Set via "
            "DEPICTIO_INGESTION_ALLOWED_DATA_ROOTS as a comma-separated list or a JSON "
            "list (e.g. '/data/runs,/mnt/shared'). Any authenticated user can create a "
            "project and name any path as its data location, so this is what stops a "
            "trigger from reading another group's runs or the server's own files. Every "
            "data location, single-file scan path and image directory of the project must "
            "resolve (symlinks followed) inside one of these roots, and so must every file "
            "the scan registers. Empty by default, which refuses every trigger."
        ),
    )

    step_deadline_seconds: int = Field(
        default=7200,
        description="Longest a browser-triggered ingestion waits for one step (a workflow scan, "
        "one data collection, the joins). Past it the step is marked failed and the task "
        "returns, so a hung step (a stuck MultiQC parse, a stalled S3 read) does not hold its "
        "worker thread: the threads pool of `depictio local up` has no Celery time limit. "
        "The stuck thread cannot be killed: it is told to stop and writes nothing more (it "
        "stops at its next Delta commit or API write). Only used where Celery cannot "
        "interrupt the task (the threads pool); a prefork worker keeps the task's soft time "
        "limit instead. 0 disables it.",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_INGESTION_")

    @model_validator(mode="after")
    def _normalise_allowed_data_roots(self) -> "IngestionConfig":
        # Accept the comma-separated form as well as pydantic-settings' JSON list,
        # mirroring cors_allowed_origins.
        if isinstance(self.allowed_data_roots, str):
            object.__setattr__(
                self,
                "allowed_data_roots",
                [r.strip() for r in self.allowed_data_roots.split(",") if r.strip()],
            )
        return self


class MigrationTargetConfig(BaseModel):
    """An instance this one may push projects to (source side, #1303).

    Targets declared in ``DEPICTIO_MIGRATION_TARGETS`` are trusted by the
    operator: ``http://`` and private addresses are allowed. Targets added in
    the admin UI (``allow_ui_targets``) go through the SSRF guard instead.
    """

    name: str = Field(min_length=1, max_length=100)
    url: str = Field(description="Base URL of the target's API, e.g. https://depictio.example.org")
    pairing_key: SecretStr
    #: Only ``pairing_key`` exists today. Kept so a personal token can be added
    #: later without changing the registry's shape.
    credential_type: Literal["pairing_key"] = "pairing_key"

    @field_validator("pairing_key")
    @classmethod
    def _long_enough(cls, v: SecretStr) -> SecretStr:
        if len(v.get_secret_value()) < 32:
            raise ValueError("pairing_key must be at least 32 characters")
        return v


class MigrationInboundSource(BaseModel):
    """An instance allowed to push projects here (target side, #1303).

    The source is identified by its key alone: ``name`` comes from this entry,
    never from what the source sends.
    """

    name: str = Field(min_length=1, max_length=100)
    pairing_key: SecretStr
    #: Buckets on this instance's S3 endpoint the source's data may be copied
    #: from (``server_side_copy``). Empty: data must travel inline.
    allowed_source_buckets: list[str] = Field(default_factory=list)
    max_pending: int = Field(default=5, ge=1)
    max_per_day: int = Field(default=20, ge=1)
    #: Overrides ``MigrationConfig.max_bundle_bytes`` for this source.
    max_bundle_bytes: Optional[int] = Field(default=None, ge=1)

    @field_validator("pairing_key")
    @classmethod
    def _long_enough(cls, v: SecretStr) -> SecretStr:
        if len(v.get_secret_value()) < 32:
            raise ValueError("pairing_key must be at least 32 characters")
        return v


class MigrationConfig(BaseSettings):
    """Server-to-server project push with admin approval (#1303).

    Lists are JSON in the environment, e.g.
    ``DEPICTIO_MIGRATION_TARGETS='[{"name": "public", "url": "https://...", "pairing_key": "..."}]'``.
    Both directions are off until configured: no target, no push; inbound
    routes answer 404 unless ``inbound_enabled``.
    """

    ui_enabled: bool = Field(
        default=False,
        description=(
            "Show the migration controls in the UI (Migrate, Admin > Migrations, push"
            " targets, the editing lock switch). Off hides them only: the API routes"
            " keep following the settings below"
        ),
    )
    instance_label: Optional[str] = Field(
        default=None, description="How this instance names itself in bundles and import hops"
    )
    targets: list[MigrationTargetConfig] = Field(default_factory=list)
    allow_ui_targets: bool = Field(
        default=False, description="Let admins add push targets in the UI"
    )
    ui_target_host_allowlist: list[str] = Field(
        default_factory=list,
        description="Hosts a UI-added target may use over http or on a private address (LAN)",
    )
    inbound_enabled: bool = Field(
        default=False,
        description=(
            "Accept pushes from inbound_sources and from holders of a valid invite code."
            " On with no source and no invite accepts nothing"
        ),
    )
    inbound_sources: list[MigrationInboundSource] = Field(default_factory=list)
    lock_imported_default: bool = Field(
        default=True, description="Approval publishes the project read-only unless unticked"
    )
    destination_domains: list[str] = Field(
        default_factory=list,
        description=(
            "Source side: domain suffixes a project owner may publish to with a URL and an"
            ' invite code (e.g. ["serve.scilifelab.se"]); "*" allows any public https host.'
            " Empty: no ad-hoc destination"
        ),
    )
    invite_ttl_days: int = Field(
        default=30,
        ge=1,
        description=(
            "Default lifetime of an invite code: it brings one project, then that"
            " project's updates, until it expires"
        ),
    )
    invite_max_ttl_days: int = Field(
        default=365, ge=1, description="Longest lifetime an admin may give an invite code"
    )
    interrupted_after_minutes: int = Field(
        default=60,
        ge=1,
        description=(
            "On startup, a push still building/uploading or a request still importing whose"
            " last update is older than this is marked failed (interrupted by a restart)"
        ),
    )
    max_bundle_bytes: int = Field(default=10 * 1024**3, ge=1)
    max_import_body_bytes: int = Field(
        default=50 * 1024**2,
        ge=1,
        description=(
            "Cap on the JSON body POST /migrate/import-project accepts; larger"
            " bodies answer 413 before they are parsed"
        ),
    )
    staging_prefix: str = Field(default="_migration_staging")
    pending_ttl_days: int = Field(default=14, ge=1)
    spool_dir: Optional[str] = Field(default=None)
    http_timeout_s: float = Field(default=60.0, gt=0)
    upload_timeout_s: float = Field(
        default=1800.0,
        gt=0,
        description=(
            "How long the source waits for the target's answer after sending a bundle."
            " The target stages the whole bundle on S3 before it answers, so a multi-GB"
            " push needs far more than http_timeout_s"
        ),
    )

    @field_validator("staging_prefix")
    @classmethod
    def _not_an_object_id(cls, v: str) -> str:
        v = v.strip().strip("/")
        if not v or re.fullmatch(r"[0-9a-fA-F]{24}", v):
            # The orphan sweep deletes every top-level prefix that looks like a
            # data collection id and is unknown to Mongo.
            raise ValueError("staging_prefix must be non-empty and must not look like an ObjectId")
        if "/" in v:
            raise ValueError("staging_prefix must be a single path segment")
        return v

    @field_validator("destination_domains")
    @classmethod
    def _clean_domains(cls, v: list[str]) -> list[str]:
        # "serve.scilifelab.se" and ".serve.scilifelab.se" mean the same suffix.
        return [d.strip().lower().strip(".") for d in v if d.strip().strip(".")]

    @model_validator(mode="after")
    def _unique_names(self) -> "MigrationConfig":
        for label, items in (("targets", self.targets), ("inbound_sources", self.inbound_sources)):
            names = [i.name for i in items]
            if len(names) != len(set(names)):
                raise ValueError(f"{label} names must be unique")
        keys = [s.pairing_key.get_secret_value() for s in self.inbound_sources]
        if len(keys) != len(set(keys)):
            raise ValueError("inbound_sources pairing keys must be unique")
        return self

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_MIGRATION_")


class JobsConfig(BaseSettings):
    """User-facing job records for offloaded work (``jobs`` collection).

    Off by default: enabling it creates a collection and its indexes, and
    changes what ``/deltatables/upsert`` may return. Nothing consults a job
    unless a client asked for one.
    """

    enabled: bool = Field(default=False, description="Expose the /jobs endpoints")
    retention_hours: int = Field(
        default=24, description="How long a successful job document is kept"
    )
    failed_retention_hours: int = Field(
        default=168,
        description="How long a failed or cancelled job is kept — longer than a "
        "success, because a failure is what someone comes back to read.",
    )
    max_result_bytes: int = Field(
        default=262144,
        description="Results larger than this are dropped and flagged truncated "
        "rather than risking the 16 MB BSON document ceiling.",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_JOBS_")


class DashboardYAMLConfig(BaseSettings):
    """Configuration for YAML-based dashboard management.

    Enables file-based dashboard editing where users can read/write YAML files
    directly from a designated directory for version control and IaC workflows.
    """

    # DEPRECATED: YAML system is being phased out in favor of JSON-based API (see YAML_MONGODB_ANALYSIS.md)
    enabled: bool = Field(
        default=False, description="Enable YAML-based dashboard management (DEPRECATED)"
    )
    local_dir: Path = Field(
        default_factory=lambda: (
            Path(__file__).parent.parent.parent.parent.parent / "dashboards" / "local"
        ),
        description="Directory for instance-specific dashboard YAML files (auto-synced)",
    )
    templates_dir: Path = Field(
        default_factory=lambda: (
            Path(__file__).parent.parent.parent.parent.parent / "dashboards" / "templates"
        ),
        description="Directory for template dashboard YAML files (version control)",
    )
    base_dir: Path | None = Field(
        default=None,
        description="DEPRECATED: Use local_dir instead. Base directory for dashboard YAML files",
    )
    organize_by_project: bool = Field(
        default=True,
        description="Organize YAML files in subdirectories by project name",
    )
    use_dashboard_title: bool = Field(
        default=True,
        description="Use dashboard title in filename (vs just ID)",
    )
    include_export_metadata: bool = Field(
        default=True,
        description="Include export timestamp and version in YAML files",
    )
    compact_mode: bool = Field(
        default=True,
        description="Use compact YAML format with references (75-80% smaller files)",
    )
    mvp_mode: bool = Field(
        default=True,
        description="Use MVP minimal YAML format (60-80 lines, human-readable IDs, no layout)",
    )
    regenerate_stats: bool = Field(
        default=True,
        description="Regenerate column statistics on import instead of storing in YAML",
    )
    auto_layout: bool = Field(
        default=False,
        description="Auto-generate component layout on import if missing",
    )
    auto_export_on_save: bool = Field(
        default=False,
        description="Automatically export to YAML when dashboard is saved (DEPRECATED)",
    )
    auto_import_on_change: bool = Field(
        default=False,
        description="Automatically import from YAML when files change (requires watcher) (DEPRECATED)",
    )
    watcher_debounce_seconds: float = Field(
        default=2.0,
        description="Seconds to wait after file change before syncing",
    )
    watch_local_dir: bool = Field(
        default=False,
        description="Watch and auto-sync local dashboards directory (DEPRECATED)",
    )
    watch_templates_dir: bool = Field(
        default=False,
        description="Watch and auto-sync templates directory (useful for template development)",
    )
    enable_validation: bool = Field(
        default=True,
        description="Enable validation gate before syncing YAML to MongoDB",
    )
    block_on_validation_errors: bool = Field(
        default=True,
        description="Block sync if validation fails (set False to only warn)",
    )
    validate_column_names: bool = Field(
        default=True,
        description="Validate that column names exist in data collection schema",
    )
    validate_component_types: bool = Field(
        default=True,
        description="Validate chart types, aggregation functions, and filter types",
    )

    model_config = SettingsConfigDict(
        env_prefix="DEPICTIO_DASHBOARD_YAML_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @computed_field
    @property
    def yaml_dir_path(self) -> str:
        """Get absolute YAML directory path (defaults to local_dir)."""
        if self.base_dir is not None:
            return str(self.base_dir.resolve())
        return str(self.local_dir.resolve())

    @computed_field
    @property
    def templates_path(self) -> str:
        """Get absolute templates directory path."""
        return str(self.templates_dir.resolve())


# ── Observability & Development ───────────────────────────────────────────────


class PerformanceConfig(BaseSettings):
    """Performance and timeout settings that can be tuned per environment."""

    # HTTP client timeouts (in seconds)
    http_client_timeout: int = Field(default=30)
    api_request_timeout: int = Field(default=60)

    # Component render caps — bound how many rows a single figure/table render
    # materialises so large Delta tables stay responsive (and don't OOM).
    figure_max_points: int = Field(
        default=10_000,
        description=(
            "Target marker count for per-row point plots (scatter family). Above "
            "this the figure is downsampled before serialising to Plotly — the "
            "dominant cost is the serialised trace size + browser WebGL draw, so "
            "this is kept modest for snappy interaction. Per-component "
            "`max_points` overrides this."
        ),
    )
    advanced_viz_no_sample_max_rows: int = Field(
        default=2_000_000,
        description=(
            "Row ceiling for the advanced-viz kinds that must not be sampled. "
            "Their renderers aggregate client-side (per-sample sums, top-N "
            "rankings), so a sample changes the values rather than their "
            "resolution — see `models/components/advanced_viz/sampling.py`. "
            "Those kinds are served whole, but a data collection large enough "
            "to exhaust the API process has to be reduced somehow: past this "
            "count the request falls back to a uniform sample and the response "
            "reports `sampling.exact = false` so the renderer can mark the "
            "figure approximate instead of presenting an estimate as a total. "
            "0 disables the ceiling (unbounded loads)."
        ),
    )
    advanced_viz_tail_p_threshold: float = Field(
        default=0.05,
        description=(
            "Significance cutoff below which a volcano/manhattan row is kept "
            "whole rather than sampled. A uniform sample of a 17M-row DE table "
            "keeps ~0.06% of the hits, i.e. none — the plot becomes a cloud "
            "with nothing to label. Only a fallback: renderers send the "
            "threshold their own plot draws its line at, and that wins."
        ),
    )
    advanced_viz_tail_effect_threshold: float = Field(
        default=1.0,
        description=(
            "Same, for the kinds whose tail is a signed effect size (MA's log2 "
            "fold change): rows with |effect| at or above this are kept whole. "
            "1.0 is a two-fold change, the conventional default line."
        ),
    )
    box_sample_rows_per_group: int = Field(
        default=0,
        description=(
            "Rows sampled per box-plot group before computing the quartiles; 0 "
            "(the default) computes them exactly. A box plot's quartiles are "
            "order statistics, so unlike the other aggregate figures they cannot "
            "be answered by a pushdown — the scan has to be sorted. Sampling per "
            "group (rather than globally) keeps small groups intact while "
            "bounding the sort on the large ones, and min/max/count stay exact "
            "either way, so the whiskers do not move. "
            "Off by default because it trades a sort for an *extra scan*: the "
            "exact extremes must be read before the per-group strides are known. "
            "On warm local parquet that was a 3.7x win at 17M rows, but on a "
            "cold S3-backed Delta table the read dominates and the second pass "
            "can cost more than the sort it removes. Enable it only where the "
            "sort has been measured to be the bottleneck."
        ),
    )
    box_sample_max_groups: int = Field(
        default=64,
        description=(
            "Group-count ceiling above which box quartiles are computed exactly "
            "rather than sampled. Grouped quantiles get *cheaper* as cardinality "
            "rises (each group's sort is smaller), so past this point sampling "
            "costs more than it saves — measured at ~64 groups on a 14M-row frame."
        ),
    )
    figure_max_load_rows: int = Field(
        default=500_000,
        description=(
            "Row ceiling loaded from Delta for a point-plot / code-mode figure "
            "(memory bound). Beyond it the figure samples the first N rows loaded "
            "rather than the whole table. Bypassed when the client requests a full "
            "load."
        ),
    )
    table_sort_max_rows: int = Field(
        default=1_000_000,
        description=(
            "Post-filter row count above which a table is served in natural "
            "(scan) order instead of being sorted. A sort must see every row, so "
            "it scales with the table while an unsorted page does not — measured "
            "on one 100-row page: 87 ms sorted at 1M rows, 957 ms at 5M, 6254 ms "
            "at 20M, against a flat ~6 ms unsorted. The response reports "
            "`sort_disabled` so the grid can drop the sort affordance rather "
            "than show unsorted rows under a sorted header. 0 disables the gate."
        ),
    )
    # Table rows-per-page has no server-side default here: the component model
    # (TableLiteComponent.page_size) already defaults to 100, and the React grid
    # reads that value directly — a settings knob would be dead config.

    # Serverless static-bundle ceilings — a `single-file` bundle is one HTML
    # document with every data collection base64'd inside it, so its size is a
    # producer-side cap like the render caps above (RFC §8.1).
    static_bundle_warn_mb: int = Field(
        default=25,
        description=(
            "Static-bundle size (MB) above which the export is reported as "
            "oversized but still built and delivered. Roughly 300k rows × 20 "
            "columns of bundled data on top of the ~7.7 MB static runtime every "
            "bundle carries. It marks where the file stops travelling well "
            "rather than where it stops working: a mail attachment caps near "
            "25 MB, and load time is already noticeable because nothing renders "
            "until the whole document is parsed. Reported by the export and, as "
            "an estimate, by its preflight — so the size is knowable before the "
            "build is paid for. 0 disables the report."
        ),
    )
    static_bundle_max_mb: int = Field(
        default=100,
        description=(
            "Static-bundle size (MB) above which the export is refused instead "
            "of built. The browser holds the payload three to four times over "
            "while loading it (document text, base64 string, ArrayBuffer, "
            "materialised columns), so the practical wall arrives well before "
            "V8's ~512M-character string limit; 100 MB is where distribution "
            "fails outright, GitHub rejecting a file that size. Enforced against "
            "a running base64 total while the data collections are serialised, "
            "so an oversized bundle is refused mid-encode rather than after it "
            "has been materialised in memory. Must be ≥ "
            "`static_bundle_warn_mb` to be meaningful. 0 disables the check."
        ),
    )

    static_export_retention_days: int = Field(
        default=7,
        ge=0,
        description=(
            "Days a static-bundle export is kept. The bundle under "
            "`serverless-exports/` in S3 is pruned by the next export after it "
            "turns this old, and its `static_exports` job document expires through "
            "a TTL index on `created_at`. A bundle is bulk data, so it should not "
            "outlive the download it was built for. 0 keeps both forever."
        ),
    )

    # Playwright/browser timeouts (in milliseconds)
    browser_navigation_timeout: int = Field(default=60000)  # 60s default
    browser_page_load_timeout: int = Field(default=90000)  # 90s default
    browser_element_timeout: int = Field(default=30000)  # 30s default

    screenshots_enabled: bool = Field(
        default=True,
        description="Generate dashboard thumbnails with Playwright. Off when no Chromium is "
        "available, e.g. `depictio local up` without --screenshots.",
    )
    screenshots_dir: str = Field(
        default="",
        description="Where dashboard thumbnails are written and served from. Empty means "
        "the package's depictio/api/static/screenshots, which ships the reference thumbnails.",
    )

    # Screenshot-specific timeouts (production typically needs longer)
    screenshot_navigation_timeout: int = Field(default=60000)  # 60s for navigation
    screenshot_content_wait: int = Field(default=30000)  # 30s for content
    screenshot_stabilization_wait: int = Field(default=10000)  # 10s for stability
    screenshot_capture_timeout: int = Field(default=120000)  # 120s for actual screenshot capture
    screenshot_api_timeout: int = Field(default=600)  # 10 minutes for complete screenshot API call

    # Screenshot geometry. The viewport is the CSS size the dashboard is laid
    # out at, and the scale is the pixel density it is rendered with, so the
    # stored PNG is viewport x scale pixels. 16:10 matches the listing card's
    # `AspectRatio ratio={16 / 10}`; changing the ratio crops the thumbnail.
    # Scale 2 is what makes the shot readable once the card shrinks it: at
    # scale 1 the fine text in a 1440px-wide dashboard turns to mush in a
    # 350px card. Raising either costs capture time and PNG bytes on every
    # listing load.
    screenshot_viewport_width: int = Field(default=1440)
    screenshot_viewport_height: int = Field(default=900)
    screenshot_scale: float = Field(default=2.0, ge=1.0, le=3.0)

    # Service readiness check settings
    service_readiness_retries: int = Field(default=5)
    service_readiness_delay: int = Field(default=3)
    service_readiness_timeout: int = Field(default=10)

    # DNS and network performance settings
    dns_cache_ttl: int = Field(default=300)  # 5 minutes
    connection_pool_size: int = Field(
        default=25, description="HTTP connection pool size for multi-worker environments"
    )
    max_keepalive_connections: int = Field(
        default=20, description="Max persistent HTTP connections (increased for 4 workers)"
    )

    # Loading spinner optimization settings
    disable_loading_spinners: bool = Field(
        default=True, description="Disable all loading spinners for maximum performance"
    )

    # Animation optimization settings
    disable_animations: bool = Field(
        default=True, description="Disable SVG and CSS animations for maximum performance"
    )
    disable_theme_animations: bool = Field(
        default=True, description="Disable theme CSS injection and complex theme operations"
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_PERFORMANCE_")

    @property
    def screenshots_path(self) -> Path:
        if self.screenshots_dir:
            return Path(self.screenshots_dir).expanduser()
        return Path(__file__).resolve().parents[2] / "static" / "screenshots"

    @model_validator(mode="after")
    def _static_bundle_ceilings_ordered(self) -> "PerformanceConfig":
        """The hard ceiling must not sit below the soft one.

        Inverted, the pair is unusable rather than merely odd: an export past
        the "still builds, just travels badly" line would be refused outright,
        so the warning could never be seen. 0 means "that check is off" for
        either field, which is not an ordering violation.
        """
        if (
            self.static_bundle_max_mb
            and self.static_bundle_warn_mb
            and self.static_bundle_max_mb < self.static_bundle_warn_mb
        ):
            raise ValueError(
                "static_bundle_max_mb "
                f"({self.static_bundle_max_mb} MB) must be >= static_bundle_warn_mb "
                f"({self.static_bundle_warn_mb} MB): the hard ceiling refuses the export, "
                "the soft one only warns about it, so a hard ceiling below the soft one "
                "makes the warning unreachable. Use 0 to disable either check."
            )
        return self


class UsageStatsConfig(BaseSettings):
    """Internal usage statistics (logins, visits, dashboard views).

    Everything stays in this deployment's MongoDB: one upsert per visitor per
    day, IPs only as keyed hashes, no raw user agent. Read by admins in
    Admin > Activity > Usage and by agents via ``GET /analytics/usage``.
    """

    enabled: bool = Field(default=True, description="Record and serve usage statistics")
    retention_days: int = Field(
        default=395,
        ge=30,
        le=760,
        description=(
            "Days the daily, pseudonymous usage rows are kept (TTL index). 395 = 13 months; "
            "capped at 25 months (CNIL audience-measurement rule). Closed months and years "
            "are archived first as anonymous totals, which are kept."
        ),
    )
    max_daily_visitors: int = Field(
        default=50_000,
        ge=100,
        description="New browsers recorded per day, instance-wide (flood guard)",
    )
    geoip_db_path: Optional[str] = Field(
        default=None,
        description=(
            "Path to a City .mmdb file (DB-IP Lite or MaxMind GeoLite2). Country and "
            "city are resolved at reception, then the IP is discarded. Unset = no geo."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_USAGE_STATS_")


class TelemetryConfig(BaseSettings):
    """Configuration for anonymous *outbound* installation telemetry.

    Distinct from :class:`UsageStatsConfig`, which records usage into
    this deployment's own MongoDB and never transmits anything. This one sends
    anonymous, aggregate, bucketed data to the Depictio maintainers so the project
    can tell how many installations exist and which features are used — GHCR
    publishes no pull counts for either the container images or the OCI Helm
    chart, so there is otherwise no signal at all.

    Enabled by default, which is only defensible because opting out is one
    variable, ``DO_NOT_TRACK`` is honoured, the exact payload is documented in
    ``docs/telemetry.md``, and an admin endpoint renders what would be sent.
    Nothing identifying is ever collected; see
    :mod:`depictio.telemetry.schema` for the enforced payload shape.
    """

    enabled: bool = Field(
        default=True,
        description=(
            "Send anonymous installation telemetry. Set false to disable entirely. "
            "Also suppressed by DO_NOT_TRACK, in CI, under pytest, and when "
            "DEPICTIO_MONGODB_WIPE is set."
        ),
    )
    endpoint: str = Field(
        default=DEFAULT_TELEMETRY_ENDPOINT,
        description="Collector ingestion URL (PostHog-compatible capture endpoint).",
    )
    api_key: str = Field(
        default=DEFAULT_TELEMETRY_API_KEY,
        description=(
            "Collector project token. Public write-only key; carries no read access. "
            "Defaults to Depictio's own PostHog project — override only to point at "
            "your own collector. Empty disables sending."
        ),
    )
    interval_hours: int = Field(
        default=24,
        description="Hours between heartbeat attempts. At most one send per UTC day either way.",
        ge=1,
        le=168,
    )
    deployment_kind: str | None = Field(
        default=None,
        description=(
            "Override the detected deployment kind: helm, kubernetes, "
            "docker-compose, docker-compose-dev, docker, devcontainer or local. "
            "Auto-detected when unset."
        ),
    )
    include_usage_metrics: bool = Field(
        default=True,
        description=(
            "Include bucketed deployment-size counts (users, projects, dashboards, …). "
            "Disable to send only the install identity and version."
        ),
    )
    replicas: int | None = Field(
        default=None,
        description=(
            "Configured backend replica count, stated by the Helm chart from its own "
            "values.yaml. Unset outside Helm."
        ),
    )
    cpu_request: str | None = Field(
        default=None,
        description=(
            "Configured backend CPU request as a raw Kubernetes quantity (e.g. '0.5', "
            "'500m'), stated by the Helm chart. Parsed to millicores before it can "
            "reach the telemetry payload; never sent as-is."
        ),
    )
    cpu_limit: str | None = Field(
        default=None,
        description="Configured backend CPU limit, same format and handling as cpu_request.",
    )
    memory_request: str | None = Field(
        default=None,
        description=(
            "Configured backend memory request as a raw Kubernetes quantity (e.g. "
            "'1Gi'), stated by the Helm chart. Parsed to MiB before it can reach the "
            "telemetry payload; never sent as-is."
        ),
    )
    memory_limit: str | None = Field(
        default=None,
        description="Configured backend memory limit, same format and handling as memory_request.",
    )
    debug: bool = Field(
        default=False,
        description=(
            "Log the payload that would be sent instead of sending it. Lets an "
            "operator audit telemetry on their own deployment before deciding."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_TELEMETRY_")


class VersionCheckConfig(BaseSettings):
    """Configuration for the "is a newer Depictio release out?" check.

    The API asks the GitHub Releases API of ``repository`` every
    ``interval_hours`` and tells *admins* (never other users) when a newer
    version exists. Nothing about the installation is sent: it is a plain
    unauthenticated GET, outbound only.

    ``enabled`` is deliberately tri-state. ``None`` means the operator did not
    say, so the check is ON and an admin may switch it off from /admin (the
    choice lives in MongoDB). An explicit ``true``/``false`` in the environment
    wins over the admin and locks the toggle: an operator who forbids outbound
    calls (air-gapped, regulated) must not have that undone from a web form.
    A default of ``True`` here would make the two cases indistinguishable.
    """

    enabled: bool | None = Field(
        default=None,
        description=(
            "Force the release check on or off. Unset: on by default and admins "
            "can toggle it at runtime. Set: the environment wins and the admin "
            "toggle is locked."
        ),
    )
    interval_hours: int = Field(
        default=6,
        description="Hours between checks (cluster-wide, not per worker).",
        ge=1,
        le=168,
    )
    repository: str = Field(
        default="depictio/depictio",
        description="GitHub repository (owner/name) whose releases are checked.",
    )
    timeout_seconds: float = Field(
        default=10.0,
        description="HTTP timeout for the GitHub request.",
        gt=0,
    )

    # Compose always passes DEPICTIO_VERSION_CHECK_ENABLED (as "" when the
    # operator set nothing, so the variable survives the env allowlist without
    # inventing a value). An empty string must therefore read as "unset", for
    # every field, not fail bool/int parsing at boot.
    model_config = SettingsConfigDict(
        env_prefix="DEPICTIO_VERSION_CHECK_",
        env_ignore_empty=True,
    )


class GoogleAnalyticsConfig(BaseSettings):
    """Configuration for Google Analytics tracking."""

    enabled: bool = Field(default=False, description="Enable Google Analytics tracking")
    tracking_id: Optional[str] = Field(
        default=None,
        description="Google Analytics tracking ID (GA4 measurement ID)",
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_GOOGLE_ANALYTICS_")

    @property
    def is_configured(self) -> bool:
        """Check if Google Analytics is properly configured."""
        return self.enabled and self.tracking_id is not None


class FeedbackConfig(BaseSettings):
    """An opt-in "give feedback" link in the dashboard header.

    A deployment that is showing dashboards to an audience it wants to hear
    from — a pipeline template shared with its maintainers, a facility instance
    shared with its users — needs the ask to sit where the reader is looking.
    A message sent separately arrives without context: "the plot is wrong" with
    no way to tell which dashboard, which tab, or which version it was.

    url is a template. {project}, {dashboard}, {tab} and
    {url} are substituted client-side and URL-encoded, so a GitHub
    discussion or issue link can arrive pre-filled with what the reader was
    looking at::

        DEPICTIO_FEEDBACK_ENABLED=true
        DEPICTIO_FEEDBACK_URL='https://github.com/org/repo/discussions/new?category=feedback&title=[{project}]&body={url}'

    Off by default: a deployment that has nowhere to send feedback must not
    grow a button that goes nowhere.
    """

    enabled: bool = Field(default=False, description="Show the feedback link in dashboard headers")
    url: Optional[str] = Field(
        default=None,
        description=(
            "URL template opened by the link. {dashboard}, {dashboard_id}, {tab} and {url} "
            "are substituted and URL-encoded."
        ),
    )
    label: str = Field(default="Feedback", description="Text on the link")

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_FEEDBACK_")

    @property
    def is_configured(self) -> bool:
        """Enabled *and* pointed somewhere. Either half alone renders nothing."""
        return self.enabled and bool(self.url)


class BrandingConfig(BaseSettings):
    """Instance-level branding, the deployment-defaults layer (issue #397).

    Lets a deployment (e.g. a core facility, or an EMBL TREC instance) replace
    the depictio logo, name the instance, and re-skin the UI and its
    server-rendered Plotly figures. Everything here is a *default*: the /admin
    Branding panel overrides it per field, and a dashboard can override it
    again. See ``depictio.models.models.branding`` for the shared shape and
    ``depictio.api.v1.services.branding`` for the merge.

    Three ways to set it, most general to most targeted (later wins):

    1. ``DEPICTIO_BRANDING_PRESET=trec`` — a named starting palette.
    2. ``DEPICTIO_BRANDING_THEME='{"surfaces_light": {"nav_bg": "#f4f8f5"}}'`` —
       a JSON ``BrandTheme``, the escape hatch for the nested blocks that have
       no flat env var of their own.
    3. The flat vars below.

    The "Powered by Depictio" attribution follows the logo: it is shown exactly
    when the depictio wordmark is not, i.e. once a layer sets ``logo_mode`` to
    ``custom`` or ``none``. A stock deployment shows the wordmark and no badge.
    """

    preset: Optional[str] = Field(
        default=None,
        description=(
            "Named starting palette applied before every other branding var "
            "(e.g. 'trec', 'embl', 'ocean'). Unknown names are ignored with a warning."
        ),
    )
    theme: Optional[str] = Field(
        default=None,
        description=(
            "JSON-encoded BrandTheme, applied over the preset and under the flat vars. "
            "The only way to set nested blocks (surfaces_light/surfaces_dark) by env."
        ),
    )

    logo_url: Optional[str] = Field(
        default=None,
        description=(
            "URL of the custom logo shown in the sidebar and on the login page "
            "(absolute https:// URL or a path served by this deployment). "
            "Replaces the depictio logo when set."
        ),
    )
    logo_url_dark: Optional[str] = Field(
        default=None,
        description=(
            "Optional dark-mode variant of the custom logo. Falls back to logo_url when unset."
        ),
    )
    app_name: Optional[str] = Field(
        default=None,
        description=(
            "Instance display name, used for the browser tab title and the login-page greeting."
        ),
    )

    primary_color: Optional[str] = Field(
        default=None,
        description=(
            "Primary UI color: a Mantine palette name (e.g. 'teal') or a hex "
            "color (e.g. '#0ca678') the viewer expands into a palette."
        ),
    )
    secondary_color: Optional[str] = Field(
        default=None, description="Secondary brand color, same accepted forms as primary_color."
    )
    tertiary_color: Optional[str] = Field(
        default=None, description="Tertiary / accent brand color, same accepted forms."
    )
    success_color: Optional[str] = Field(default=None, description="Overrides Mantine green.")
    warning_color: Optional[str] = Field(default=None, description="Overrides Mantine yellow.")
    danger_color: Optional[str] = Field(default=None, description="Overrides Mantine red.")

    tint_mode: Optional[str] = Field(
        default=None,
        description=(
            "How far the brand hues reach: 'accent' (primary only, the default) or "
            "'full' (also remaps the secondary/tertiary accent families)."
        ),
    )
    font_family: Optional[str] = Field(default=None, description="CSS font stack for body text.")
    headings_font_family: Optional[str] = Field(
        default=None, description="CSS font stack for headings; falls back to font_family."
    )
    default_radius: Optional[str] = Field(
        default=None, description="Mantine radius token: xs, sm, md, lg or xl."
    )

    colorway: Optional[str] = Field(
        default=None,
        description=(
            "Comma-separated hex colors (e.g. '#1f77b4,#ff7f0e,...') used as "
            "the categorical colorway of server-rendered Plotly figures. Unset means "
            "'derive it from the brand palette'."
        ),
    )
    sequential: Optional[str] = Field(
        default=None,
        description=(
            "Comma-separated hex colors (light to dark) used as the continuous "
            "colorscale of server-rendered figures. Unset means 'derive from primary_color'."
        ),
    )
    plot_template: Optional[str] = Field(
        default=None,
        description=(
            "Plotly template name applied to figures that don't pick one "
            "(e.g. 'seaborn'). Unset means 'follow the UI light/dark theme'."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_BRANDING_")

    @staticmethod
    def _hex_list(raw: Optional[str]) -> Optional[list[str]]:
        """Parse & validate a comma-separated hex list; None when nothing valid remains."""
        if not raw:
            return None
        colors = [
            color.strip()
            for color in raw.split(",")
            if re.fullmatch(r"#[0-9a-fA-F]{6}", color.strip())
        ]
        return colors or None

    @property
    def colorway_list(self) -> Optional[list[str]]:
        """Parsed & validated colorway; None when unset or nothing valid remains."""
        return self._hex_list(self.colorway)

    @property
    def sequential_list(self) -> Optional[list[str]]:
        return self._hex_list(self.sequential)

    def as_brand_theme(self):
        """This deployment's branding as a ``BrandTheme``.

        Preset first, then the JSON blob, then the flat vars, so a targeted
        ``DEPICTIO_BRANDING_PRIMARY_COLOR`` always beats a blob that also
        mentions the primary. Malformed input degrades to "ignore that layer"
        rather than taking the API down at import time.
        """
        # Local import: this module is the earliest import in every context and
        # must stay free of heavier model imports at module scope.
        from depictio.models.models.branding import BrandTheme, merge_brand_themes, preset_theme

        layers: list[Optional[BrandTheme]] = []

        if self.preset:
            base = preset_theme(self.preset)
            if base is None:
                _warn(f"Unknown DEPICTIO_BRANDING_PRESET {self.preset!r}, ignoring.")
            layers.append(base)

        if self.theme:
            try:
                layers.append(BrandTheme.model_validate_json(self.theme))
            except Exception as exc:
                _warn(f"Invalid DEPICTIO_BRANDING_THEME, ignoring: {exc}")

        plots = {
            "template": self.plot_template,
            "colorway": self.colorway_list,
            "sequential": self.sequential_list,
        }
        flat = {
            "app_name": self.app_name,
            "logo_url": self.logo_url,
            "logo_url_dark": self.logo_url_dark,
            "primary": self.primary_color,
            "secondary": self.secondary_color,
            "tertiary": self.tertiary_color,
            "success": self.success_color,
            "warning": self.warning_color,
            "danger": self.danger_color,
            "tint_mode": self.tint_mode,
            "font_family": self.font_family,
            "headings_font_family": self.headings_font_family,
            "default_radius": self.default_radius,
            "plots": {k: v for k, v in plots.items() if v is not None} or None,
        }
        try:
            layers.append(BrandTheme(**{k: v for k, v in flat.items() if v is not None}))
        except Exception as exc:
            _warn(f"Invalid DEPICTIO_BRANDING_* value, ignoring: {exc}")

        return merge_brand_themes(*layers)

    @property
    def is_configured(self) -> bool:
        return not self.as_brand_theme().is_empty


class ProfilingConfig(BaseSettings):
    """Configuration for application profiling."""

    enabled: bool = Field(default=False, description="Enable application profiling")
    profile_dir: str = Field(default="./prof_files", description="Directory to save profile files")
    sort_by: str = Field(default="cumtime,tottime", description="Profile sorting criteria")
    restrictions: int = Field(default=50, description="Number of top functions to show in reports")
    memory_profiling: bool = Field(default=False, description="Enable memory usage profiling")

    # Werkzeug-specific options
    werkzeug_enabled: bool = Field(default=True, description="Enable Werkzeug request profiling")
    werkzeug_stream: bool = Field(default=False, description="Stream profiling output to terminal")
    werkzeug_safe_mode: bool = Field(
        default=True, description="Enable safe mode to prevent profiler conflicts"
    )

    # Callback profiling options
    profile_callbacks: bool = Field(
        default=False, description="Enable automatic callback profiling"
    )
    profile_slow_callbacks_only: bool = Field(
        default=True, description="Only profile callbacks slower than threshold"
    )
    slow_callback_threshold: float = Field(
        default=0.1, description="Threshold in seconds for slow callbacks"
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_PROFILING_")

    @computed_field
    @property
    def sort_criteria(self) -> tuple[str, ...]:
        """Parse sort criteria string into tuple."""
        return tuple(s.strip() for s in self.sort_by.split(","))

    @computed_field
    @property
    def profile_path(self) -> Path:
        """Get resolved profile directory path."""
        return Path(self.profile_dir).resolve()


class LabDataPlatform(BaseModel):
    """A lab data platform files may be imported from, named by the administrator."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    label: str = Field(min_length=1, max_length=60)
    kind: Literal["labid"] = "labid"
    url: str
    #: Other https hosts the platform's signed links may lead to (its S3 endpoint).
    download_hosts: list[str] = Field(default_factory=list)

    @field_validator("url")
    @classmethod
    def _https_root(cls, v: str) -> str:
        parts = urlsplit(v.strip())
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        # The user's token travels on every request.
        if parts.scheme != "https" and not (parts.scheme == "http" and local):
            raise ValueError("url must be https:// (http:// for localhost only)")
        if not parts.hostname or parts.username or parts.query or parts.fragment:
            raise ValueError("url must be the platform's address alone")
        return v.strip().rstrip("/")


class LabDataConfig(BaseSettings):
    """Importing files from a lab data platform (LabID) into a new project.

    ``DEPICTIO_LAB_DATA_PLATFORMS`` is a JSON list, e.g.
    ``'[{"id": "labid", "label": "LabID", "url": "https://labid.example.org"}]'``.
    Users give their own token; it is only stored with ``remember_tokens``.
    """

    enabled: bool = Field(default=False, description="Offer the import, page and API alike")
    platforms: list[LabDataPlatform] = Field(default_factory=list)
    remember_tokens: bool = Field(
        default=False,
        description=(
            "Let users keep their platform token in their profile, encrypted. A LabID token "
            "can also write: turning this off erases the kept ones at the next start"
        ),
    )
    max_files: int = Field(
        default=5000,
        ge=1,
        le=20_000,
        description="Files listed in a study and copied by an import, at most",
    )
    max_file_bytes: int = Field(default=1024**3, ge=1)
    max_import_bytes: int = Field(default=20 * 1024**3, ge=1)
    max_user_bytes: int = Field(
        default=100 * 1024**3, ge=1, description="Copied files a user may keep, over all imports"
    )
    max_copies: int = Field(default=4, ge=1, le=32, description="Imports copying at once")
    concurrency: int = Field(default=6, ge=1, le=32, description="Downloads at once, per import")
    timeout_s: float = Field(default=60.0, gt=0)
    abandoned_after_days: int = Field(
        default=7, ge=1, description="An import no project was made from is deleted after this"
    )
    interrupted_after_minutes: int = Field(
        default=15, ge=2, description="A copy silent for this long was cut short by a restart"
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_LAB_DATA_")

    @field_validator("platforms")
    @classmethod
    def _distinct_ids(cls, v: list[LabDataPlatform]) -> list[LabDataPlatform]:
        if len({p.id for p in v}) != len(v):
            raise ValueError("platforms: two entries share an id")
        return v


class NotebookExportConfig(BaseSettings):
    """Dashboard → notebook export and the per-component Python import.

    Gates the export endpoints, the component embed/figure-extraction endpoints
    and the Parquet data endpoint the generated notebooks read from.
    """

    enabled: bool = Field(
        default=False,
        description=(
            "Expose notebook export (a Quarto document, and the rendered report), component "
            "embeds and the Parquet data endpoint used by `depictio.notebook`. Off by default "
            "while the feature is finalised: the API answers 404 and the viewer hides the "
            "export (`features.notebook_export` in `/utils/server-info`)."
        ),
    )
    max_rows: int = Field(
        default=1_000_000,
        description=(
            "Largest table the Parquet data endpoint will serve in one response; "
            "bigger collections are refused with 413 so a notebook cannot pull an "
            "arbitrarily large table through the API. The table is built in the API's "
            "memory, so this is also that request's memory bound."
        ),
    )
    extract_timeout_s: int = Field(
        default=90,
        description=(
            "Seconds allowed for the headless render that extracts a Plotly figure from a "
            "React-rendered component."
        ),
    )
    render_enabled: bool = Field(
        default=True,
        description=(
            "Offer the rendered HTML report (and the combined report + dashboard file, the "
            "default export) as well as the Quarto document. Only read when `enabled` is on; "
            "the combined file also needs `DEPICTIO_STATIC_EXPORT_ENABLED`. On by default: the worker image "
            "ships Quarto and the Jupyter kernel (`WITH_QUARTO`, `--extra render`). Turn it "
            "off for a worker built without them; the render executes the exported document "
            "on a worker and costs a browser pass per rendered tile. "
            "The render never runs an author's Python itself: code-mode figures are drawn "
            "through the API's sandbox, and a dashboard carrying them is rendered only for "
            "the project's owners. Anonymous visitors cannot render."
        ),
    )
    render_timeout_s: int = Field(
        default=900,
        description="Seconds allowed for one `quarto render` of an exported document.",
    )
    render_prefix: str = Field(
        default="notebook_reports",
        description="S3 key prefix the rendered reports and their staged notebooks are written to.",
    )
    report_retention_hours: int = Field(
        default=72,
        description=(
            "How long a rendered report (HTML, PDF) is kept for download. Older objects "
            "under `render_prefix` are deleted by the next render that finishes, and the "
            "job's record expires with them (a TTL index)."
        ),
    )
    render_max_active_per_user: int = Field(
        default=2,
        description="Report renders one user may have queued or running at once (429 past it).",
    )
    render_max_per_hour: int = Field(
        default=20, description="Report renders one user may start in an hour (429 past it)."
    )
    render_per_ip_max: int = Field(
        default=6,
        ge=1,
        description=(
            "Report renders a reader who is not a project editor may start from one address "
            "per `render_window_s`, on top of the per-user limits: guest accounts are made at "
            "will. Fail closed (503 when the limiter cannot count)."
        ),
    )
    render_window_s: int = Field(
        default=3600, ge=1, description="Window of the per-address render limit, in seconds."
    )
    report_concurrency: int = Field(
        default=1,
        description=(
            "Reports rendering at once on the whole deployment. Keep it below the slots of "
            "the worker(s) consuming the report queue: a report waits on its tiles' browser "
            "passes (export queue), and a pass can wait on a compute task (default queue). "
            "A report that finds no free slot is retried later, without holding one."
        ),
    )
    extract_max_active_per_user: int = Field(
        default=4,
        description=(
            "Headless figure extractions one user may have pending at once (429 past it)."
        ),
    )
    extract_max_per_hour: int = Field(
        default=600,
        description="Headless figure extractions one user may start in an hour (429 past it).",
    )

    # The report layer editor: lets a dashboard carry its own export notes
    # (intro, conclusion, cover, tile placement), written by its editors. A
    # gate of its own so an operator can turn on notebook export (the reader
    # side) without opening the editor (the authoring side) yet. It only acts
    # when notebook export is on too: `enabled and report_editor`.
    report_editor: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "DEPICTIO_REPORT_EDITOR_ENABLED", "DEPICTIO_NOTEBOOK_EXPORT_REPORT_EDITOR"
        ),
        description=(
            "Expose the report layer editor: a dashboard carries its own versioned report "
            "layer (intro, conclusion, cover, which tiles belong in the report and in which "
            "order), written by `PUT /dashboards/report_layer/{id}`. Off by default while the "
            "feature is finalised: the routes answer 404 and the viewer hides the editor "
            "(`features.report_editor` in `/utils/server-info`). It only acts when `enabled` "
            "is on too."
        ),
    )

    preview_cache_dir: Optional[str] = Field(
        default=None,
        description=(
            "Root directory for the report editor's preview workdirs, one per user and "
            "dashboard (`<user_id>/<dashboard_id>`): Quarto's jupyter-cache keeps the "
            "executed cells of the last preview there, so an unchanged tile is not "
            "re-executed. ``None`` uses the system temporary directory "
            "(``<tmp>/depictio-preview``). Only the preview render uses it."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_NOTEBOOK_EXPORT_", populate_by_name=True)


class StaticExportConfig(BaseSettings):
    """The serverless dashboard export: one self-contained HTML file.

    Gates every `/serverless` route: the static export (preflight, can-export,
    dispatch, status, download) and the report runtime/manifest that the rendered
    report and the combined report + dashboard file embed. Its size and retention
    knobs stay in `PerformanceConfig`.
    """

    enabled: bool = Field(
        default=False,
        description=(
            "Expose the static (serverless) dashboard export and the runtime a rendered "
            "report embeds. Off by default while the feature is finalised: the API answers "
            "404 and the viewer hides the export (`features.static_export` in "
            "`/utils/server-info`). The offline CLI commands (`depictio dashboard "
            "export-static`, `combine-report`) do not read it."
        ),
    )

    public_download_enabled: bool = Field(
        default=False,
        description=(
            "Let visitors of a public project download a pre-built offline bundle, once "
            "the project owner turns it on for the project (#1480). Needs `enabled` too. "
            "Visitors never build: the bundle is rebuilt after a save or an ingestion, at "
            "the dashboard's default state, without the Python runtime and without the "
            "exporter's email. Off by default (`features.static_export_public_download`)."
        ),
    )
    public_download_default: bool = Field(
        default=True,
        description=(
            "Whether a public project offers visitors its offline copies until its owner "
            "decides (#1480). A public project's data are public, and every figure carries "
            "its data anyway, so the offer is on by default; an owner can still turn it off "
            "(`Project.public_offline_download`). Only acts with `public_download_enabled`."
        ),
    )
    public_download_per_ip_per_minute: int = Field(
        default=10,
        ge=1,
        description=(
            "Public bundle downloads one address may start per minute. Counted in Redis; "
            "with Redis unreachable every download is refused (503), never let through."
        ),
    )
    public_rebuild_delay_s: int = Field(
        default=120,
        ge=0,
        description=(
            "Seconds between the change that makes a public bundle stale and its rebuild, "
            "so a burst of autosaves or a multi-collection ingestion costs one build."
        ),
    )
    public_export_per_ip_max: int = Field(
        default=10,
        ge=1,
        description=(
            "Exports of their own view a visitor (not an owner) may start from one address "
            "per `public_export_window_s`, on top of the per-user limit: guest accounts "
            "are made at will. Fail closed, as the other export limits."
        ),
    )
    public_export_window_s: int = Field(
        default=600, ge=1, description="Window of the per-address visitor export limit, in seconds."
    )
    build_per_user_max: int = Field(
        default=5,
        ge=1,
        description="Static export builds one user may start per `build_per_user_window_s`.",
    )
    build_per_user_window_s: int = Field(
        default=600, ge=1, description="Window of the per-user build limit, in seconds."
    )
    queue_max_pending: int = Field(
        default=20,
        ge=1,
        description=(
            "Static export builds waiting or running on the whole instance (owner exports "
            "and public bundle rebuilds); one past it is refused with 429."
        ),
    )

    model_config = SettingsConfigDict(env_prefix="DEPICTIO_STATIC_EXPORT_")


# ── Root ──────────────────────────────────────────────────────────────────────


class Settings(BaseSettings):
    """Root application settings, composed of all subsystem configurations."""

    context: str = Field(
        default="server", description="Runtime context: 'server' (API/worker) or 'client' (CLI)"
    )

    # Core services
    fastapi: FastAPIConfig = Field(default_factory=FastAPIConfig)
    viewer: ViewerConfig = Field(default_factory=ViewerConfig)
    mongodb: MongoDBConfig = Field(default_factory=MongoDBConfig)
    s3: S3DepictioCLIConfig = Field(default_factory=S3DepictioCLIConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    gcs: GCSConfig = Field(default_factory=GCSConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    bootstrap: AuthBootstrapConfig = Field(default_factory=AuthBootstrapConfig)

    # Infrastructure
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    celery: CeleryConfig = Field(default_factory=CeleryConfig)
    s3_cache: S3CacheConfig = Field(default_factory=S3CacheConfig)
    multiqc_prerender: MultiQCPrerenderConfig = Field(default_factory=MultiQCPrerenderConfig)
    remote: RemoteConfig = Field(default_factory=RemoteConfig)
    local_data: LocalDataConfig = Field(default_factory=LocalDataConfig)

    # Optional features
    jbrowse: JBrowseConfig = Field(default_factory=JBrowseConfig)
    backup: BackupConfig = Field(default_factory=BackupConfig)
    events: EventsConfig = Field(default_factory=EventsConfig)
    monitoring: MonitoringConfig = Field(default_factory=MonitoringConfig)
    dashboard_versions: DashboardVersionsConfig = Field(default_factory=DashboardVersionsConfig)
    comments: CommentsConfig = Field(default_factory=CommentsConfig)
    ingestion: IngestionConfig = Field(default_factory=IngestionConfig)
    jobs: JobsConfig = Field(default_factory=JobsConfig)
    migration: MigrationConfig = Field(default_factory=MigrationConfig)
    lab_data: LabDataConfig = Field(default_factory=LabDataConfig)
    dashboard_yaml: DashboardYAMLConfig = Field(default_factory=DashboardYAMLConfig)
    structure_resolver: StructureResolverSettings = Field(default_factory=StructureResolverSettings)

    # Observability & development
    performance: PerformanceConfig = Field(default_factory=PerformanceConfig)
    usage_stats: UsageStatsConfig = Field(default_factory=UsageStatsConfig)
    telemetry: TelemetryConfig = Field(default_factory=TelemetryConfig)
    version_check: VersionCheckConfig = Field(default_factory=VersionCheckConfig)
    google_analytics: GoogleAnalyticsConfig = Field(default_factory=GoogleAnalyticsConfig)
    branding: BrandingConfig = Field(default_factory=BrandingConfig)
    feedback: FeedbackConfig = Field(default_factory=FeedbackConfig)
    profiling: ProfilingConfig = Field(default_factory=ProfilingConfig)
    notebook_export: NotebookExportConfig = Field(default_factory=NotebookExportConfig)
    static_export: StaticExportConfig = Field(default_factory=StaticExportConfig)

    disable_example_dashboards: bool = Field(
        default=False,
        description=(
            "Skip seeding the bundled reference projects and dashboards "
            "(iris, penguins, advanced visualisations, ampliseq, viralrecon) "
            "on API startup. Useful for clean-slate deployments where the "
            "demo content is not desired."
        ),
    )

    seed_projects: str = Field(
        default="",
        description=(
            "Comma-separated allowlist of reference projects to seed on API "
            "startup, e.g. 'iris' or 'iris,penguins'. Empty (the default) seeds "
            "all of them. Ignored when DEPICTIO_DISABLE_EXAMPLE_DASHBOARDS is "
            "true (that takes precedence and seeds nothing). Valid names: "
            "iris, penguins, ampliseq, advanced_viz_showcase, viralrecon."
        ),
    )

    seed_extra_projects: str = Field(
        default="",
        description=(
            "Comma-separated list of *optional* reference projects to seed in "
            "addition to the default set: 'catalog_conformance', 'genome_tracks_examples'. Empty (the "
            "default) seeds none of them. This is additive, unlike "
            "DEPICTIO_SEED_PROJECTS which narrows the default set: an optional "
            "project is a test fixture or a showcase, so it stays out of ordinary "
            "deployments until something asks for it. Ignored when "
            "DEPICTIO_DISABLE_EXAMPLE_DASHBOARDS is true."
        ),
    )

    enable_dev_endpoints: bool = Field(
        default=False,
        description=(
            "Expose destructive/test-only dev endpoints (utils/drop_S3_content, "
            "utils/drop_all_collections, events/test-trigger). Off by default so "
            "they 404 in production even for admins; enable only for local "
            "development and integration scripts."
        ),
    )

    model_config = SettingsConfigDict(
        env_prefix="DEPICTIO_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # Ignore extra fields in .env that aren't in the model
    )

    @property
    def seed_projects_filter(self) -> set[str] | None:
        """Allowlist of reference projects to seed, or None to seed all.

        Parses the ``DEPICTIO_SEED_PROJECTS`` CSV into a set. An empty/blank
        value yields ``None``, which callers treat as "seed everything".
        """
        names = {name.strip() for name in self.seed_projects.split(",") if name.strip()}
        return names or None

    @property
    def seed_extra_projects_filter(self) -> set[str]:
        """Optional reference projects to seed on top of the default set.

        Parses ``DEPICTIO_SEED_EXTRA_PROJECTS``. Empty means none: an optional
        project only exists because something (the e2e suite) asked for it.
        """
        return {name.strip() for name in self.seed_extra_projects.split(",") if name.strip()}

    @property
    def minio(self) -> S3DepictioCLIConfig:
        """Read-only alias of ``s3``, kept for scripts that still read ``settings.minio``."""
        return self.s3

    @model_validator(mode="after")
    def _enforce_server_secrets(self) -> "Settings":
        """Fail fast at startup if server-context secrets are missing or weak.

        Skipped in client (CLI) context — the CLI talks to a remote API and
        doesn't hold the S3 secret key or seed admins itself.
        """
        if self.context != "server":
            return self

        # Single-user mode is for local development — no secret enforcement.
        if self.auth.is_single_user_mode:
            return self

        errors: list[str] = []

        # The S3 secret key is consumed by API + worker, so it must always
        # be set on a server boot regardless of single-user / public mode,
        # when S3 holds the instance bucket. Another backend has no S3 key.
        if self.storage.backend == "s3":
            s3_pw = self.s3.root_password.get_secret_value()
            if s3_pw.lower() in _WEAK_PASSWORDS_S3:
                errors.append(
                    "DEPICTIO_S3_ROOT_PASSWORD (legacy: DEPICTIO_MINIO_ROOT_PASSWORD) is unset "
                    "or matches a known-default value. "
                    "Set it to a strong secret before starting the server."
                )
            elif len(s3_pw) < _MIN_SECRET_LEN:
                errors.append(
                    "DEPICTIO_S3_ROOT_PASSWORD (legacy: DEPICTIO_MINIO_ROOT_PASSWORD) must be "
                    f"at least {_MIN_SECRET_LEN} characters."
                )
        elif self.storage.backend == "gcs" and not self.gcs.bucket:
            errors.append("DEPICTIO_GCS_BUCKET must name the instance's bucket.")

        # Bootstrap admin credentials. Empty values are allowed at validator
        # time — the admin may already exist in MongoDB from a prior boot, in
        # which case the bootstrap is a no-op. ``db_init`` does the final
        # "no admin in DB + no env" check there because only that layer can
        # talk to the database.
        admin_pw = self.bootstrap.admin_password.get_secret_value()
        if admin_pw:
            if admin_pw.lower() in _WEAK_PASSWORDS:
                errors.append(
                    "DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD matches a known-default value; "
                    "choose a stronger secret."
                )
            elif len(admin_pw) < _MIN_SECRET_LEN:
                errors.append(
                    "DEPICTIO_BOOTSTRAP_ADMIN_PASSWORD must be at least "
                    f"{_MIN_SECRET_LEN} characters."
                )

        if errors:
            raise ValueError("Insecure configuration:\n  - " + "\n  - ".join(errors))

        return self
