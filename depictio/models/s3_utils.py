from abc import ABC
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

import boto3
from botocore.exceptions import ClientError, NoCredentialsError, PartialCredentialsError
from pydantic import validate_call

from depictio.api.v1.configs.settings_models import S3DepictioCLIConfig
from depictio.models.config import DEPICTIO_CONTEXT
from depictio.models.logging import logger
from depictio.models.models.s3 import PolarsStorageOptions

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_DELETE_BATCH = 1000  # DeleteObjects' per-request limit


def delete_keys(s3_client: "S3Client", bucket: str, keys: Iterable[str]) -> list[Any]:
    """Delete ``keys`` from ``bucket``; return the per-key errors a bulk delete reported.

    Uses ``DeleteObjects`` in batches of 1000. A store without it (Google Cloud
    Storage's XML API) makes the first batch fail; every key is then deleted one by
    one. Any other error fails the single deletes too, so it still raises.
    """
    keys = list(keys)
    errors: list[Any] = []
    bulk = True
    for i in range(0, len(keys), _DELETE_BATCH):
        batch = keys[i : i + _DELETE_BATCH]
        if bulk:
            try:
                response = s3_client.delete_objects(
                    Bucket=bucket, Delete={"Objects": [{"Key": k} for k in batch]}
                )
                errors.extend(response.get("Errors") or [])
                continue
            except ClientError as e:
                logger.info(
                    f"DeleteObjects failed ({e.response.get('Error', {}).get('Code')}); "
                    "deleting one object at a time"
                )
                bulk = False
        for key in batch:
            s3_client.delete_object(Bucket=bucket, Key=key)
    return errors


class S3ProviderBase(ABC):
    def __init__(self, config: S3DepictioCLIConfig):
        self.config = config
        self.bucket_name = config.bucket
        self.endpoint_url = config.endpoint_url
        self.service_name = config.service_name
        # Use the computed accessors, not the raw fields: ``root_password`` is a
        # ``SecretStr`` and must be unwrapped before boto3 — passing the raw
        # field makes boto3 sign with the literal "**********" masking string
        # (SignatureDoesNotMatch at boot).
        self.access_key = config.aws_access_key_id
        self.secret_key = config.aws_secret_access_key
        self.s3_client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=self.access_key,
            aws_secret_access_key=self.secret_key,
        )

    def check_s3_accessibility(self) -> bool:
        """
        Check only S3 storage accessibility without checking specific bucket.

        Returns:
            bool: True if S3 is accessible, False otherwise
        """
        try:
            self.s3_client.list_buckets()
            logger.info("S3 storage is accessible.")
            return True
        except (NoCredentialsError, PartialCredentialsError):
            logger.error("Invalid credentials for S3.")
            return False
        except ClientError as e:
            # Gateways that scope keys to one bucket refuse ListBuckets while reads
            # and writes work: the outcome is "unknown", the bucket check decides.
            if e.response.get("Error", {}).get("Code") in ("AccessDenied", "403", "Forbidden"):
                logger.warning(
                    "ListBuckets denied; endpoint reachability unknown, checking bucket."
                )
                return True
            logger.error(f"Error accessing S3: {e}")
            return False
        except Exception as e:
            logger.error(f"Error accessing S3: {e}")
            return False

    def check_bucket_accessibility(self) -> bool:
        """
        Check if the specific bucket is accessible.

        Returns:
            bool: True if bucket exists and is accessible, False otherwise
        """
        try:
            self.s3_client.head_bucket(Bucket=self.bucket_name)
            logger.info(f"Bucket '{self.bucket_name}' is accessible.")
            return True
        except ClientError as e:
            error_code = e.response["Error"]["Code"]
            if error_code == "404":
                logger.error(f"Bucket '{self.bucket_name}' does not exist.")
            else:
                logger.error(
                    f"Bucket '{self.bucket_name}' is not accessible: {e.response['Error']['Message']}"
                )
            return False

    def check_write_policy(self) -> bool:
        """
        Check if write operations are possible in the bucket.

        Returns:
            bool: True if write is possible, False otherwise
        """
        try:
            test_key = ".depictio/write_test"
            self.s3_client.put_object(Bucket=self.bucket_name, Key=test_key, Body="test")
            self.s3_client.delete_object(Bucket=self.bucket_name, Key=test_key)
            logger.info("Write policy is correctly configured.")
            return True
        except ClientError as e:
            logger.error(f"Write policy check failed: {e.response['Error']['Message']}")
            return False

    def suggest_adjustments(self, checks: list[str] | None = None) -> None:
        """
        Perform specified S3 checks and suggest adjustments.

        Args:
            checks: Optional list of checks to perform.
                    Options: ['s3', 'bucket', 'write']
        """
        if checks is None:
            checks = ["s3", "bucket", "write"]

        suggestions = []

        if "s3" in checks and not self.check_s3_accessibility():
            suggestions.append("Verify the endpoint URL, access key, and secret key.")

        if "bucket" in checks and not self.check_bucket_accessibility():
            suggestions.append(f"Ensure the bucket '{self.bucket_name}' exists and is accessible.")

        if "write" in checks and not self.check_write_policy():
            suggestions.append("Adjust bucket policies to allow write access for this client.")

        if suggestions:
            logger.error("Suggested Adjustments:")
            for suggestion in suggestions:
                logger.error(f"- {suggestion}")
            raise Exception("S3 storage is not correctly configured.")
        else:
            logger.info("No adjustments needed.")


class S3Manager(S3ProviderBase):
    """Generic S3 checker (boto3). Works against the bundled SeaweedFS, AWS, NetApp,
    MinIO, …"""

    def __init__(self, config: S3DepictioCLIConfig):
        logger.info("Initializing S3 manager...")
        logger.info(f"DEPICTIO_CONTEXT: {DEPICTIO_CONTEXT}")
        logger.info(f"Initializing S3 manager with bucket '{config.bucket}'")
        super().__init__(config)


# Legacy name, kept for import compatibility.
MinIOManager = S3Manager


@validate_call
def S3_storage_checks(s3_config: S3DepictioCLIConfig, checks: list[str] | None = None):
    """
    Flexible S3 storage checks.

    Args:
        s3_config: S3 configuration
        checks: Optional list of checks to perform.
                Options: ['s3', 'bucket', 'write']
    """
    logger.info("Checking S3 accessibility...")
    logger.debug(f"S3 config: {s3_config}")
    # Looked up by name at call time so tests can patch ``S3Manager``.
    s3_manager = S3Manager(s3_config)
    logger.info("S3 manager initialized.")
    s3_manager.suggest_adjustments(checks)


@validate_call
def turn_S3_config_into_polars_storage_options(
    s3_config: S3DepictioCLIConfig,
) -> PolarsStorageOptions:
    """
    Convert S3 configuration into storage options for the client.
    """
    # return PolarsStorageOptions(
    #     endpoint_url=s3_config.endpoint_url,
    #     aws_access_key_id=s3_config.root_user,
    #     aws_secret_access_key=s3_config.root_password,
    # )
    return PolarsStorageOptions.from_s3_config(s3_config)
