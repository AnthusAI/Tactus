"""Read provider API keys from AWS Secrets Manager at run time.

Set TACTUS_MODEL_KEY_SECRET_ID to a secret whose plain-text value is the OpenAI API key, and
TACTUS_TYPESAFE_KEY_SECRET_ID to one whose value is the Typesafe API key that `Decision` blocks
with provider "typesafe" use. Each key is read once per cold start and placed in its usual
environment variable, so it never appears in the function configuration or in a deployment
template. A key that is already present is left alone.
"""

from typing import Callable, MutableMapping

MODEL_KEY_SECRET_ENVIRONMENT_VARIABLE = "TACTUS_MODEL_KEY_SECRET_ID"
MODEL_KEY_ENVIRONMENT_VARIABLE = "OPENAI_API_KEY"
TYPESAFE_KEY_SECRET_ENVIRONMENT_VARIABLE = "TACTUS_TYPESAFE_KEY_SECRET_ID"
TYPESAFE_KEY_ENVIRONMENT_VARIABLE = "TYPESAFE_API_KEY"

KEY_VARIABLE_FILLED_FROM_EACH_SECRET_VARIABLE = {
    MODEL_KEY_SECRET_ENVIRONMENT_VARIABLE: MODEL_KEY_ENVIRONMENT_VARIABLE,
    TYPESAFE_KEY_SECRET_ENVIRONMENT_VARIABLE: TYPESAFE_KEY_ENVIRONMENT_VARIABLE,
}


def read_secret_string(secret_id: str) -> str:
    import boto3

    return boto3.client("secretsmanager").get_secret_value(SecretId=secret_id)["SecretString"]


def load_model_key_from_secret_when_configured(
    environment: MutableMapping[str, str],
    secret_reader: Callable[[str], str] = read_secret_string,
) -> None:
    for (
        secret_variable,
        key_variable,
    ) in KEY_VARIABLE_FILLED_FROM_EACH_SECRET_VARIABLE.items():
        secret_id = environment.get(secret_variable)
        if secret_id and not environment.get(key_variable):
            environment[key_variable] = secret_reader(secret_id)
