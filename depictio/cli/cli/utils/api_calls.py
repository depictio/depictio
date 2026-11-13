import io
import json
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import typer
from pydantic import validate_call
from rich.markup import escape

from depictio.cli.cli.utils.common import (
    generate_api_headers,
    get_http_client,
    load_depictio_config,
)
from depictio.cli.cli.utils.http_retry import request_with_retry
from depictio.cli.cli.utils.rich_utils import rich_print_checked_statement
from depictio.cli.cli_logging import logger
from depictio.models.models.base import BaseModel, PyObjectId
from depictio.models.models.cli import CLIConfig
from depictio.models.models.files import File
from depictio.models.models.workflows import WorkflowRun
from depictio.models.utils import convert_model_to_dict


@validate_call
def api_login(yaml_config_path: str = "~/.depictio/CLI.yaml") -> dict:
    """
    Login to the Depictio API using the CLI configuration.

    The result holds ``success`` and ``status_code``, the HTTP status the server
    answered: a failure is the token's only for a 401 or a 403, or a 200 whose verdict
    is no. See report_login_failure.
    """
    loaded_config = load_depictio_config(yaml_config_path=yaml_config_path)
    # Build headers from the MODEL (not the dumped dict) so validate_call's
    # union coercion can't re-validate — and historically mutate — the payload.
    api_headers = generate_api_headers(loaded_config)
    # mode="json" stringifies ObjectIds/datetimes AND masks the SecretStr S3
    # secret — the server only reads ``user.token`` from this payload, so the
    # masked value is fine (and keeps the secret out of logs and transit).
    depictio_CLI_config = loaded_config.model_dump(mode="json")
    # Not the dump itself: it holds the live access token, and verbose logs of a
    # pipeline run are archived.
    logger.debug(
        f"Depictio CLI configuration loaded: {loaded_config.api_base_url}, "
        f"user {loaded_config.user.email}"
    )
    rich_print_checked_statement("Checking server accessibility...", "info")

    # Connect to depictio API. Generous timeout because this is the CLI's
    # first hit on the API — on a cold-started backend (gunicorn worker
    # just forked, Beanie/Mongo connection pool establishing on first DB
    # call, validators warming) the response can take noticeably longer
    # than httpx's 5 s default. 120 s is well past any reasonable
    # cold-path; the call still returns as soon as the server responds.
    # 30 s wasn't enough in CI minikube/compose environments where the
    # first Beanie query pays the full async-driver init cost.
    url = f"{depictio_CLI_config['api_base_url']}/depictio/api/v1/cli/validate_cli_config"
    response = get_http_client().post(
        url,
        json=depictio_CLI_config,
        # /validate_cli_config now requires a bearer token (was unauthenticated);
        # the same token already lives in the posted config body.
        headers=api_headers,
        timeout=120.0,
    )
    if response.status_code == 200:
        logger.info("Depictio CLI configuration is model-compliant.")
        rich_print_checked_statement("Depictio CLI configuration is model-compliant.", "success")
        response_data = response.json()
        logger.debug(f"Response data: {response_data}")
        if response_data.get("success"):
            return {
                "success": True,
                "status_code": response.status_code,
                "CLI_config": depictio_CLI_config,
                "is_admin": response_data.get("is_admin", False),
                "user_id": response_data.get("user_id"),
                "email": response_data.get("email"),
            }
        else:
            logger.debug(
                f"Depictio CLI configuration was not validated by the server: {response.text}"
            )
            rich_print_checked_statement(
                "Depictio CLI configuration was not validated by the server: "
                f"{escape(response.text)}",
                "error",
            )
            return {"success": False, "status_code": response.status_code}
    else:
        logger.debug(f"The server answered HTTP {response.status_code}: {response.text}")
        if response.status_code in (401, 403, 422):
            rich_print_checked_statement(
                f"Depictio CLI configuration is invalid: {escape(response.text)}", "error"
            )
        else:
            # Not a verdict on the configuration: a viewer host's 404 page, a proxy's
            # 502 page. Their HTML stays in the debug log.
            rich_print_checked_statement(
                f"The server answered HTTP {response.status_code} to {escape(url)}", "error"
            )
        return {"success": False, "status_code": response.status_code}


@validate_call
def api_provision_user(api_base_url: str, email: str, provisioning_key: str) -> dict:
    """Provision (create-or-get) a user via the shared provisioning key.

    Returns the provisioning payload, which includes a long-lived run token the
    CLI uses to act as ``email`` for the rest of the run. The provisioning key
    is the only credential — no per-user identity is needed on the caller side.
    """
    response = get_http_client().post(
        f"{api_base_url}/depictio/api/v1/auth/provision_user",
        json={"email": email},
        headers={"api-key": provisioning_key},
        timeout=60.0,  # cold-start safety net (httpx default of 5 s is too aggressive)
    )
    if response.status_code != 200:
        raise RuntimeError(f"User provisioning failed ({response.status_code}): {response.text}")
    return response.json()


@validate_call
def api_create_magic_link(CLI_config: CLIConfig) -> dict:
    """Mint a short-lived, single-use magic-link login for the current user.

    Authenticated as the (provisioned) user via the bearer token in
    ``CLI_config``. Returns ``{ticket, expire_datetime, login_url}`` where
    ``login_url`` carries the ticket in its fragment.
    """
    response = get_http_client().post(
        f"{CLI_config.api_base_url}/depictio/api/v1/auth/me/magic_link",
        headers=generate_api_headers(CLI_config),
        timeout=60.0,  # cold-start safety net (httpx default of 5 s is too aggressive)
    )
    if response.status_code != 200:
        raise RuntimeError(f"Magic-link creation failed ({response.status_code}): {response.text}")
    return response.json()


@validate_call
def api_get_project_from_id(project_id: PyObjectId, CLI_config: CLIConfig):
    """
    Get a project from the server using the project ID.
    """
    # First check if the project exists on the server DB for existing IDs and if the same metadata hash is used
    logger.info(f"Getting project with ID: {project_id}")
    response = get_http_client().get(
        f"{CLI_config.api_base_url}/depictio/api/v1/projects/get/from_id",
        params={"project_id": project_id},
        headers=generate_api_headers(CLI_config),
        timeout=60.0,  # cold-start safety net (httpx default of 5 s is too aggressive)
    )
    return response


@validate_call
def api_get_project_from_name(project_name: str, CLI_config: CLIConfig):
    """
    Get a project from the server using the project ID.
    """
    # First check if the project exists on the server DB for existing IDs and if the same metadata hash is used
    # Quoted: a '#' or '?' in the name would otherwise end the path, so the project a
    # run created under that name could never be found again.
    response = get_http_client().get(
        f"{CLI_config.api_base_url}/depictio/api/v1/projects/get/from_name/"
        f"{quote(project_name, safe='')}",
        # params={"project_name": project_name},
        headers=generate_api_headers(CLI_config),
        timeout=60.0,  # cold-start safety net (httpx default of 5 s is too aggressive)
    )
    return response


@validate_call
def api_update_dc_specific_properties(
    data_collection_id: str, properties: dict, CLI_config: CLIConfig
):
    """Update dc_specific_properties for a data collection via the API."""
    response = get_http_client().patch(
        f"{CLI_config.api_base_url}/depictio/api/v1/datacollections/{data_collection_id}/dc_specific_properties",
        json=properties,
        headers=generate_api_headers(CLI_config),
        timeout=60.0,
    )
    return response


@validate_call
def api_create_project(project_config: dict, CLI_config: CLIConfig):
    """
    Create a project on the server.
    """
    logger.info("Creating project on server...")

    response = get_http_client().post(
        f"{CLI_config.api_base_url}/depictio/api/v1/projects/create",
        json=project_config,
        headers=generate_api_headers(CLI_config),
        timeout=60.0,  # cold-start safety net (httpx default of 5 s is too aggressive)
    )

    return response


@validate_call
def api_update_project(project_config: dict, CLI_config: CLIConfig):
    """
    Update a project on the server.
    """
    logger.info("Updating project on server...")
    logger.debug(f"Project configuration: {project_config}")

    response = get_http_client().put(
        f"{CLI_config.api_base_url}/depictio/api/v1/projects/update",
        json=project_config,
        headers=generate_api_headers(CLI_config),
        timeout=60.0,  # cold-start safety net (httpx default of 5 s is too aggressive)
    )

    return response


def _project_write_outcome(response: httpx.Response) -> tuple[bool, str | None]:
    """Normalise a /projects/create|update response into ``(succeeded, detail)``.

    ``/projects/create`` answers **HTTP 200 with a failure body** for the cases
    that matter to an automated trigger - ``409`` when the name is taken and
    ``403`` in public/demo mode - so the transport status alone silently reports
    a project that was never written. Read the body when there is one.
    """
    if response.status_code != 200:
        return False, response.text
    try:
        body = response.json()
    except ValueError:
        return True, None
    if isinstance(body, dict) and body.get("success") is False:
        return False, body.get("message") or response.text
    return True, None


@validate_call
def api_sync_project_config_to_server(
    CLI_config: CLIConfig, ProjectConfig: dict, update: bool = False
) -> dict:
    """
    Sync the pipeline configuration to the server.

    Returns a verdict dict ``{"action": "created" | "updated" | "exists"}``.
    ``"exists"`` means the project is already on the server and ``update`` was not
    requested: that is a *decision for the caller*, not an error, which is why it
    is returned rather than raised. It used to ``raise typer.Exit(code=0)``, and
    since ``typer.Exit`` subclasses ``RuntimeError`` the caller's ``except
    Exception`` swallowed it and reported an empty "sync failed" with exit code 1 -
    exactly the path a second automated trigger takes.
    """
    rich_print_checked_statement("Syncing pipeline configuration to server...", "info")

    # Check if the project exists on the server
    logger.debug(f"Project configuration: {ProjectConfig}")
    project_config = ProjectConfig

    # First try to find project by ID (for updates to existing projects with new names)
    response_by_id = None
    if "id" in ProjectConfig:
        try:
            response_by_id = api_get_project_from_id(PyObjectId(ProjectConfig["id"]), CLI_config)
            logger.info(
                f"Checked project by ID {ProjectConfig['id']}: status {response_by_id.status_code}"
            )
        except Exception as e:
            logger.info(f"Could not check project by ID: {e}")
            response_by_id = None

    # If found by ID, use that response; otherwise check by name
    if response_by_id and response_by_id.status_code == 200:
        response = response_by_id
        logger.info("Project found by ID, will update existing project")
    else:
        response = api_get_project_from_name(str(ProjectConfig["name"]), CLI_config)
        logger.info(
            f"Checked project by name '{ProjectConfig['name']}': status {response.status_code}"
        )

    if response.status_code == 200:
        rich_print_checked_statement("Project configuration found on server", "info")
        logger.debug(f"Project configuration found on server: {response.json()}")

        # Already on the server and no update requested: hand the decision back.
        if not update:
            logger.info("Project already exists on server and no update was requested.")
            return {"action": "exists"}

        # If update flag is True, update the project on the server
        rich_print_checked_statement(
            "--update flag set, updating project configuration on server...", "info"
        )
        logger.debug(f"Updating project configuration on server: {project_config}")
        response = api_update_project(project_config, CLI_config)
        succeeded, detail = _project_write_outcome(response)
        if not succeeded:
            logger.debug(f"Failed to update project on server: {detail}")
            rich_print_checked_statement(
                f"Failed to update project on server: {escape(str(detail))}", "error"
            )
            raise typer.Exit(code=1)
        rich_print_checked_statement("Project updated on server", "success")
        logger.info("Project updated on server")
        return {"action": "updated"}

    elif response.status_code == 404:
        logger.info("Project configuration not found on server.")
        rich_print_checked_statement(
            "Project configuration not found on server, creating project...", "info"
        )
        # Create the project on the server
        response = api_create_project(project_config, CLI_config)
        succeeded, detail = _project_write_outcome(response)
        if not succeeded:
            logger.debug(f"Failed to create project on server: {detail}")
            rich_print_checked_statement(
                f"Failed to create project on server: {escape(str(detail))}", "error"
            )
            raise typer.Exit(code=1)
        logger.info("Project created on server")
        rich_print_checked_statement("Project created on server", "success")
        return {"action": "created"}

    else:
        rich_print_checked_statement(
            f"Could not look up project on server (HTTP {response.status_code}): "
            f"{escape(response.text)}",
            "error",
        )
        raise typer.Exit(code=1)


@validate_call
def api_create_files(
    files: list[File], CLI_config: "CLIConfig", update: bool = False
) -> httpx.Response:
    """
    Create or update files on the server using a bulk upsert.

    Args:
        files (List[dict]): A list of file dictionaries to send.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.
        update (bool, optional): If True, update existing files; otherwise, insert only new ones. Defaults to False.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info("Uploading files to the server...")

    files = [convert_model_to_dict(f) for f in files]

    payload = {"files": files, "update": update}
    logger.debug(f"Files: {files[:2]}")  # Log only the first two files for brevity
    light_payload = {"files": files[:2], "update": update}
    logger.debug(f"Light Payload: {light_payload}")  # Log only the first two files for brevity
    url = f"{CLI_config.api_base_url}/depictio/api/v1/files/upsert_batch"

    logger.debug(f"Payload: {payload}")

    # Safe to retry: /files/upsert_batch is a true upsert keyed on file_location,
    # so a replayed batch converges to the same registry state.
    response = request_with_retry(
        "POST",
        url,
        json=payload,
        headers=generate_api_headers(CLI_config),
        timeout=120.0,  # 2 minutes timeout for file batch operations
        idempotent=True,
    )
    return response


# @validate_call
def api_get_files_by_dc_id(dc_id: str, CLI_config: CLIConfig) -> httpx.Response:
    """
    Get files from the server using the data collection ID.

    Args:
        dc_id (str): Data collection ID to filter files by.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info(f"Getting files for data collection ID: {dc_id}")
    # The URL only: the config and the headers carry the access token.
    logger.info(f"{CLI_config.api_base_url}/depictio/api/v1/files/list/{dc_id}")
    response = request_with_retry(
        "GET",
        f"{CLI_config.api_base_url}/depictio/api/v1/files/list/{dc_id}",
        headers=generate_api_headers(CLI_config),
        timeout=60.0,  # Increase timeout to 60 seconds
        idempotent=True,
    )
    return response


def api_create_files_chunked(
    files: list[File],
    CLI_config: CLIConfig,
    *,
    update: bool = False,
    chunk_size: int = 1000,
    concurrency: int = 4,
) -> list[httpx.Response]:
    """Register files in bounded, concurrent batches.

    The single unbounded POST this replaces sent every file of a data collection
    in one JSON body against a 120 s timeout — a live failure mode on large
    runs, not a theoretical one. ``/files/upsert_batch`` keys on
    ``file_location``, so chunks are order-independent and each one is
    individually retryable.

    Returns every response so the caller can inspect failures; it does not
    raise on a non-2xx, matching ``api_create_files``.
    """
    if not files:
        return []

    chunks = [files[i : i + chunk_size] for i in range(0, len(files), chunk_size)]
    if len(chunks) == 1 or concurrency <= 1:
        return [
            api_create_files(files=chunk, CLI_config=CLI_config, update=update) for chunk in chunks
        ]

    logger.info(
        f"Uploading {len(files)} files in {len(chunks)} chunk(s), concurrency={concurrency}"
    )
    responses: list[httpx.Response] = []
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [
            executor.submit(api_create_files, files=chunk, CLI_config=CLI_config, update=update)
            for chunk in chunks
        ]
        for future in as_completed(futures):
            responses.append(future.result())
    return responses


def _delete_concurrently(
    ids: list[str],
    delete_one: Callable[[str, CLIConfig], httpx.Response],
    CLI_config: CLIConfig,
    *,
    concurrency: int = 4,
) -> int:
    """Fan out per-id deletes and count the successes.

    The fallback for a server without /files/delete_batch and /runs/delete_batch:
    cleanup there is one round-trip per id, which on a large project meant
    thousands of sequential requests.
    """
    if not ids:
        return 0

    def deleted_one(item: str) -> bool:
        try:
            return delete_one(item, CLI_config).status_code < 400
        except httpx.HTTPError as exc:
            # Cleanup is best-effort: a stale id that cannot be removed must
            # not abort a scan that otherwise succeeded.
            logger.warning(f"Delete failed during cleanup: {exc}")
            return False

    if concurrency <= 1 or len(ids) == 1:
        return sum(deleted_one(item) for item in ids)

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        return sum(executor.map(deleted_one, ids))


def _delete_batch_or_fallback(
    ids: list[str],
    *,
    endpoint: str,
    payload_key: str,
    delete_one: Callable[[str, CLIConfig], httpx.Response],
    CLI_config: CLIConfig,
    concurrency: int,
    chunk_size: int = 5000,
) -> int:
    """Delete via the batch endpoint, falling back to ``delete_one`` per id when
    unavailable.

    A 404 means the server predates /…/delete_batch. Falling back keeps a new
    CLI working against an older API instead of silently leaving stale records
    behind, which is the failure mode that matters here — cleanup that quietly
    does nothing looks identical to cleanup that had nothing to do.
    """
    if not ids:
        return 0

    url = f"{CLI_config.api_base_url}/depictio/api/v1/{endpoint}"
    deleted = 0
    failed = 0
    for start in range(0, len(ids), chunk_size):
        chunk = ids[start : start + chunk_size]
        try:
            response = request_with_retry(
                "POST",
                url,
                json={payload_key: chunk},
                headers=generate_api_headers(CLI_config),
                timeout=120.0,
                idempotent=True,
            )
        except httpx.HTTPError as exc:
            # Only what is left: the chunks before this one are already deleted,
            # and counted.
            logger.warning(f"Batch delete failed ({exc}); falling back to per-id deletes.")
            deleted += _delete_concurrently(
                ids[start:], delete_one, CLI_config, concurrency=concurrency
            )
            break

        if response.status_code == 404:
            logger.info("Server has no batch delete endpoint; falling back to per-id deletes.")
            deleted += _delete_concurrently(
                ids[start:], delete_one, CLI_config, concurrency=concurrency
            )
            break
        if response.status_code >= 400:
            # The chunk's ids stay; the summary below says how many.
            logger.warning(f"Batch delete returned {response.status_code}: {response.text}")
            failed += len(chunk)
            continue
        deleted += response.json().get("deleted", 0)

    if failed:
        logger.warning(f"{failed} of {len(ids)} id(s) could not be deleted via {endpoint}.")
    return deleted


def api_delete_files(file_ids: list[str], CLI_config: CLIConfig, *, concurrency: int = 4) -> int:
    """Remove files, preferring one batch request over N round-trips."""
    return _delete_batch_or_fallback(
        file_ids,
        endpoint="files/delete_batch",
        payload_key="file_ids",
        delete_one=api_delete_file,
        CLI_config=CLI_config,
        concurrency=concurrency,
    )


def api_delete_runs(run_ids: list[str], CLI_config: CLIConfig, *, concurrency: int = 4) -> int:
    """Remove runs, preferring one batch request over N round-trips."""
    return _delete_batch_or_fallback(
        run_ids,
        endpoint="runs/delete_batch",
        payload_key="run_ids",
        delete_one=api_delete_run,
        CLI_config=CLI_config,
        concurrency=concurrency,
    )


# Optionally, if you also need to push runs, you could create a similar function:


@validate_call
def api_get_runs_by_wf_id(wf_id: str, CLI_config: CLIConfig) -> httpx.Response:
    """
    Get runs from the server using the workflow ID.

    Args:
        wf_id (str): Workflow ID to filter runs by.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info(f"Getting runs for workflow ID: {wf_id}")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/runs/list/{wf_id}"
    response = request_with_retry(
        "GET", url, headers=generate_api_headers(CLI_config), timeout=60.0, idempotent=True
    )
    return response


class UpsertWorkflowRun(BaseModel):
    runs: list[WorkflowRun]
    update: bool = False


@validate_call
def api_upsert_runs_batch(
    runs: list[WorkflowRun], CLI_config: CLIConfig, update: bool = False
) -> httpx.Response:
    """
    Create or update runs on the server using a bulk upsert.

    Args:
        runs (List[dict]): A list of run dictionaries to send.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.
        update (bool, optional): If True, update existing runs; otherwise, insert only new ones. Defaults to False.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info("Uploading runs to the server...")
    logger.debug(f"Runs: {runs[:2]}")
    runs = [convert_model_to_dict(r) for r in runs]
    logger.debug(f"Runs: {runs[:2]}")

    # payload = {"runs": {}, "update": update}
    payload = {"runs": runs, "update": update}
    logger.debug(f"Payload runs upsert batch: {payload}")
    url = f"{CLI_config.api_base_url}/depictio/api/v1/runs/upsert_batch"

    # Safe to retry: /runs/upsert_batch is a true upsert keyed on run_tag.
    response = request_with_retry(
        "POST",
        url,
        json=payload,
        headers=generate_api_headers(CLI_config),
        timeout=120.0,  # 2 minutes timeout for runs batch operations
        idempotent=True,
    )
    return response


def api_monitoring_ingestion_start(
    CLI_config: CLIConfig,
    command: str = "ingest",
    project_id: str | None = None,
    project_name: str | None = None,
    cli_version: str | None = None,
    command_line: str | None = None,
    cli_config_path: str | None = None,
    project_config_path: str | None = None,
    data_root: str | None = None,
    trigger: str | None = None,
    trigger_reason: str | None = None,
) -> str | None:
    """Open a server-side ingestion-run record. Best-effort.

    Returns the server-assigned ``run_id`` on success, or ``None`` if monitoring
    is disabled/unreachable — the caller must never let this abort the ingestion.
    """
    try:
        url = f"{CLI_config.api_base_url}/depictio/api/v1/monitoring/ingestion/start"
        payload = {
            "command": command,
            "project_id": project_id,
            "project_name": project_name,
            "cli_version": cli_version,
            "command_line": command_line,
            "cli_config_path": cli_config_path,
            "project_config_path": project_config_path,
            "data_root": data_root,
            "trigger": trigger,
            "trigger_reason": trigger_reason,
        }
        response = get_http_client().post(
            url, json=payload, headers=generate_api_headers(CLI_config), timeout=30.0
        )
        if response.status_code == 200:
            return response.json().get("run_id")
        logger.debug(f"Monitoring ingestion start skipped (HTTP {response.status_code})")
    except Exception as exc:
        logger.debug(f"Monitoring ingestion start failed (non-fatal): {exc}")
    return None


def api_monitoring_ingestion_step(
    CLI_config: CLIConfig,
    run_id: str,
    step: dict,
    current_step: str | None = None,
    counters: dict | None = None,
    progress: dict | None = None,
) -> bool:
    """Report one step of an in-flight run. Best-effort; never raises.

    Returns False when the server does not accept step updates (older API), so
    a caller can stop trying instead of retrying for the whole run.

    Note the server answers 200 with ``{"throttled": true}`` rather than 429
    when a run exceeds its update rate. A dropped progress ping is not an error
    and must not trigger a client retry, so that still counts as success here.
    """
    try:
        url = f"{CLI_config.api_base_url}/depictio/api/v1/monitoring/ingestion/{run_id}/step"
        payload: dict = {"step": step}
        if current_step is not None:
            payload["current_step"] = current_step
        if counters:
            payload["counters"] = counters
        if progress:
            payload["progress"] = progress
        response = get_http_client().post(
            url, json=payload, headers=generate_api_headers(CLI_config), timeout=10.0
        )
        if response.status_code == 200:
            return True
        if response.status_code in (404, 422):
            # 404: monitoring disabled or endpoint absent. 422: this server's
            # IngestionStep is extra="forbid" and predates a field we send.
            # Both are permanent for this run — tell the caller to give up.
            logger.debug(f"Monitoring step updates unavailable (HTTP {response.status_code})")
            return False
        logger.debug(f"Monitoring step update skipped (HTTP {response.status_code})")
    except Exception as exc:
        logger.debug(f"Monitoring step update failed (non-fatal): {exc}")
    return True


def api_agent_heartbeat(CLI_config: CLIConfig, agent: dict) -> bool:
    """Report that a long-running CLI agent is alive. Best-effort; never raises.

    Returns False when the server does not support agents (404 on an older API)
    so the caller can stop trying and log once, rather than warning on every
    beat for the lifetime of the process.
    """
    try:
        url = f"{CLI_config.api_base_url}/depictio/api/v1/monitoring/agents/heartbeat"
        response = get_http_client().post(
            url, json=agent, headers=generate_api_headers(CLI_config), timeout=15.0
        )
        if response.status_code == 404:
            return False
        if response.status_code >= 400:
            logger.debug(f"Agent heartbeat rejected (HTTP {response.status_code})")
        return True
    except Exception as exc:
        logger.debug(f"Agent heartbeat failed (non-fatal): {exc}")
        return True


def api_agent_claim_trigger(CLI_config: CLIConfig, agent_id: str) -> bool | None:
    """Claim a "Run now" pressed in the web UI. Best-effort; never raises.

    ``True`` means a run was requested and is now this process's to perform —
    the server cleared it atomically, so it will not be handed out twice.

    ``None`` means the server has no such route (an older API), so the caller
    can stop polling instead of issuing a doomed request every few seconds for
    the lifetime of the watcher. An unknown agent is not a 404 here; it answers
    "nothing pending", which is why the two cases can be told apart.

    Any other failure returns ``False``: a watcher that cannot reach the server
    should keep watching on its own triggers, not stop.
    """
    try:
        url = f"{CLI_config.api_base_url}/depictio/api/v1/monitoring/agents/{agent_id}/claim"
        response = get_http_client().post(
            url, headers=generate_api_headers(CLI_config), timeout=10.0
        )
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            logger.debug(f"Trigger claim rejected (HTTP {response.status_code})")
            return False
        return bool(response.json().get("run_requested"))
    except Exception as exc:
        logger.debug(f"Trigger claim failed (non-fatal): {exc}")
        return False


def api_agent_deregister(CLI_config: CLIConfig, agent_id: str) -> None:
    """Remove an agent on clean shutdown. Best-effort; never raises.

    Without this the agent lingers until its TTL expires, which reads as "still
    running" for minutes after a deliberate stop.
    """
    try:
        url = f"{CLI_config.api_base_url}/depictio/api/v1/monitoring/agents/{agent_id}"
        get_http_client().delete(url, headers=generate_api_headers(CLI_config), timeout=10.0)
    except Exception as exc:
        logger.debug(f"Agent deregistration failed (non-fatal): {exc}")


def api_monitoring_ingestion_finish(
    CLI_config: CLIConfig,
    run_id: str,
    status: str = "success",
    steps: list[dict] | None = None,
    error: str | None = None,
    project_id: str | None = None,
    data_collections: list[dict] | None = None,
    timeout: float = 30.0,
) -> None:
    """Close a server-side ingestion-run record. Best-effort; never raises.

    ``timeout`` is shortened on error exits so an unreachable server cannot hold
    up a Ctrl-C or a failed run for long.
    """
    if not run_id:
        return
    try:
        url = f"{CLI_config.api_base_url}/depictio/api/v1/monitoring/ingestion/{run_id}/finish"
        payload = {
            "status": status,
            "steps": steps or [],
            "error": error,
            "project_id": project_id,
            "data_collections": data_collections or [],
        }
        headers = generate_api_headers(CLI_config)
        try:
            get_http_client().post(url, json=payload, headers=headers, timeout=timeout)
        except httpx.TransportError as exc:
            # A timeout is not retried: that would double the wait the short
            # ``timeout`` of an error exit is there to cap.
            if isinstance(exc, httpx.TimeoutException):
                raise
            # After a server error the server may drop the pooled keep-alive connection,
            # and this call is often the next one to use it: retried once on a
            # connection of its own, or the run stays recorded as running forever.
            logger.debug(f"Monitoring ingestion finish retried after: {exc}")
            httpx.post(url, json=payload, headers=headers, timeout=timeout)
    except Exception as exc:
        logger.debug(f"Monitoring ingestion finish failed (non-fatal): {exc}")


@validate_call
def api_delete_run(run_id: str, CLI_config: CLIConfig) -> httpx.Response:
    """
    Delete a run from the server using the run ID.

    Args:
        run_id (str): Run ID to delete.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info(f"Deleting run with ID: {run_id}")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/runs/delete/{run_id}"
    # Deleting by id is idempotent: a replay simply finds nothing left to delete.
    response = request_with_retry(
        "DELETE", url, headers=generate_api_headers(CLI_config), timeout=60.0, idempotent=True
    )
    return response


@validate_call
def api_get_run(run_id: str, CLI_config: CLIConfig) -> httpx.Response:
    """
    Get a run from the server using the run ID.

    Args:
        run_id (str): Run ID to retrieve.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info(f"Getting run with ID: {run_id}")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/runs/get/{run_id}"
    response = get_http_client().get(url, headers=generate_api_headers(CLI_config), timeout=60.0)
    return response


@validate_call
def api_delete_file(file_id: str, CLI_config: CLIConfig) -> httpx.Response:
    """
    Delete a file from the server using the file ID.

    Args:
        file_id (str): File ID to delete.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info(f"Deleting file with ID: {file_id}")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/files/delete/{file_id}"
    # Deleting by id is idempotent: a replay simply finds nothing left to delete.
    response = request_with_retry(
        "DELETE", url, headers=generate_api_headers(CLI_config), timeout=60.0, idempotent=True
    )
    return response


@validate_call
def api_upsert_deltatable(
    data_collection_id: str,
    delta_table_location: str,
    CLI_config: CLIConfig,
    update: bool = False,
    deltatable_size_bytes: int | None = None,
    delta_provenance: dict | None = None,
    async_mode: bool = False,
) -> httpx.Response:
    """
    Create or update a Delta Table on the server using a bulk upsert.

    Args:
        deltaTable (UpsertDeltaTableAggregated): Delta Table to send.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.
        deltatable_size_bytes (int, optional): Size of the deltatable in bytes to store in flexible_metadata.
        delta_provenance (dict, optional): Commit facts observed after the write —
            delta_version, delta_commit_timestamp, write_mode, row/file counts,
            run_tags, ingestion_run_id, trigger. Sent only when present, so an
            older server (which ignores unknown fields) and an older CLI (which
            sends none) both keep working.
        async_mode (bool): Ask the server to offload the expensive half of the
            upsert and answer with a ``job_id``. A request, not a guarantee —
            the server decides. A response without ``job_id`` means the work is
            already complete, which is also exactly what an older server
            returns, so no version negotiation is needed.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info("Uploading Delta Table to the server...")

    payload = {
        "data_collection_id": data_collection_id,
        "delta_table_location": delta_table_location,
        "update": update,
    }

    if async_mode:
        payload["async_mode"] = True

    # Add deltatable size to payload if provided
    if deltatable_size_bytes is not None:
        payload["deltatable_size_bytes"] = deltatable_size_bytes

    if delta_provenance:
        payload.update({k: v for k, v in delta_provenance.items() if v is not None})

    url = f"{CLI_config.api_base_url}/depictio/api/v1/deltatables/upsert"

    logger.debug(f"Payload: {payload}")

    try:
        # NOT idempotent. This endpoint *appends* an Aggregation and derives the
        # next version from aggregation[-1].aggregation_version + 1, so replaying
        # it creates a duplicate entry and a phantom version bump — and
        # aggregation_version salts the API's dataframe cache keys, so the damage
        # surfaces later as silently invalidated caches rather than as an error.
        # Only failures that provably never reached the server are retried.
        response = request_with_retry(
            "POST",
            url,
            json=payload,
            headers=generate_api_headers(CLI_config),
            timeout=300.0,  # 5 minutes timeout for large deltatable processing
            idempotent=False,
        )
        return response
    except httpx.TimeoutException as exc:
        # The caller reports the exception: said here what timed out, which httpx's own
        # "timed out" does not.
        raise httpx.TimeoutException(
            f"Deltatable upsert timed out after 300 seconds for data collection "
            f"{data_collection_id}"
        ) from exc


@validate_call
def api_get_deltatable_by_dc_id(dc_id: str, CLI_config: CLIConfig) -> httpx.Response:
    """
    Get Delta Table from the server using the data collection ID.

    Args:
        dc_id (str): Data collection ID to filter Delta Tables by.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info(f"Getting Delta Table for data collection ID: {dc_id}")

    response = get_http_client().get(
        f"{CLI_config.api_base_url}/depictio/api/v1/deltatables/get/{dc_id}",
        headers=generate_api_headers(CLI_config),
        timeout=60.0,  # cold-start safety net (httpx default of 5 s is too aggressive)
    )
    return response


@validate_call
def api_delete_deltatable(delta_table_id: str, CLI_config: CLIConfig) -> httpx.Response:
    """
    Delete a Delta Table from the server using the Delta Table ID.

    Args:
        delta_table_id (str): Delta Table ID to delete.
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.

    Returns:
        httpx.Response: The response from the server.
    """
    logger.info(f"Deleting Delta Table with ID: {delta_table_id}")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/deltatables/delete/{delta_table_id}"
    response = get_http_client().delete(url, headers=generate_api_headers(CLI_config), timeout=60.0)
    return response


@validate_call
def api_create_backup_enhanced(
    CLI_config: CLIConfig,
    include_s3_data: bool = False,
    s3_backup_prefix: str = "backup",
    dry_run: bool = False,
) -> dict:
    """
    Create an enhanced backup including optional S3 deltatable data.

    DEPRECATED: This function is deprecated. Use api_create_backup instead.

    Args:
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.
        include_s3_data (bool): Whether to include S3 deltatable files in backup.
        s3_backup_prefix (str): Prefix for S3 backup location.
        dry_run (bool): If True, simulate the backup without actually copying files.

    Returns:
        dict: Response containing backup status and metadata.
    """
    # Redirect to the unified api_create_backup function
    return api_create_backup(CLI_config, include_s3_data, s3_backup_prefix, dry_run)


def api_create_backup(
    CLI_config: CLIConfig,
    include_s3_data: bool = False,
    s3_backup_prefix: str = "backup",
    dry_run: bool = False,
) -> dict:
    """
    Create a backup of the MongoDB database via API with optional S3 data.

    Args:
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.
        include_s3_data (bool): Whether to include S3 deltatable files in backup.
        s3_backup_prefix (str): Prefix for S3 backup location.
        dry_run (bool): If True, simulate the backup without actually copying files.

    Returns:
        dict: Response containing backup status and metadata.
    """
    logger.info(f"Creating backup via API (S3: {include_s3_data}, dry_run: {dry_run})")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/backup/create"

    try:
        payload = {
            "include_s3_data": include_s3_data,
            "s3_backup_prefix": s3_backup_prefix,
            "dry_run": dry_run,
        }

        response = get_http_client().post(
            url,
            headers=generate_api_headers(CLI_config),
            json=payload,
            timeout=600.0,  # 10 minutes timeout for S3 operations
        )

        if response.status_code == 200:
            return response.json()
        else:
            logger.debug(f"Backup creation failed: {response.text}")
            return {
                "success": False,
                "message": f"API request failed with status {response.status_code}: {response.text}",
            }
    except httpx.TimeoutException:
        logger.debug("Backup creation timed out")
        return {
            "success": False,
            "message": "Request timed out. The backup operation may still be running on the server.",
        }
    except Exception as e:
        logger.debug(f"Backup creation failed: {e}")
        return {
            "success": False,
            "message": f"Request failed: {str(e)}",
        }


@validate_call
def api_list_backups(CLI_config: CLIConfig) -> dict:
    """
    List available backups on the server.

    Args:
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.

    Returns:
        dict: Response containing list of backups.
    """
    logger.info("Listing server-side backups")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/backup/list"

    try:
        response = get_http_client().get(
            url,
            headers=generate_api_headers(CLI_config),
            timeout=60.0,  # cold-start safety net (httpx default of 5 s is too aggressive)
        )

        if response.status_code == 200:
            return response.json()
        else:
            logger.debug(f"Failed to list backups: {response.text}")
            return {
                "success": False,
                "message": f"API request failed with status {response.status_code}: {response.text}",
            }
    except Exception as e:
        return {"success": False, "message": f"Failed to list backups: {str(e)}"}


@validate_call
def api_validate_backup(CLI_config: CLIConfig, backup_id: str) -> dict:
    """
    Validate a backup on the server.

    Args:
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.
        backup_id (str): ID of the backup to validate.

    Returns:
        dict: Response containing validation results.
    """
    logger.info(f"Validating backup: {backup_id}")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/backup/validate"
    payload = {"backup_id": backup_id}

    try:
        response = get_http_client().post(
            url,
            json=payload,
            headers=generate_api_headers(CLI_config),
            timeout=60.0,  # cold-start safety net (httpx default of 5 s is too aggressive)
        )
        logger.debug(f"Payload for backup validation: {payload}")
        logger.debug(f"Response status code: {response.status_code}")
        if response.status_code == 200:
            logger.debug(f"Response JSON: {response.json()}")

        if response.status_code == 200:
            return response.json()
        else:
            logger.debug(f"Backup validation failed: {response.text}")
            return {
                "success": False,
                "message": f"API request failed with status {response.status_code}: {response.text}",
            }
    except Exception as e:
        return {"success": False, "message": f"Backup validation failed: {str(e)}"}


@validate_call
def api_restore_backup(
    CLI_config: CLIConfig,
    backup_id: str,
    dry_run: bool = True,
    collections: list | None = None,
    allow_unverified: bool = False,
    skip_validation: bool = False,
) -> dict:
    """
    Restore from a backup on the server.

    Args:
        CLI_config (CLIConfig): Configuration object containing API base URL and credentials.
        backup_id (str): ID of the backup to restore from.
        dry_run (bool): If True, only simulate the restore without actually changing data.
        collections (list): List of collection names to restore. If None, restore all collections.
        allow_unverified (bool): Allow restoring a legacy backup without a checksum sidecar.
        skip_validation (bool): Skip the server-side Pydantic validation gate before restore.

    Returns:
        dict: Response containing restore operation results.
    """
    logger.info(f"Restoring from backup: {backup_id} (dry_run={dry_run})")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/backup/restore"
    payload = {"backup_id": backup_id, "dry_run": dry_run}
    if collections:
        payload["collections"] = collections
    # Only sent when set, so the CLI stays compatible with older servers that
    # reject unknown fields.
    if allow_unverified:
        payload["allow_unverified"] = True
    if skip_validation:
        payload["skip_validation"] = True

    try:
        response = get_http_client().post(
            url,
            json=payload,
            headers=generate_api_headers(CLI_config),
            timeout=600.0,  # 10 minutes timeout for restore operations
        )

        logger.debug(
            f"Restore API response: status={response.status_code}, body={response.text[:500]}"
        )

        if response.status_code == 200:
            result = response.json()
            logger.debug(f"Restore result: {result}")
            return result
        else:
            logger.debug(
                f"Backup restore failed: status={response.status_code}, response={response.text}"
            )
            return {
                "success": False,
                "message": f"API request failed with status {response.status_code}: {response.text}",
            }
    except httpx.TimeoutException:
        return {"success": False, "message": "Restore operation timed out"}
    except Exception as e:
        return {"success": False, "message": f"Backup restore failed: {str(e)}"}


@validate_call
def api_check_duplicate_multiqc_report(
    data_collection_id: str, original_file_path: str, CLI_config: "CLIConfig"
) -> dict | None:
    """
    Check if a MultiQC report already exists for the same data collection and file path.

    Args:
        data_collection_id: ID of the data collection
        original_file_path: Original local file path of the MultiQC report
        CLI_config: CLI configuration containing API URL and credentials

    Returns:
        Existing MultiQC report dict if found, None otherwise
    """
    logger.info(
        f"Checking for duplicate MultiQC report for DC {data_collection_id}, file {original_file_path}"
    )

    url = f"{CLI_config.api_base_url}/depictio/api/v1/multiqc/reports/check-duplicate"
    headers = generate_api_headers(CLI_config)

    try:
        response = get_http_client().get(
            url,
            params={
                "data_collection_id": data_collection_id,
                "original_file_path": original_file_path,
            },
            headers=headers,
            timeout=10.0,
        )

        if response.status_code == 200:
            data = response.json()
            if data.get("exists"):
                logger.info(f"Duplicate report found with ID: {data.get('report_id')}")
                return data.get("report")
            else:
                logger.info("No duplicate report found")
                return None
        else:
            logger.warning(
                f"Failed to check for duplicates: HTTP {response.status_code} - {response.text}"
            )
            return None

    except Exception as e:
        logger.warning(f"Error checking for duplicate report: {e}")
        return None


def api_get_multiqc_s3_locations(data_collection_id: str, CLI_config: "CLIConfig") -> list[str]:
    """Return every MultiQC report's S3 parquet location for a data collection.

    Authoritative full set (all reports, unpaginated), used by the offline
    figure prerender to decide whether this run is a fresh ingest (its local
    files reproduce the full aggregation) before building figures keyed over
    that set. Returns an empty list on any error — the caller then skips
    prerender rather than building against an incomplete set.
    """
    url = (
        f"{CLI_config.api_base_url}/depictio/api/v1/multiqc/prerender/"
        f"{data_collection_id}/s3-locations"
    )
    headers = generate_api_headers(CLI_config)
    try:
        response = get_http_client().get(url, headers=headers, timeout=30.0)
        if response.status_code == 200:
            return list(response.json().get("s3_locations", []))
        logger.warning(
            f"Failed to fetch MultiQC s3-locations: HTTP {response.status_code} - {response.text}"
        )
        return []
    except Exception as e:
        logger.warning(f"Error fetching MultiQC s3-locations: {e}")
        return []


def api_delete_multiqc_report(
    report_id: str, delete_s3_file: bool, CLI_config: "CLIConfig"
) -> httpx.Response | None:
    """
    Delete a MultiQC report from the server.

    Args:
        report_id: ID of the MultiQC report to delete
        delete_s3_file: Whether to also delete the S3 file
        CLI_config: CLI configuration containing API URL and credentials

    Returns:
        httpx.Response: API response, or None if request fails
    """
    logger.info(f"Deleting MultiQC report {report_id} from server (delete_s3={delete_s3_file})...")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/multiqc/reports/{report_id}"
    headers = generate_api_headers(CLI_config)

    try:
        response = get_http_client().delete(
            url,
            params={"delete_s3_file": delete_s3_file},
            headers=headers,
            timeout=30.0,
        )
        logger.debug(f"HTTP response received: {response.status_code}")
        return response
    except httpx.TimeoutException:
        logger.error("API request timed out after 30 seconds")
        return None
    except httpx.RequestError as e:
        logger.error(f"API request failed: {e}")
        return None
    except Exception as e:
        logger.error(f"Unexpected error during API call: {e}")
        return None


def api_create_multiqc_report(multiqc_report: dict, CLI_config: "CLIConfig"):
    """
    Create a MultiQC report on the server.

    Args:
        multiqc_report: MultiQC report data as dictionary
        CLI_config: CLI configuration containing API URL and credentials

    Returns:
        httpx.Response: API response
    """
    logger.info("Creating MultiQC report on server...")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/multiqc/reports"
    headers = generate_api_headers(CLI_config)

    # Not the headers: they carry the access token.
    logger.debug(f"POST URL: {url}")
    logger.debug(
        f"Payload keys: {list(multiqc_report.keys()) if isinstance(multiqc_report, dict) else 'not a dict'}"
    )

    try:
        response = get_http_client().post(
            url,
            json=multiqc_report,
            headers=headers,
            timeout=30.0,  # Add timeout
        )
        logger.debug(f"HTTP response received: {response.status_code}")
        return response
    except httpx.TimeoutException as exc:
        # The caller reports the exception: said here how long it waited.
        raise httpx.TimeoutException("the API did not answer within 30 seconds") from exc
    except httpx.RequestError as e:
        logger.debug(f"HTTP request failed: {e}")
        raise


def api_update_multiqc_report(report_id: str, multiqc_report: dict, CLI_config: "CLIConfig"):
    """
    Update an existing MultiQC report on the server.

    This function is primarily used during overwrite operations to update report
    metadata while preserving the report ID.

    Args:
        report_id: ID of the MultiQC report to update
        multiqc_report: Updated MultiQC report data as dictionary
        CLI_config: CLI configuration containing API URL and credentials

    Returns:
        httpx.Response: API response
    """
    logger.info(f"Updating MultiQC report {report_id} on server...")

    url = f"{CLI_config.api_base_url}/depictio/api/v1/multiqc/reports/{report_id}"
    headers = generate_api_headers(CLI_config)

    # Not the headers: they carry the access token.
    logger.debug(f"PUT URL: {url}")
    logger.debug(
        f"Payload keys: {list(multiqc_report.keys()) if isinstance(multiqc_report, dict) else 'not a dict'}"
    )

    try:
        response = get_http_client().put(
            url,
            json=multiqc_report,
            headers=headers,
            timeout=30.0,  # Add timeout
        )
        logger.debug(f"HTTP response received: {response.status_code}")
        return response
    except httpx.TimeoutException as exc:
        # The caller reports the exception: said here how long it waited.
        raise httpx.TimeoutException("the API did not answer within 30 seconds") from exc
    except httpx.RequestError as e:
        logger.debug(f"HTTP request failed: {e}")
        raise


def _post_migrate_endpoint(
    CLI_config: CLIConfig,
    url: str,
    payload: dict,
    operation: str,
) -> dict:
    """Shared helper for migrate POST endpoints with consistent error handling."""
    try:
        response = get_http_client().post(
            url,
            json=payload,
            headers=generate_api_headers(CLI_config),
            timeout=600.0,
        )
        if response.status_code == 200:
            return response.json()
        else:
            logger.debug(f"{operation} failed: {response.text}")
            return {
                "success": False,
                "message": f"API request failed with status {response.status_code}: {response.text}",
            }
    except httpx.TimeoutException:
        return {"success": False, "message": f"{operation} request timed out"}
    except Exception as e:
        return {"success": False, "message": f"{operation} failed: {str(e)}"}


def api_export_project(
    CLI_config: CLIConfig,
    project_name: str | None = None,
    project_id: str | None = None,
    mode: str = "all",
    target_s3_config: dict | None = None,
    dry_run: bool = False,
) -> dict:
    """Export a project bundle from the source instance (returns parsed ZIP content)."""
    url = f"{CLI_config.api_base_url}/depictio/api/v1/migrate/export-project"
    payload: dict = {"mode": mode, "dry_run": dry_run}
    if project_name:
        payload["project_name"] = project_name
    if project_id:
        payload["project_id"] = project_id
    if target_s3_config:
        payload["target_s3_config"] = target_s3_config

    try:
        response = get_http_client().post(
            url,
            json=payload,
            headers=generate_api_headers(CLI_config),
            timeout=600.0,
        )
        if response.status_code != 200:
            logger.debug(f"Export failed: {response.text}")
            return {
                "success": False,
                "message": f"API request failed with status {response.status_code}: {response.text}",
            }

        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            result: dict = {
                "data": json.loads(zf.read("bundle.json")),
                "migrate_metadata": json.loads(zf.read("migrate_metadata.json")),
            }
            if "s3_metadata.json" in zf.namelist():
                result["s3_migrate_metadata"] = json.loads(zf.read("s3_metadata.json"))
        return result
    except httpx.TimeoutException:
        return {"success": False, "message": "Export request timed out"}
    except Exception as e:
        return {"success": False, "message": f"Export failed: {str(e)}"}


def api_import_project(
    CLI_config: CLIConfig,
    bundle: dict,
    owner_user_id: str | None = None,
    dry_run: bool = False,
    overwrite: bool = False,
) -> dict:
    """Import a project bundle into the target instance (non-destructive upsert)."""
    url = f"{CLI_config.api_base_url}/depictio/api/v1/migrate/import-project"
    payload: dict = {"bundle": bundle, "dry_run": dry_run, "overwrite": overwrite}
    if owner_user_id:
        payload["owner_user_id"] = owner_user_id
    return _post_migrate_endpoint(CLI_config, url, payload, "Import")


def parse_sse(lines) -> list[tuple[str, dict]]:
    """``event:``/``data:`` frames of an AI stream, as ``(type, data)`` pairs."""
    import json

    events: list[tuple[str, dict]] = []
    kind = "message"
    for raw in lines:
        line = raw.decode() if isinstance(raw, bytes) else raw
        if line.startswith("event:"):
            kind = line[len("event:") :].strip()
        elif line.startswith("data:"):
            try:
                data = json.loads(line[len("data:") :].strip() or "{}")
            except ValueError:
                data = {"raw": line}
            events.append((kind, data if isinstance(data, dict) else {"value": data}))
            kind = "message"
    return events


def api_generate_ai_dashboard(
    CLI_config: CLIConfig, project_id: str, prompt: str = "", **fields: Any
) -> dict:
    """Ask the server's AI to draft a dashboard for ``project_id``.

    ``fields`` are the other fields of the request (``title``,
    ``data_collection_ids``, ``parent_dashboard_id``, ``tab_icon``...); None
    values are left out. Returns ``{dashboard_id, title, warnings}``. Raises
    ``RuntimeError`` with the server's reason when generation is off, refused
    or fails.
    """
    body = {"project_id": project_id, "prompt": prompt}
    body.update({k: v for k, v in fields.items() if v is not None})
    with get_http_client().stream(
        "POST",
        f"{CLI_config.api_base_url}/depictio/api/v1/ai/generate-dashboard",
        headers=generate_api_headers(CLI_config),
        json=body,
        timeout=600.0,
    ) as response:
        if response.status_code == 404:
            raise RuntimeError(
                "AI generation is not enabled on this server "
                "(DEPICTIO_AI_ENABLED and DEPICTIO_AI_GENERATE_DASHBOARD_ENABLED)."
            )
        if response.status_code != 200:
            response.read()
            raise RuntimeError(f"AI generation failed ({response.status_code}): {response.text}")
        events = parse_sse(response.iter_lines())
    errors = [d.get("detail") or d.get("message") or str(d) for t, d in events if t == "error"]
    dashboards = [d for t, d in events if t == "dashboard" and d.get("dashboard_id")]
    if not dashboards:
        raise RuntimeError("; ".join(errors) or "AI generation ended without a dashboard.")
    warnings = [w for t, d in events if t == "warning" for w in [d.get("message") or str(d)]]
    final = dashboards[-1]
    warnings += [str(w) for w in final.get("warnings") or [] if str(w) not in warnings]
    return {
        "dashboard_id": final["dashboard_id"],
        "title": final.get("title") or "",
        "warnings": warnings,
    }


def _refresh_fiche_questions(trace: Any, dashboard_yaml: str) -> bool:
    """Set each fiche's ``question`` to its tab's subtitle as the filled dashboard has it.

    The fill rewrites ``tab.<slug>.subtitle``; a fiche written before it still holds the
    skeleton's question. Returns whether any fiche changed.
    """
    import yaml as _yaml

    try:
        dashboard = _yaml.safe_load(dashboard_yaml) or {}
    except _yaml.YAMLError:
        return False
    documents = [dashboard.get("main_dashboard"), *(dashboard.get("tabs") or [])]
    questions = {
        str(d.get("title")): str(d.get("subtitle"))
        for d in documents
        if isinstance(d, dict) and d.get("title") and d.get("subtitle")
    }
    changed = False
    for fiche in trace.fiches:
        question = questions.get(fiche.tab)
        if question and fiche.question != question:
            fiche.question = question
            changed = True
    return changed


def _merge_fill_step(
    root: Path,
    step: dict | None,
    dashboard_yaml: str | None = None,
    dashboard_path: Path | None = None,
) -> None:
    """Put the server's fill step into the template's ``run_trace.yaml``, in its place.

    A template update fills only its new slots: its fill step replaces the
    previous one. An older server sends no step and the trace is left as is.
    ``dashboard_yaml``: the filled dashboard; the fiches' questions follow its tab subtitles.
    ``dashboard_path``: where it is written; its tiles' fiches are stamped again, so a
    text the fill wrote reads as written by its model, not placed by a rule.
    """
    from depictio.models.models.run_trace import RunTrace, StepRecord

    path = root / "run_trace.yaml"
    if not step and not (dashboard_yaml and path.exists()):
        return
    trace = RunTrace.from_yaml(path.read_text()) if path.exists() else RunTrace()
    changed = False
    if step:
        trace.steps = [s for s in trace.steps if s.step != "fill"]
        trace.add_step(StepRecord.model_validate(step))
        changed = True
    if dashboard_yaml:
        changed = _refresh_fiche_questions(trace, dashboard_yaml) or changed
    if not changed:
        return
    from depictio.cli.cli.utils import compose_trace

    compose_trace.assign_decided(trace.fiches, trace.steps)
    path.write_text(trace.to_yaml())
    if step and dashboard_yaml and dashboard_path is not None and trace.fiches:
        import yaml as _yaml

        from depictio.cli.cli.utils.compose import _dump

        try:
            dashboard = _yaml.safe_load(dashboard_yaml) or {}
        except _yaml.YAMLError:
            return
        documents = [
            d
            for d in [dashboard.get("main_dashboard"), *(dashboard.get("tabs") or [])]
            if isinstance(d, dict)
        ]
        compose_trace.attach_fiches(documents, trace.fiches)
        dashboard_path.write_text(_dump(dashboard))


def api_design_figures(CLI_config: CLIConfig, request: dict) -> dict | None:
    """Ask the server's agents to propose figures for the tabs of a composed run.

    ``request`` is the composer's brief (``compose_design.build_request``); the answer
    is ``{"tabs": [{tab, proposals, rejected, preferred}], "trace_step": ...}``. Raises
    ``RuntimeError`` with the server's reason when the feature is off or the call fails;
    the composer then keeps the catalog's figures. None when the body is not an object.
    """
    response = get_http_client().post(
        f"{CLI_config.api_base_url}/depictio/api/v1/ai/design-figures",
        headers=generate_api_headers(CLI_config),
        json=request,
        timeout=600.0,
    )
    if response.status_code == 404:
        raise RuntimeError(
            "AI figure design is not enabled on this server "
            "(DEPICTIO_AI_ENABLED and DEPICTIO_AI_GENERATE_DASHBOARD_ENABLED)."
        )
    if response.status_code != 200:
        raise RuntimeError(f"AI figure design failed ({response.status_code}): {response.text}")
    body = response.json()
    return body if isinstance(body, dict) else None


def api_plan_tabs(CLI_config: CLIConfig, request: dict) -> dict | None:
    """Ask the server's agents to plan a composed run's tabs by question.

    ``request`` is a ``TabPlanRequest`` (``compose_tabs.plan_request``); the answer a
    ``TabPlanResponse``. Raises ``RuntimeError`` with the server's reason when the
    feature is off or the call fails; the composer then keeps the stage layout.
    """
    response = get_http_client().post(
        f"{CLI_config.api_base_url}/depictio/api/v1/ai/plan-tabs",
        headers=generate_api_headers(CLI_config),
        json=request,
        timeout=300.0,
    )
    if response.status_code == 404:
        raise RuntimeError(
            "AI tab planning is not enabled on this server "
            "(DEPICTIO_AI_ENABLED and DEPICTIO_AI_GENERATE_DASHBOARD_ENABLED)."
        )
    if response.status_code != 200:
        raise RuntimeError(f"AI tab planning failed ({response.status_code}): {response.text}")
    body = response.json()
    return body if isinstance(body, dict) else None


def api_author_template(
    CLI_config: CLIConfig,
    template_dir: str | Path,
    *,
    only: list[str] | None = None,
    prompt: str = "",
) -> dict:
    """Fill a composed template's slots with the server's AI, in place.

    Reads the template's dashboard YAML and its ``slots.yaml``, sends them to
    ``POST /ai/author-template``, writes the filled dashboard back and appends
    the decisions to ``decisions.yaml``. Returns ``{filled, kept, cost_usd,
    lint_errors, decisions}``. Raises ``RuntimeError`` with the server's
    reason when the AI is off or refuses; the template on disk is then left
    as it was.
    """
    import yaml as _yaml

    from depictio.models.models.decisions import Decision, DecisionLog

    root = Path(template_dir)
    meta = _yaml.safe_load((root / "template.yaml").read_text()) or {}
    dashboards = (meta.get("template") or {}).get("dashboards") or []
    if not dashboards:
        raise RuntimeError(f"{root} lists no dashboard to fill")
    dashboard_path = root / str(dashboards[0])
    slots_path = root / "slots.yaml"
    if not slots_path.exists():
        raise RuntimeError(f"{root} has no slots.yaml: compose it again with this version")
    response = get_http_client().post(
        f"{CLI_config.api_base_url}/depictio/api/v1/ai/author-template",
        headers=generate_api_headers(CLI_config),
        json={
            "dashboard_yaml": dashboard_path.read_text(),
            "slots_yaml": slots_path.read_text(),
            "only": list(only or []),
            "prompt": prompt,
        },
        timeout=900.0,
    )
    if response.status_code == 404:
        raise RuntimeError(
            "AI generation is not enabled on this server "
            "(DEPICTIO_AI_ENABLED and DEPICTIO_AI_GENERATE_DASHBOARD_ENABLED)."
        )
    if response.status_code != 200:
        raise RuntimeError(f"AI authoring failed ({response.status_code}): {response.text}")
    body = response.json()
    dashboard_path.write_text(body["dashboard_yaml"])
    decisions_path = root / "decisions.yaml"
    log = (
        DecisionLog.from_yaml(decisions_path.read_text())
        if decisions_path.exists()
        else DecisionLog()
    )
    # The composer's placeholder decisions for the slots this run answered go.
    answered = {d.get("subject") for d in body.get("decisions") or []}
    log.decisions = [d for d in log.decisions if not (d.step == "slot" and d.subject in answered)]
    log.decisions.extend(Decision.model_validate(d) for d in body.get("decisions") or [])
    decisions_path.write_text(log.to_yaml())
    _merge_fill_step(root, body.get("trace_step"), body["dashboard_yaml"], dashboard_path)
    return {
        "filled": body.get("filled", 0),
        "kept": body.get("kept", 0),
        "cost_usd": body.get("cost_usd"),
        "lint_errors": body.get("lint_errors") or [],
        "decisions": log,
    }
