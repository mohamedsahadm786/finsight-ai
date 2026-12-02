"""
PDF object storage.

- Local dev: MinIO (MINIO_ENDPOINT / MINIO_* settings), unchanged.
- AWS: when S3_BUCKET is set, real Amazon S3 is used with the EC2
  instance role, so no access keys live in the app or in .env.
"""

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from backend.app.config import get_settings

settings = get_settings()

_client = None


def using_aws_s3() -> bool:
    return bool(settings.S3_BUCKET)


def bucket_name() -> str:
    return settings.S3_BUCKET or settings.MINIO_BUCKET


def get_s3_client():
    """Return a cached boto3 S3 client for Amazon S3 or MinIO."""
    global _client
    if _client is not None:
        return _client
    if using_aws_s3():
        kwargs = {
            "region_name": settings.AWS_REGION,
            "config": Config(signature_version="s3v4", retries={"max_attempts": 5, "mode": "standard"}),
        }
        if settings.S3_ENDPOINT_URL:
            kwargs["endpoint_url"] = settings.S3_ENDPOINT_URL
        _client = boto3.client("s3", **kwargs)
    else:
        _client = boto3.client(
            "s3",
            endpoint_url=f"http://{settings.MINIO_ENDPOINT}",
            aws_access_key_id=settings.MINIO_ACCESS_KEY,
            aws_secret_access_key=settings.MINIO_SECRET_KEY,
            region_name="us-east-1",
        )
    return _client


def ensure_bucket_exists() -> None:
    """Check the bucket on startup.

    MinIO: creates the bucket if missing. Amazon S3: the deploy script
    creates the bucket, so this only verifies access.
    """
    client = get_s3_client()
    try:
        client.head_bucket(Bucket=bucket_name())
    except ClientError:
        if using_aws_s3():
            raise
        client.create_bucket(Bucket=bucket_name())


def upload_file(file_bytes: bytes, object_key: str, content_type: str = "application/pdf") -> str:
    """Upload a file and return the object key."""
    client = get_s3_client()
    client.put_object(
        Bucket=bucket_name(),
        Key=object_key,
        Body=file_bytes,
        ContentType=content_type,
    )
    return object_key


def download_file(object_key: str) -> bytes:
    """Download a file and return its bytes."""
    client = get_s3_client()
    response = client.get_object(
        Bucket=bucket_name(),
        Key=object_key,
    )
    return response["Body"].read()


def delete_file(object_key: str) -> None:
    """Delete a file."""
    client = get_s3_client()
    client.delete_object(
        Bucket=bucket_name(),
        Key=object_key,
    )
