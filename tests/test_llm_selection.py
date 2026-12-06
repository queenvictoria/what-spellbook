"""Tests for choosing the reasoning backend and model.

One `LLM_MODEL` setting covers both backends; the name decides which one, because the
two conventions are unambiguous (OpenRouter is `vendor/model`, Ollama is `name:tag`).
"""

import pytest

from backend.libs import config, llm


# --- routing ---

@pytest.mark.parametrize(
    ("env", "expected"),
    [
        # Nothing requested: the key decides, falling back to the local default.
        ({"OPENROUTER_API_KEY": "sk-or-v1-" + "0" * 64}, ("openrouter", config.OPENROUTER_MODEL)),
        ({}, ("ollama", config.OLLAMA_MODEL)),
        # An OpenRouter id needs a key to be reachable.
        ({"OPENROUTER_API_KEY": "sk-or-v1-" + "0" * 64, "LLM_MODEL": "anthropic/claude-sonnet-4.5"},
         ("openrouter", "anthropic/claude-sonnet-4.5")),
        ({"LLM_MODEL": "anthropic/claude-sonnet-4.5"}, ("ollama", config.OLLAMA_MODEL)),
        # An Ollama name wins even when a key is present, which is the point of the
        # setting: keep a key in .env but run locally by default.
        ({"OPENROUTER_API_KEY": "sk-or-v1-" + "0" * 64, "LLM_MODEL": "qwen2.5-coder:7b-instruct"},
         ("ollama", "qwen2.5-coder:7b-instruct")),
        ({"LLM_MODEL": "qwen3:4b"}, ("ollama", "qwen3:4b")),
    ],
)
def test_select_model_routes_by_name(env, expected):
    assert config.select_model(env) == expected


@pytest.mark.parametrize("value", ['"qwen3:4b"', "'qwen3:4b'", "  qwen3:4b  ", '" qwen3:4b "'])
def test_select_model_tolerates_quotes_and_spacing(value):
    """Hand-edited .env files are commonly quoted or padded."""
    assert config.select_model({"LLM_MODEL": value}) == ("ollama", "qwen3:4b")


def test_blank_llm_model_falls_through_to_the_default():
    """A key present with no value must not be treated as a model named ''."""
    assert config.select_model({"OPENROUTER_API_KEY": "sk-or-v1-" + "0" * 64, "LLM_MODEL": "   "}) == (
        "openrouter", config.OPENROUTER_MODEL,
    )
    assert config.select_model({"LLM_MODEL": ""}) == ("ollama", config.OLLAMA_MODEL)


def test_ollama_model_env_overrides_the_local_default():
    assert config.select_model({"OLLAMA_MODEL": "glm-4.7-flash:latest"}) == (
        "ollama", "glm-4.7-flash:latest",
    )


def test_a_remote_model_without_a_key_is_reported(caplog):
    """Silently swapping models would make a typo look like a backend failure."""
    with caplog.at_level("WARNING"):
        backend, model = config.select_model({"LLM_MODEL": "openai/gpt-4o-mini"})
    assert backend == "ollama"
    assert "OPENROUTER_API_KEY" in caplog.text


# --- the fast model ---

@pytest.mark.parametrize(
    ("env", "expected"),
    [
        # Unset means "no separate fast model", so the main model answers instead. That is
        # what makes the setting optional rather than required.
        ({"OPENROUTER_API_KEY": "sk-or-v1-" + "0" * 64}, ("openrouter", config.OPENROUTER_MODEL)),
        ({}, ("ollama", config.OLLAMA_MODEL)),
        ({"OPENROUTER_API_KEY": "sk-or-v1-" + "0" * 64, "LLM_MODEL": "anthropic/claude-sonnet-4.5"},
         ("openrouter", "anthropic/claude-sonnet-4.5")),
        # Set: the fast model is used, and it is independent of the main one.
        ({"OPENROUTER_API_KEY": "sk-or-v1-" + "0" * 64, "LLM_MODEL": "anthropic/claude-sonnet-4.5",
          "LLM_MODEL_FAST": "deepseek/deepseek-v4-flash-0731"},
         ("openrouter", "deepseek/deepseek-v4-flash-0731")),
        ({"OPENROUTER_API_KEY": "sk-or-v1-" + "0" * 64, "LLM_MODEL_FAST": "qwen3:4b"},
         ("ollama", "qwen3:4b")),
        # A remote fast model with no key cannot work, so it falls back and says so.
        ({"LLM_MODEL_FAST": "openai/gpt-4o-mini"}, ("ollama", config.OLLAMA_MODEL)),
    ],
)
def test_select_fast_model_routes_by_name(env, expected):
    assert config.select_fast_model(env) == expected


def test_a_blank_fast_model_falls_through_to_the_main_one():
    """A key present with no value must not be treated as a model named ''."""
    env = {"OPENROUTER_API_KEY": "sk-or-v1-" + "0" * 64, "LLM_MODEL_FAST": "   "}
    assert config.select_fast_model(env) == config.select_model(env)


def test_a_remote_fast_model_without_a_key_is_reported(caplog):
    with caplog.at_level("WARNING"):
        backend, _model = config.select_fast_model({"LLM_MODEL_FAST": "openai/gpt-4o-mini"})
    assert backend == "ollama"
    assert "LLM_MODEL_FAST" in caplog.text


# --- construction ---

@pytest.mark.parametrize(
    ("requested", "expected_type", "expected_model"),
    [
        ("qwen2.5-coder:7b-instruct", "OllamaLLM", "qwen2.5-coder:7b-instruct"),
        ("qwen3:4b", "OllamaLLM", "qwen3:4b"),
    ],
)
def test_build_llm_honours_an_ollama_override(monkeypatch, requested, expected_type, expected_model):
    """Regression: the Ollama branch ignored the requested name entirely."""
    monkeypatch.setenv("LLM_MODEL", requested)
    client = llm.build_llm()
    assert type(client).__name__ == expected_type
    assert client.model == expected_model


def test_build_llm_accepts_an_explicit_temperature():
    client = llm.build_llm(
        {"LLM_PROVIDER": "ollama", "LLM_MODEL": "qwen3:4b"},
        temperature=0.17,
    )
    assert client.temperature == 0.17


def test_build_llm_honours_an_openrouter_override(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-testkey" + "0" * 50)
    monkeypatch.setenv("LLM_MODEL", "openai/gpt-4o-mini")
    client = llm.build_llm()
    assert type(client).__name__ == "ChatOpenAI"
    assert client.model_name == "openai/gpt-4o-mini"


def test_build_llm_uses_the_local_default_without_a_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    client = llm.build_llm()
    assert client.model == config.OLLAMA_MODEL


def test_a_broken_openrouter_client_falls_back_to_ollama(monkeypatch, caplog):
    """A bad key must not leave a remote model name pointed at a local server."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-testkey" + "0" * 50)
    monkeypatch.setenv("LLM_MODEL", "openai/gpt-4o-mini")

    import langchain_openai

    def boom(*args, **kwargs):
        raise RuntimeError("bad key")

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", boom)
    with caplog.at_level("WARNING"):
        client = llm.build_llm()
    assert type(client).__name__ == "OllamaLLM"
    assert client.model == config.OLLAMA_MODEL, "must not reuse the OpenRouter id"


def test_build_fast_llm_honours_the_fast_override(monkeypatch):
    """The fast model is a second client, not a second setting on the first."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-testkey" + "0" * 50)
    monkeypatch.setenv("LLM_MODEL", "openai/gpt-4o-mini")
    monkeypatch.setenv("LLM_MODEL_FAST", "deepseek/deepseek-v4-flash-0731")
    client = llm.build_fast_llm()
    assert type(client).__name__ == "ChatOpenAI"
    assert client.model_name == "deepseek/deepseek-v4-flash-0731"


def test_build_fast_llm_falls_back_to_the_main_model(monkeypatch):
    """Unset means the main model, so a project without the setting is unchanged."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-testkey" + "0" * 50)
    monkeypatch.setenv("LLM_MODEL", "openai/gpt-4o-mini")
    monkeypatch.delenv("LLM_MODEL_FAST", raising=False)
    client = llm.build_fast_llm()
    assert client.model_name == "openai/gpt-4o-mini"


def test_the_fast_client_caps_its_output(monkeypatch):
    """The answer is a phrase, so the call is bounded rather than left open-ended."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-testkey" + "0" * 50)
    monkeypatch.setenv("LLM_MODEL_FAST", "deepseek/deepseek-v4-flash-0731")
    client = llm.build_fast_llm()
    assert client.max_tokens == llm.FAST_MAX_TOKENS


def test_the_fast_budget_leaves_room_for_hidden_reasoning():
    """A cap sized to the *answer* truncates a reasoning model to an empty reply.

    Measured against the configured fast model: a 200-token cap returned nothing on 3 of
    8 calls, because the hidden reasoning consumed the whole budget before the answer
    began. The cap has to cover the reasoning, not the phrase.
    """
    assert llm.FAST_MAX_TOKENS >= 512


def test_the_repo_env_and_the_default_agree():
    """If ``.env`` sets a model, it must agree with the code's default.

    ``.env`` no longer sets one - the model is chosen in the browser and sent with each
    request - so the expected state is that it is absent, and this asserts that rather than
    skipping. A skip would hide the case the test exists for: someone re-adding a model to
    ``.env`` that contradicts ``config.OPENROUTER_MODEL``, which is exactly the silent
    disagreement worth catching.
    """
    from pathlib import Path

    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.exists():
        pytest.skip(".env is untracked user configuration")

    values = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")

    requested = values.get("LLM_MODEL")
    if not requested:
        # The documented state: the browser supplies the model, so nothing here needs one.
        return
    if "/" in requested:
        assert requested == config.OPENROUTER_MODEL
    else:
        assert requested == config.OLLAMA_MODEL


# --- explaining a failure ---

def test_a_connection_failure_names_the_command_that_fixes_it():
    """The raw Ollama text says what is wrong; this says what to do about it.

    It is the message the API returns as its 503 detail and the UI shows verbatim, so the
    address, the command and the model all have to be in it - otherwise the user is left
    with "the model is unavailable" and no next step.
    """
    message = llm.explain_failure(
        ConnectionError("Failed to connect to Ollama."), model="qwen3.5:4b"
    )
    assert "ollama serve" in message
    assert "ollama pull qwen3.5:4b" in message
    assert llm.ollama_host() in message


def test_a_remote_failure_does_not_tell_you_to_start_ollama():
    """Advice that cannot apply is worse than none: a remote model is not local."""
    message = llm.explain_failure(
        ConnectionError("connection refused"), model="anthropic/claude-sonnet-4.5",
        local=False,
    )
    assert "ollama serve" not in message
    assert "anthropic/claude-sonnet-4.5" in message


def test_a_rejected_key_is_not_reported_as_unreachable():
    """A 401 arrives from a server that answered, so "could not reach" was misleading.

    The raw body — "Missing Authentication header" — reads like a bug in this code, and the
    user has no way to know the fix is on the Settings tab.
    """
    error = Exception(
        "Error code: 401 - {'error': {'message': 'Missing Authentication header', 'code': 401}}"
    )
    message = llm.explain_failure(
        error, model="deepseek/deepseek-v4.1-flash-1017", local=False, provider="openrouter",
    )
    assert "OpenRouter rejected the API key" in message
    assert "OPENROUTER_API_KEY" in message
    assert "could not run" in message


def test_a_rejected_key_names_the_provider_that_rejected_it():
    """Naming OpenRouter for a failed Claude request sends the user to the wrong box."""
    error = Exception("Error code: 401 - invalid x-api-key")
    message = llm.explain_failure(
        error, model="claude-sonnet-4-5", local=False, provider="claude",
    )
    assert "ANTHROPIC_API_KEY" in message
    assert "OPENROUTER_API_KEY" not in message


@pytest.mark.parametrize("error_text", [
    "Error code: 401 - Unauthorized",
    "Error code: 403 - Forbidden",
    "authentication_error: invalid x-api-key",
    "OpenAIError: Missing credentials",
])
def test_auth_failures_are_recognised_across_clients(error_text):
    """The status and the body spell it differently depending on the SDK."""
    assert llm.names_auth_failure(Exception(error_text))


def test_a_connection_failure_is_not_an_auth_failure():
    """Kept apart because the advice is different: start the server vs change the key."""
    assert not llm.names_auth_failure(ConnectionError("Failed to connect to Ollama."))


def test_a_missing_model_is_told_apart_from_a_dead_server():
    """Ollama answering "model not found" means it is running, so the fix is a pull."""
    message = llm.explain_failure(
        RuntimeError("model 'qwen3.5:4b' not found, try pulling it first"),
        model="qwen3.5:4b",
    )
    assert "ollama pull qwen3.5:4b" in message
    assert "ollama serve" not in message


@pytest.mark.parametrize(
    "error",
    [
        ConnectionError("Failed to connect to Ollama."),
        RuntimeError("httpx.ConnectError: [Errno 111] Connection refused"),
        RuntimeError("HTTPConnectionPool: Max retries exceeded with url"),
        RuntimeError("[Errno -2] Name or service not known"),
    ],
)
def test_transport_failures_are_recognised_through_their_wrappers(error):
    """LangChain re-raises httpx and urllib3 errors, so the type alone is not enough."""
    assert llm.names_connection_failure(error)


def test_a_server_error_is_not_mistaken_for_a_transport_failure():
    """A 500 from a running server must not be reported as "Ollama is not running"."""
    assert not llm.names_connection_failure(RuntimeError("500 Internal Server Error"))


def test_embedding_failures_are_typed_and_named():
    """The vector store's failure is the same Ollama, reached by a different stack."""
    failure = llm.embedding_failure(ConnectionError("Failed to connect to Ollama."))
    assert isinstance(failure, llm.EmbeddingUnavailable)
    assert config.EMBEDDING_MODEL in str(failure)


def test_a_non_transport_embedding_error_is_left_alone():
    """Only a transport failure is ours to explain; anything else keeps its own traceback."""
    assert llm.embedding_failure(ValueError("bad metadata")) is None


def test_invoke_explains_what_it_could_not_reach():
    """``invoke`` is the one place every model call passes through, so it types the error.

    The client's *type name* is what decides whether the advice is local, so the stub is
    named like the real one - a generic stub would be reported as a remote provider and
    would get the wrong advice.
    """
    dead = type("OllamaLLM", (), {
        "model": "qwen3.5:4b",
        "invoke": lambda self, prompt: (_ for _ in ()).throw(
            ConnectionError("Failed to connect to Ollama.")
        ),
    })()

    with pytest.raises(llm.LLMUnavailable) as caught:
        llm.invoke(dead, "hello")
    assert "ollama serve" in str(caught.value)
    assert "qwen3.5:4b" in str(caught.value)


def test_invoke_forwards_streamed_chunks_and_returns_the_complete_text():
    class OllamaLLM:
        model = "qwen3:4b"

        def stream(self, prompt):
            yield "The "
            yield type("MessageChunk", (), {"content": "answer."})()

    received = []
    answer = llm.invoke(OllamaLLM(), "hello", on_token=received.append)

    assert answer == "The answer."
    assert received == ["The ", "answer."]


def test_streaming_invoke_reports_backend_errors_as_unavailable():
    class OllamaLLM:
        model = "qwen3:4b"

        def stream(self, prompt):
            yield "partial"
            raise ConnectionError("Failed to connect to Ollama.")

    received = []
    with pytest.raises(llm.LLMUnavailable, match="ollama serve"):
        llm.invoke(OllamaLLM(), "hello", on_token=received.append)
    assert received == ["partial"]


def test_streaming_invoke_rejects_an_empty_completion():
    class OllamaLLM:
        model = "qwen3:4b"

        def stream(self, prompt):
            yield ""

    with pytest.raises(llm.EmptyCompletion):
        llm.invoke(OllamaLLM(), "hello", on_token=lambda _text: None)
