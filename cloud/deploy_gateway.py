"""Replace only the StoryFoundry starter or gateway. Never upload a credential."""
import json
from pathlib import Path

import httpx
from dotenv import get_key

ROOT = Path(__file__).resolve().parents[1]
NAME = "storyfoundry-gemini"


def deploy():
    account = get_key(ROOT / ".env", "CLOUDFLARE_ACCOUNT_ID")
    token = get_key(ROOT / ".env", "CLOUDFLARE_WORKERS_TOKEN")
    if not account or not token:
        raise ValueError("Workers deployment credentials missing.")
    bundle = (ROOT / "data/cloud/gateway.mjs").read_bytes()
    if b"storyfoundry-preparation" not in bundle:
        raise ValueError("Build the gateway first.")
    with httpx.Client(base_url=f"https://api.cloudflare.com/client/v4/accounts/{account}/workers/",
                      headers={"Authorization": f"Bearer {token}"}, timeout=30) as client:
        path = f"scripts/{NAME}"

        def api(method, endpoint, **options):
            response = client.request(method, endpoint, **options)
            if not response.is_success:
                codes = [e["code"] for e in response.json().get("errors", [])]
                raise RuntimeError(f"Workers API failed ({response.status_code}, {codes}).")
            return response.json()["result"]

        def check_secret():
            bindings = api("GET", path + "/settings")["bindings"]
            if [(b["name"], b["type"]) for b in bindings] != [("GEMINI_API_KEY", "secret_text")]:
                raise RuntimeError("Expected one encrypted Gemini binding.")

        domain = api("GET", "subdomain")["subdomain"]
        current = client.get(path)
        if not current.is_success or not (b"storyfoundry-preparation" in current.content or
                                         (len(current.content) < 2048 and b"Hello World" in current.content)):
            raise RuntimeError("Unexpected existing Worker. Stopped before changes.")
        check_secret()
        metadata = {"main_module": "gateway.mjs", "compatibility_date": "2025-10-01",
                    "keep_bindings": ["secret_text"], "observability": {"enabled": False}}
        api("PUT", path, files={"metadata": (None, json.dumps(metadata), "application/json"),
                               "gateway.mjs": ("gateway.mjs", bundle, "application/javascript+module")})
        check_secret()
        api("POST", path + "/subdomain", json={"enabled": True, "previews_enabled": False})
        if (api("GET", path + "/settings").get("observability") or {}).get("enabled"):
            raise RuntimeError("Check Worker observability before running.")
    endpoint = f"https://{NAME}.{domain}.workers.dev"
    (ROOT / "data/cloud/endpoint.txt").write_text(endpoint, encoding="ascii")
    print("Gateway deployed. Encrypted binding preserved. Observability disabled.")


if __name__ == "__main__":
    deploy()
