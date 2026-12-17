import os

import yaml
from fastapi import HTTPException
from pydantic import validate_call

from depictio.api.v1.configs.config import settings
from depictio.api.v1.configs.logging_init import logger
from depictio.models.models.base import PyObjectId
from depictio.models.models.cli import CLIConfig, UserBaseCLIConfig
from depictio.models.models.users import TokenBeanie, UserBeanie
from depictio.models.storage import cli_storage_fields
from depictio.models.utils import make_json_serializable

#: S3 settings only the server reads. ``S3DepictioCLIConfig`` is shared by the
#: server settings and the CLI, so a setting added for the server lands in every
#: CLI.yaml unless it is listed here, and a CLI released before that setting
#: rejects the whole file: a 1.21 CLI fails on ``s3_storage.browser_access``
#: ("Extra inputs are not permitted") against a newer server.
SERVER_ONLY_S3_FIELDS: frozenset[str] = frozenset({"browser_access"})


def cli_config_to_payload(cli_config: CLIConfig) -> dict:
    """Serialize a CLIConfig for delivery to the CLI/agent.

    ``s3_storage.root_password`` is a ``SecretStr`` since the secrets-hardening
    pass, so every standard serialization path (``model_dump(mode="json")``,
    ``make_json_serializable``, FastAPI ``response_model``) emits the masked
    ``'**********'`` — which silently breaks the CLI's direct-to-S3 Delta
    writes. This helper is the single DELIBERATE disclosure point: the agent
    config is requested by an authenticated user and must carry the real
    secret to be usable.

    Server-only S3 settings (``SERVER_ONLY_S3_FIELDS``) are left out, so a CLI
    older than the server can still load the file.
    """
    payload = cli_config.model_dump(mode="json", exclude={"s3_storage": set(SERVER_ONLY_S3_FIELDS)})
    # aws_secret_access_key is the single accessor that unwraps the SecretStr.
    payload["s3_storage"]["root_password"] = cli_config.s3_storage.aws_secret_access_key
    return payload


@validate_call(validate_return=True)
async def _generate_agent_config(user: UserBeanie, token: TokenBeanie) -> CLIConfig:
    """
    Generate an agent configuration for a user with the given token.

    Args:
        user: The UserBeanie object
        token: The TokenBeanie object containing token information

    Returns:
        A CLIConfigBeanie object with the agent configuration

    Raises:
        HTTPException: If user ID is not set
    """
    logger.info(f"Generating agent config for user: {user.email}")

    # Ensure user ID exists
    if user.id is None:
        raise HTTPException(status_code=500, detail="User ID is not set")

    # Create the user CLI config
    user_cli_config = UserBaseCLIConfig(
        id=PyObjectId(str(user.id)),
        email=user.email,
        is_admin=user.is_admin,
        token=token,
    )

    # Create the complete CLI config
    cli_config = CLIConfig(
        user=user_cli_config,
        api_base_url=settings.fastapi.external_url,  # Always use external URL for CLI
        s3_storage=settings.s3,
        **cli_storage_fields(settings),
    )

    logger.debug(f"Generated CLI config for user: {user.email}")
    return cli_config


async def export_agent_config(cli_config: CLIConfig, email: str, wipe: bool = False) -> str:
    """
    Export the agent configuration to a YAML file.

    Args:
        cli_config: The CLIConfigBeanie object to export
        email: User email for filename generation
        wipe: Whether to overwrite existing config files

    Returns:
        Path to the generated config file
    """
    # Make the config serializable — via the payload helper so the S3 secret
    # lands unmasked in the exported YAML (the CLI needs it for Delta writes).
    serializable_config = make_json_serializable(cli_config_to_payload(cli_config))
    serializable_config["api_base_url"] = str(cli_config.api_base_url)

    # Convert to YAML
    agent_config_yaml = yaml.dump(serializable_config, default_flow_style=False)

    # Create username-based filename
    username = email.split("@")[0]
    config_filename = f"{username}_config.yaml"

    # Check if the file already exists
    config_dir = settings.auth.cli_config_dir
    config_path = f"{config_dir}/{config_filename}"
    os.makedirs(config_dir, exist_ok=True)

    logger.debug(f"Creating config directory: {config_dir}")
    logger.debug(f"Wipe flag is set to: {wipe}")

    # Check if file exists and respect the wipe flag
    if os.path.exists(config_path) and not wipe:
        logger.warning(f"Config file {config_path} already exists. Use wipe=True to overwrite.")
    else:
        if os.path.exists(config_path):
            logger.warning(f"Config file {config_path} already exists. Overwriting.")
        else:
            logger.debug(f"Creating new config file: {config_path}")

        # Write the config file
        with open(config_path, "w") as f:
            f.write(agent_config_yaml)

        logger.debug(f"Agent config for {email} exported to {config_path}")

    return config_path
