"""The S3 pre-check must not fail when ListBuckets is denied (#1543 point 1)."""

from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

from depictio.api.v1.configs.settings_models import S3DepictioCLIConfig
from depictio.models.s3_utils import S3ProviderBase


def _denied(op):
    return ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, op)  # type: ignore[arg-type]


def test_precheck_passes_when_list_buckets_denied_and_head_bucket_allowed():
    client = MagicMock()
    client.list_buckets.side_effect = _denied("ListBuckets")
    client.head_bucket.return_value = {}
    client.put_object.return_value = {}
    client.delete_object.return_value = {}
    with patch("depictio.models.s3_utils.boto3.client", return_value=client):
        provider = S3ProviderBase(S3DepictioCLIConfig())
        assert provider.check_s3_accessibility() is True
        provider.suggest_adjustments()  # must not raise
    client.head_bucket.assert_called()
