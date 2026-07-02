from waloader_sdk import SDK_VERSION


def test_sdk_contract_version_is_explicit() -> None:
    assert SDK_VERSION == "0.1"
