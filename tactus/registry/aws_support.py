"""Lazy access to the optional AWS SDK so Tactus works without boto3 installed."""

from __future__ import annotations

from typing import Any

AWS_EXTRA_INSTALL_HINT = "AWS features require boto3. Install it with: pip install 'tactus[aws]'"


def import_boto3_or_explain_how_to_install() -> Any:
    try:
        import boto3
    except ImportError as import_error:
        raise ImportError(AWS_EXTRA_INSTALL_HINT) from import_error
    return boto3


def import_client_error_class_or_explain_how_to_install() -> type:
    try:
        from botocore.exceptions import ClientError
    except ImportError as import_error:
        raise ImportError(AWS_EXTRA_INSTALL_HINT) from import_error
    return ClientError
