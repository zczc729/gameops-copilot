from fastapi.testclient import TestClient

from src.api.main import app


def json_schema(response):
    return response["content"]["application/json"]["schema"]


def test_production_openapi_declares_the_api_contract():
    # Starting a lifespan is unnecessary for a schema request.
    response = TestClient(app).get("/openapi.json")
    assert response.status_code == 200
    spec = response.json()
    paths = spec["paths"]
    assert set(paths) == {"/health", "/ready", "/api/v1/ask"}

    assert json_schema(paths["/health"]["get"]["responses"]["200"])["type"] == "object"
    ready = paths["/ready"]["get"]["responses"]
    assert json_schema(ready["200"])["type"] == "object"
    for status in ("503", "500"):
        assert json_schema(ready[status]) == {"$ref": "#/components/schemas/ErrorResponse"}

    ask = paths["/api/v1/ask"]["post"]
    assert ask["requestBody"]["required"] is True
    assert json_schema(ask["requestBody"]) == {"$ref": "#/components/schemas/AskRequest"}
    assert json_schema(ask["responses"]["200"]) == {"$ref": "#/components/schemas/AskResponse"}
    for status in ("400", "422", "503", "500"):
        assert json_schema(ask["responses"][status]) == {"$ref": "#/components/schemas/ErrorResponse"}

    schemas = spec["components"]["schemas"]
    assert "HTTPValidationError" not in schemas
    assert "ValidationError" not in schemas
    payload = schemas["AskRequest"]
    assert payload["required"] == ["question"]
    assert payload["additionalProperties"] is False
    question = payload["properties"]["question"]
    assert (question["type"], question["minLength"], question["maxLength"]) == ("string", 1, 1000)

    success = schemas["AskResponse"]
    assert set(success["properties"]) == {"request_id", "status", "route", "answer", "elapsed_ms", "visualization"}
    assert set(success["required"]) >= {"request_id", "route", "answer", "elapsed_ms", "visualization"}
    assert success["additionalProperties"] is False
    assert success["properties"]["request_id"]["format"] == "uuid"
    assert success["properties"]["status"]["const"] == "completed"
    assert success["properties"]["route"]["enum"] == ["sql", "rag", "both"]
    assert success["properties"]["answer"]["minLength"] == 1
    assert success["properties"]["elapsed_ms"]["minimum"] == 0

    error = schemas["ErrorResponse"]
    assert set(error["properties"]) == {"request_id", "status", "error_code", "message"}
    assert set(error["required"]) >= {"request_id", "error_code", "message"}
    assert error["additionalProperties"] is False
    assert error["properties"]["request_id"]["format"] == "uuid"
    assert error["properties"]["status"]["const"] == "failed"
    assert error["properties"]["error_code"]["minLength"] == error["properties"]["message"]["minLength"] == 1
