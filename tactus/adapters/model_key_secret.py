"""Read the model API key from AWS Secrets Manager at run time.

Set TACTUS_MODEL_KEY_SECRET_ID to a secret whose plain-text value is the OpenAI API key. The key
is read once per cold start and placed in OPENAI_API_KEY, so it never appears in the function
configuration or in a deployment template. A key that is already present is left alone.
"""

from typing import Callable, MutableMapping

MODEL_KEY_SECRET_ENVIRONMENT_VARIABLE = "TACTUS_MODEL_KEY_SECRET_ID"
MODEL_KEY_ENVIRONMENT_VARIABLE = "OPENAI_API_KEY"


def read_secret_string(secret_id: str) -> str:
    import boto3

    return boto3.client("secretsmanager").get_secret_value(SecretId=secret_id)["SecretString"]


def load_model_key_from_secret_when_configured(
    environment: MutableMapping[str, str],
    secret_reader: Callable[[str], str] = read_secret_string,
) -> None:
    secret_id = environment.get(MODEL_KEY_SECRET_ENVIRONMENT_VARIABLE)
    if secret_id and not environment.get(MODEL_KEY_ENVIRONMENT_VARIABLE):
        environment[MODEL_KEY_ENVIRONMENT_VARIABLE] = secret_reader(secret_id)
