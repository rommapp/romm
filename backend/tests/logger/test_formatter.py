from logger.formatter import redact_sensitive


def test_redacts_a_token_query_parameter() -> None:
    assert (
        redact_sensitive(
            "Reset link: https://romm.example/reset-password?token=abc.def"
        )
        == "Reset link: https://romm.example/reset-password?token=***"
    )


def test_keeps_other_query_parameters() -> None:
    assert redact_sensitive("/api/roms?platform_id=3&limit=10") == (
        "/api/roms?platform_id=3&limit=10"
    )
