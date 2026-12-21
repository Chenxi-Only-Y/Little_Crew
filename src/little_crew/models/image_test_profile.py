"""Isolated routing inputs for offline image self-checks. No real credentials."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch


@contextmanager
def image_test_profile():
    with tempfile.TemporaryDirectory() as folder:
        providers = Path(folder) / "providers.json"
        providers.write_text(json.dumps({"version": 2, "providers": [{
            "id": "offline-images", "displayName": "Fixture", "baseUrl": "https://images.invalid/v1",
            "protocol": "openai.images", "apiKeyEnv": "FIXTURE_IMAGE_API_KEY",
            "license": {"id": "offline-fixture", "verified": True},
            "responseB64Path": "data.0.b64_json",
            "models": [{"id": "gpt-image-2.6-sunburst", "task": "image.t2i"}],
        }]}), encoding="utf-8")
        with patch.dict(os.environ, {
            "LITTLE_CREW_PROVIDERS_FILE": str(providers),
            "LITTLE_CREW_CONFIG_DIR": folder,
            "LOCAL_GEN_ENDPOINT": "http://127.0.0.1:8100",
            "FIXTURE_IMAGE_API_KEY": "offline-test",
        }):
            yield
