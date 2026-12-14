import importlib

from vigie.errors import SafeMessageError, failure_reason, is_safe_error_name, safe_error_names

# Les exceptions dont le message est affichable : liste de référence avant la classe de base.
EXPECTED = {
    "MailboxError",
    "NotifyError",
    "StateSyncError",
    "MissingSettingsError",
    "EmbedderError",
    "JudgeUnavailable",
    "JudgeError",
    "ProfileError",
    "DecisionsError",
    "RelevanceError",
}


def test_safe_message_errors_are_exactly_the_historical_list() -> None:
    for module in (
        "vigie.radar.sources.email_alerts.mailbox",
        "vigie.radar.notify",
        "vigie.radar.state",
        "vigie.settings",
        "vigie.match.embedders.base",
        "vigie.match.judge.base",
        "vigie.match.profile",
        "vigie.llm.decisions",
        "vigie.cv.relevance",
    ):
        importlib.import_module(module)
    assert {n for n in safe_error_names() if not n.startswith("_Test")} == EXPECTED


def test_judge_invalid_responses_keep_their_message_hidden() -> None:
    assert not is_safe_error_name("JudgeInvalidResponse")
    assert not is_safe_error_name("JudgeTruncatedResponse")
    assert not is_safe_error_name("RuntimeError")
    assert not is_safe_error_name("SafeMessageError")


def test_a_subclass_is_registered_and_can_opt_out() -> None:
    class _TestFixed(SafeMessageError):
        pass

    class _TestOptOut(_TestFixed, safe=False):
        pass

    assert is_safe_error_name("_TestFixed") and not is_safe_error_name("_TestOptOut")


def test_failure_reason_shows_the_message_only_for_safe_types() -> None:
    assert failure_reason("EmbedderError: modèle refusé") == " (EmbedderError : modèle refusé)"
    assert failure_reason("RuntimeError: secret") == " (RuntimeError)"
    assert failure_reason("EmbedderError") == " (EmbedderError)"
    assert failure_reason(None) == "" and failure_reason("") == ""
