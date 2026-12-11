import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from tokenizers import Tokenizer, models, pre_tokenizers

import try_answer_context_format_benchmark as benchmark
from scripts.answer_context_format_fixtures import DATASET, load_verified_dataset
from src.agent.context_budget import (
    AnswerRuntimeInfo,
    count_answer_input_tokens,
    load_answer_tokenizer,
    verify_answer_runtime,
)


@pytest.fixture
def local_model(tmp_path, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path))
    blobs = tmp_path / "blobs"
    blobs.mkdir()

    def write_blob(content):
        digest = "sha256:" + sha256(content).hexdigest()
        (blobs / digest.replace(":", "-")).write_bytes(content)
        return digest

    tokenizer = Tokenizer(models.BPE(vocab={"a": 0, "?": 1}, merges=[], unk_token="?"))
    tokenizer.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tokenizer.enable_truncation(max_length=1)
    tokenizer.enable_padding(length=500, pad_id=1, pad_token="?")
    tokenizer_layer = {
        "name": "tokenizer.json",
        "mediaType": "application/vnd.ollama.image.json",
        "digest": write_blob(tokenizer.to_str().encode()),
    }
    manifest = {
        "config": {"digest": write_blob(b'{"renderer":"gemma4"}')},
        "runner": "mlx",
        "layers": [
            tokenizer_layer,
            {
                "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
                "digest": write_blob(json.dumps({"layers": [tokenizer_layer]}).encode()),
            },
        ],
    }
    path = tmp_path / "manifests/registry.ollama.ai/library/gemma4/e4b"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(manifest))
    return path, blobs, manifest


def test_loads_verified_tokenizer(local_model):
    path, _, manifest = local_model
    answer = load_answer_tokenizer()
    assert answer.model_digest == manifest["layers"][1]["digest"].removeprefix("sha256:")
    assert answer.manifest_sha256 == sha256(path.read_bytes()).hexdigest()
    assert answer.tokenizer_digest == manifest["layers"][0]["digest"]
    assert (answer.vocab_size, answer.renderer, answer.runner) == (2, "gemma4", "mlx")
    assert answer.tokenizer.truncation is None and answer.tokenizer.padding is None
    assert len(answer.tokenizer.encode("aaaa").ids) == 4


@pytest.mark.parametrize("blob", ["config", "tokenizer", "original_manifest"])
def test_rejects_tampered_blob(local_model, blob):
    _, blobs, manifest = local_model
    digest = {
        "config": manifest["config"]["digest"],
        "tokenizer": manifest["layers"][0]["digest"],
        "original_manifest": manifest["layers"][1]["digest"],
    }[blob]
    (blobs / digest.replace(":", "-")).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="blob does not match its digest"):
        load_answer_tokenizer()


def test_rejects_tokenizer_unbound_to_original_model(local_model):
    path, blobs, manifest = local_model
    replacement = Tokenizer(models.BPE(vocab={"a": 0}, merges=[])).to_str().encode()
    digest = sha256(replacement).hexdigest()
    (blobs / f"sha256-{digest}").write_bytes(replacement)
    manifest["layers"][0]["digest"] = f"sha256:{digest}"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="disagree on tokenizer"):
        load_answer_tokenizer()


def test_parses_the_same_tokenizer_bytes_that_were_hashed(local_model, monkeypatch):
    _, blobs, manifest = local_model
    tokenizer_path = blobs / manifest["layers"][0]["digest"].replace(":", "-")
    read_bytes = Path.read_bytes

    def replace_after_read(path):
        content = read_bytes(path)
        if path == tokenizer_path:
            path.write_bytes(b"replaced after read")
        return content

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    assert load_answer_tokenizer().vocab_size == 2


def test_input_count_matches_benchmark_requests(local_model):
    answer = load_answer_tokenizer()
    baseline, _ = benchmark.load_tokenizer()
    baseline_probe = Mock(wraps=baseline, spec=Tokenizer)
    answer_probe = Mock(wraps=answer.tokenizer, spec=Tokenizer)
    questions = load_verified_dataset(DATASET.read_bytes())
    jobs = benchmark.measure_plan(questions, benchmark.plan_generations(questions), baseline_probe)
    questions_by_id = {entry["question_id"]: entry for entry in questions}
    assert len(jobs) == 60
    for job in jobs:
        entry = questions_by_id[job["question_id"]]
        request = benchmark.expected_request(entry["question"], entry["contexts"][job["context_format"]])
        assert count_answer_input_tokens(answer_probe, request["messages"]) == job["local_template_prompt_tokens"]
    assert answer_probe.encode.call_args_list == baseline_probe.encode.call_args_list[1::2]


@pytest.mark.parametrize(
    "messages, reason",
    [
        (None, "Exactly two"),
        ({0: {"role": "system"}, 1: {"role": "user"}}, "Exactly two"),
        ([{"role": "system"}], "Exactly two"),
        ([None, {"role": "user", "content": "u"}], "dictionary"),
        ([{"role": "user", "content": "u"}, {"role": "system", "content": "s"}], "in order"),
        ([{"role": "system", "content": 5}, {"role": "user", "content": "u"}], "must be a string"),
        ([{"role": "system", "content": "s"}, {"role": "user"}], "must be a string"),
    ],
)
def test_rejects_invalid_messages(messages, reason):
    with pytest.raises(ValueError, match=reason):
        count_answer_input_tokens(None, messages)


@pytest.fixture
def runtime(local_model):
    answer = load_answer_tokenizer()
    loaded = {"name": "gemma4:e4b", "digest": answer.model_digest, "runner": "mlx", "context_length": 4096}
    payloads = {"/api/version": {"version": "0.40.19"}, "/api/ps": {"models": [loaded]}}
    return answer, loaded, payloads


def runtime_client(payloads, calls):
    def handle(request):
        assert request.method == "GET"
        assert not request.content
        calls.append(request.url.path)
        payload = payloads[request.url.path]
        if isinstance(payload, httpx.RequestError):
            raise payload
        if isinstance(payload, httpx.Response):
            return payload
        return httpx.Response(200, json=payload)

    return httpx.Client(base_url="http://ollama.test", transport=httpx.MockTransport(handle))


@pytest.mark.parametrize("version", ["0.40.19", "0.40.21"])
@pytest.mark.parametrize("window, prefix", [(4096, ""), (16384, "sha256:")])
def test_returns_running_model_with_actual_window(runtime, window, prefix, version):
    answer, loaded, payloads = runtime
    loaded.update(context_length=window, digest=prefix + answer.model_digest)
    payloads["/api/version"]["version"] = version
    payloads["/api/ps"]["models"].insert(0, {"name": "other:model"})
    calls = []
    with runtime_client(payloads, calls) as client:
        actual = verify_answer_runtime(client, answer)
    assert actual == AnswerRuntimeInfo("gemma4:e4b", answer.model_digest, version, "mlx", window)
    assert calls == ["/api/version", "/api/ps"]


@pytest.mark.parametrize(
    "field, value, reason",
    [
        ("digest", "sha256:" + "f" * 64, "digest mismatch"),
        ("digest", 123, "invalid digest"),
        ("runner", "llama.cpp", "runner mismatch"),
        ("runner", None, "runner mismatch"),
        *[("context_length", value, "context_length.*positive integer") for value in (0, -1, True, "4096", 4096.0, None)],
    ],
)
@pytest.mark.parametrize("version", ["0.40.19", "0.40.21"])
def test_rejects_invalid_running_model(runtime, field, value, reason, version):
    answer, loaded, payloads = runtime
    payloads["/api/version"]["version"] = version
    loaded[field] = value
    with runtime_client(payloads, []) as client, pytest.raises(RuntimeError, match=reason):
        verify_answer_runtime(client, answer)


def test_rejects_mismatched_local_runner(runtime):
    answer, _, payloads = runtime
    with runtime_client(payloads, []) as client, pytest.raises(RuntimeError, match="runner mismatch"):
        verify_answer_runtime(client, replace(answer, runner="llama.cpp"))


@pytest.mark.parametrize("models_list", [[], [{"name": "gemma4:other"}]])
def test_rejects_unloaded_model(runtime, models_list):
    answer, _, payloads = runtime
    payloads["/api/ps"]["models"] = models_list
    with runtime_client(payloads, []) as client, pytest.raises(RuntimeError, match="loaded model for gemma4:e4b"):
        verify_answer_runtime(client, answer)


@pytest.mark.parametrize("version", ["0.40.18", "0.40.20", "0.40.22"])
def test_stops_on_server_version_mismatch(runtime, version):
    answer, _, payloads = runtime
    payloads["/api/version"]["version"] = version
    calls = []
    with runtime_client(payloads, calls) as client, pytest.raises(RuntimeError, match="version mismatch") as error:
        verify_answer_runtime(client, answer)
    assert version in str(error.value)
    assert calls == ["/api/version"]


@pytest.mark.parametrize(
    "endpoint, payload, reason",
    [
        ("/api/version", httpx.Response(503), "HTTP 503"),
        ("/api/ps", httpx.Response(500), "HTTP 500"),
        ("/api/ps", httpx.ConnectError("connection refused"), "connection refused"),
        ("/api/version", httpx.Response(200, text="unavailable"), "invalid JSON"),
        ("/api/ps", [], "JSON object"),
        ("/api/version", {}, "invalid version"),
        ("/api/version", {"version": 19}, "invalid version"),
        ("/api/ps", {}, "models list"),
        ("/api/ps", {"models": [None]}, "named entries"),
        ("/api/ps", {"models": [{}]}, "named entries"),
    ],
)
def test_reports_http_and_malformed_responses(runtime, endpoint, payload, reason):
    answer, _, payloads = runtime
    payloads[endpoint] = payload
    with runtime_client(payloads, []) as client, pytest.raises(RuntimeError, match=f"{endpoint}.*{reason}"):
        verify_answer_runtime(client, answer)
