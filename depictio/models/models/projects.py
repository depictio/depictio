import os
import re
from typing import Literal

from beanie import Document
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from depictio.models.config import DEPICTIO_CONTEXT
from depictio.models.logging import logger
from depictio.models.models.base import MongoModel
from depictio.models.models.data_collections import DataCollection, DataCollectionResponse
from depictio.models.models.joins import JoinDefinition
from depictio.models.models.links import DCLink
from depictio.models.models.migration import ProjectProvenance, PublishedLock
from depictio.models.models.realtime import RealtimeConfig
from depictio.models.models.templates import TemplateOrigin
from depictio.models.models.users import Permission
from depictio.models.models.workflows import Workflow, WorkflowResponse
from depictio.models.timestamps import utc_now_str


class ProjectPermissionRequest(BaseModel):
    project_id: str
    permissions: dict
    model_config = ConfigDict(arbitrary_types_allowed=True)


class Project(MongoModel):
    name: str
    description: str | None = None
    data_management_platform_project_url: str | None = None
    workflows: list[Workflow] = []  # Optional for basic projects
    data_collections: list[DataCollection] = []  # Direct data collections for basic projects
    joins: list[JoinDefinition] = []  # Top-level join definitions for client-side joining
    links: list[DCLink] = []  # Universal DC links for cross-DC filtering
    yaml_config_path: str | None = None  # Optional for basic projects
    permissions: Permission
    is_public: bool = False
    # Visitors may download a pre-built offline bundle of this project's
    # dashboards (#1480). Server-owned: written only by
    # `PUT /projects/{id}/public_offline_download`. `None` until the owner
    # decides: the instance's default (`static_export.public_download_default`)
    # then applies. Has no effect on a private project.
    public_offline_download: bool | None = None
    # Token-less visitors from the instance's internal networks may read this
    # project, read-only (#1526). Server-owned: written only by
    # `PUT /projects/{id}/internal_anonymous_read`, by an owner. Has no effect
    # unless the instance enables internal read-only access.
    internal_anonymous_read: bool = False
    # The "Public" visibility behind sign-in: anyone, without an account, reads
    # this project. Server-owned, always written with `is_public` by
    # `PUT /projects/{id}/visibility`; read only together with `is_public` and
    # only where `DEPICTIO_AUTH_ANONYMOUS_PUBLIC_PROJECTS_ENABLED` is on.
    # None/False: no anonymous reader (the "Instance" or "Private" positions).
    anonymous_read: bool | None = None
    hash: str | None = None
    # Creation timestamp, UTC, "%Y-%m-%d %H:%M:%S".
    registration_time: str = Field(default_factory=utc_now_str)
    # Last modification timestamp, UTC. Stamped by the API on every update;
    # empty on projects that have never been edited since creation.
    last_modified: str = ""
    # Legacy. A project created from the CLI is stamped "advanced", one created
    # in the UI "basic", but the type no longer decides what either can do: the
    # UI manages data collections of both. Kept so existing projects, exports
    # and the CLI keep validating; new code should not branch on it.
    project_type: Literal["basic", "advanced"] = "basic"
    # User override of the detected project layout; None means detect. Read by
    # the viewer only, no backend behaviour depends on it.
    layout: Literal["runs", "pipeline", "tables"] | None = None
    realtime: RealtimeConfig | None = None  # Optional real-time event configuration
    template_origin: TemplateOrigin | None = None  # Tracks if project was created from a template
    # Server-written only (never taken from a create/update payload): which
    # Depictio created the project and the instances it was imported through.
    provenance: ProjectProvenance | None = None
    # Set when the project is published read-only: every content- or
    # data-mutating route answers 409 (see projects_endpoints/publish_lock.py).
    published_lock: PublishedLock | None = None
    # Imported for a requester with no account here yet: they become owner at
    # their first SSO login with this email (projects_endpoints/pending_owner.py).
    pending_owner_email: str | None = None

    # What INVOKED the most recent ingestion, which is a different question from
    # what produced the data: `WorkflowConfig.engine_name` already reads
    # "nextflow" for any nf-core output, including output a human ingested by
    # typing the command. This says whether anyone typed it at all.
    #
    # Deliberately a plain string rather than an enum, so a future trigger (a
    # Snakemake onsuccess hook, a directory watcher, an API call) needs no model
    # change and no migration. Normalised on the way in, because "Nextflow",
    # "nextflow " and "nextflow" becoming three distinct values is exactly how an
    # open vocabulary rots.
    #
    # Re-ingesting stamps the current invocation: the field describes the latest
    # ingestion, not the project's birth. That is why it is not called
    # `created_via`, which would be a lie after an --attach-run.
    triggered_by: str = "manual"

    @field_validator("triggered_by", mode="before")
    @classmethod
    def normalize_triggered_by(cls, v):
        if v is None:
            return "manual"
        return str(v).strip().lower() or "manual"

    @field_validator("name")
    @classmethod
    def validate_name(cls, v):
        if not v:
            raise ValueError("Project name cannot be empty")
        return v

    # @model_validator(mode="before")
    # def compute_hash(cls, values: dict) -> dict:
    #     """
    #     Compute the hash of the project configuration.
    #     """
    #     # Compute the hash of the project configuration after removing all the "registration_time" fields in project and nested objects
    #     values.pop("registration_time", None)
    #     for workflow in values["workflows"]:
    #         if workflow.get("registration_time"):
    #             # Remove registration_time from workflow and its data_collections
    #             workflow.pop("registration_time", None)
    #         for data_collection in workflow["data_collections"]:
    #             if data_collection.get("registration_time"):
    #                 # Remove registration_time from data_collection
    #                 data_collection.pop("registration_time", None)
    #             # data_collection.pop("registration_time", None)

    #     hash_str = hashlib.md5(
    #         json.dumps(convert_objectid_to_str(values), sort_keys=True).encode()
    #     ).hexdigest()
    #     values["hash"] = hash_str
    #     return values

    @field_validator("yaml_config_path")
    @classmethod
    def validate_yaml_config_path(cls, v, info):
        # Basic projects don't require yaml_config_path
        project_type = info.data.get("project_type", "basic") if info.data else "basic"
        if project_type == "basic" and not v:
            return None

        if DEPICTIO_CONTEXT.lower() == "cli":
            # Check if looks like a valid path but do not check if it exists
            if v and not os.path.isabs(v):
                raise ValueError("Path must be absolute")
            return v
        else:
            if not v and project_type == "advanced":
                raise ValueError("Path cannot be empty for advanced projects")
            return v

    @field_validator("data_management_platform_project_url")
    @classmethod
    def validate_data_management_platform_project_url(cls, v):
        # Check if looks like a valid URL
        if not v:
            return v
        if not re.match(r"https?://", v):
            raise ValueError("Invalid URL")
        return v

    @model_validator(mode="after")
    def validate_data_collection_tag_uniqueness(self) -> "Project":
        """
        Warn if data collection tags are not unique across workflows.

        This helps prevent ambiguity when using unscoped tags in joins.
        """
        all_tags: dict[str, list[str]] = {}  # tag -> list of workflows using it

        for workflow in self.workflows:
            for dc in workflow.data_collections:
                tag = dc.data_collection_tag
                if tag not in all_tags:
                    all_tags[tag] = []
                all_tags[tag].append(workflow.name)

        # Check for duplicates
        duplicates = {tag: workflows for tag, workflows in all_tags.items() if len(workflows) > 1}

        if duplicates:
            duplicate_info = ", ".join(
                [f"'{tag}' in {workflows}" for tag, workflows in duplicates.items()]
            )
            logger.warning(
                f"⚠️  Duplicate DC tags found across workflows: {duplicate_info}. "
                "Consider using workflow-scoped references (e.g., 'workflow.tag') in joins "
                "to avoid ambiguity."
            )

        return self


class ProjectResponse(Project):
    """Permissive Project model for API responses.

    Extends Project with extra="allow" and uses WorkflowResponse for nested workflows
    to handle extra fields at all nesting levels.
    Inherits the from_mongo() method from MongoModel which handles _id → id conversion.
    """

    # Override to use permissive response models
    workflows: list[WorkflowResponse] = []
    data_collections: list[DataCollectionResponse] = []

    model_config = ConfigDict(extra="allow")


class ProjectBeanie(Project, Document):
    class Settings:
        name = "projects"
