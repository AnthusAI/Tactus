from tactus.adapters.model_key_secret import load_model_key_from_secret_when_configured

SECRET_VALUES = {"desk/openai": "openai-key-value", "desk/typesafe": "typesafe-key-value"}


def test_each_configured_secret_fills_its_own_provider_key():
    environment = {
        "TACTUS_MODEL_KEY_SECRET_ID": "desk/openai",
        "TACTUS_TYPESAFE_KEY_SECRET_ID": "desk/typesafe",
    }

    load_model_key_from_secret_when_configured(environment, SECRET_VALUES.__getitem__)

    assert environment["OPENAI_API_KEY"] == "openai-key-value"
    assert environment["TYPESAFE_API_KEY"] == "typesafe-key-value"


def test_a_typesafe_secret_alone_does_not_ask_for_an_openai_secret():
    secrets_read = []

    def read_and_record(secret_id):
        secrets_read.append(secret_id)
        return SECRET_VALUES[secret_id]

    environment = {"TACTUS_TYPESAFE_KEY_SECRET_ID": "desk/typesafe"}

    load_model_key_from_secret_when_configured(environment, read_and_record)

    assert secrets_read == ["desk/typesafe"]
    assert "OPENAI_API_KEY" not in environment


def test_a_key_already_present_is_left_alone():
    environment = {
        "TACTUS_TYPESAFE_KEY_SECRET_ID": "desk/typesafe",
        "TYPESAFE_API_KEY": "set-by-the-operator",
    }

    load_model_key_from_secret_when_configured(environment, SECRET_VALUES.__getitem__)

    assert environment["TYPESAFE_API_KEY"] == "set-by-the-operator"
