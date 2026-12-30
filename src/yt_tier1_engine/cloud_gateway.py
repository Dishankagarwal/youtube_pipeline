"""Text-only Gemini transport for the private GitHub Actions job."""
import os
import re
from urllib.parse import urlsplit

import httpx
from google.genai import errors, types

from .gemini_models import REQUEST_SECONDS

AUDIENCE = "storyfoundry-preparation"


def identity():
    # The runner supplies a short-lived identity, scoped to this one audience.
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not (parsed.hostname or "").endswith(".actions.githubusercontent.com")
            or parsed.username or parsed.fragment):
        raise RuntimeError("Unexpected GitHub identity endpoint.")
    response = httpx.get(httpx.URL(url).copy_set_param("audience", AUDIENCE),
                         headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]},
                         timeout=15, follow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError("GitHub identity unavailable.")
    return response.json()["value"]


class Gateway:
    online_preparation = True

    def __init__(self):
        self.url = os.environ["STORYFOUNDRY_GATEWAY"]
        if not re.fullmatch(r"https://storyfoundry-gemini\.[a-z0-9-]+\.workers\.dev", self.url):
            raise RuntimeError("Unexpected preparation gateway.")
        self.models = self

    def close(self):
        pass  # Each call owns its HTTP connection.

    def generate_content(self, *, model, contents, config):
        if not re.fullmatch(r"gemini-[a-z0-9.-]+", model) or not isinstance(contents, str) or config.tools:
            raise ValueError("Only text preparation is supported.")
        generation = config.model_dump(mode="json", by_alias=True, exclude_none=True,
                                       include={"response_mime_type", "response_json_schema", "temperature",
                                                "max_output_tokens"})
        response = httpx.post(
            f"{self.url}/v1beta/models/{model}:generateContent",
            json={"contents": [{"parts": [{"text": contents}]}], "generationConfig": generation},
            headers={"X-StoryFoundry-Identity": identity()},
            follow_redirects=False, timeout=REQUEST_SECONDS,
        )
        if response.status_code != 200:
            raise errors.APIError(response.status_code, {"error": {"message": "Gateway request failed"}})
        return types.GenerateContentResponse.model_validate(response.json())
