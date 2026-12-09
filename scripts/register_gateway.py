"""Register the TrueFoundry AI Gateway in TrueForge as the OpenAI-compatible provider ``tfy-gateway``.

Idempotent (create-or-replace by name). Reads TFY_BASE_URL / TFY_API_KEY from .env only and never
prints the key. Models come from agent/gateway_models.json; the call is a full replace, so the file is
the single list of models the agent may use.

  python scripts/register_gateway.py            # register / refresh, then list tfy-gateway/* models
  python scripts/register_gateway.py --check    # list only (no write)

APIs (TrueForge SDK 0.188.0):
- client.settings.model_providers.create_or_update(manifest=...): "Create or replace a provider (models
  included) ... `custom` is named by the caller. `auth.api_key`: real value sets/rotates"
  (refs/trueforge/python/trueforge_sdk/reference.md -> "Settings ModelProviders" -> create_or_update).
- CustomModelProvider(name, base_url, auth, models, type="custom"):
  site-packages/trueforge_sdk/types/custom_model_provider.py; ModelProviderAuth(api_key):
  types/model_provider_auth.py; ConfiguredModel(model_id, name, properties): types/configured_model.py;
  ModelProperties(context_length, max_output_tokens): types/model_properties.py.
- `custom` = "Any OpenAI-compatible endpoint — self-hosted models, gateways, proxies"
  (refs/trueforge/docs/models.mdx -> "Supported providers", "Adding a custom provider"); TrueForge serves
  it through @ai-sdk/openai-compatible (refs/trueforge/packages/trueforge-core/src/core/llm/VercelAILLM.ts,
  compatibleModel).
- Names: 2-64 lowercase chars, hyphens only (refs/trueforge/packages/trueforge/src/schemas/common.ts).
- client.models.list(): site-packages/trueforge_sdk/models/client.py (docs/PLATFORM_NOTES.md section 3).
- Gateway base URL https://gateway.truefoundry.ai: TrueFoundry docs, ai-gateway/model-discovery.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.run_case import load_dotenv  # noqa: E402
from scripts.secrets_guard import redact  # noqa: E402

MODELS_PATH = REPO / "agent" / "gateway_models.json"


def load_model_config(path: Path = MODELS_PATH) -> tuple[str, list[dict]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["provider_name"], data["models"]


def build_manifest(provider_name: str, base_url: str, api_key: str, models: list[dict]):
    from trueforge_sdk import ConfiguredModel, CustomModelProvider, ModelProperties, ModelProviderAuth

    return CustomModelProvider(
        type="custom",
        name=provider_name,
        base_url=base_url.rstrip("/"),
        auth=ModelProviderAuth(api_key=api_key),
        models=[
            ConfiguredModel(
                model_id=m["model_id"],
                name=m["name"],
                properties=ModelProperties(
                    context_length=m.get("context_length"),
                    max_output_tokens=m.get("max_output_tokens"),
                ),
            )
            for m in models
        ],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Register the TrueFoundry gateway as TrueForge provider tfy-gateway.")
    parser.add_argument("--check", action="store_true", help="only list the provider's models; write nothing")
    args = parser.parse_args(argv)

    load_dotenv(REPO / ".env")
    from trueforge_sdk import TrueForge

    tf_url = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
    token = os.environ.get("TRUEFORGE_TOKEN", "").strip() or None
    client = TrueForge(base_url=tf_url, token=token, timeout=60)
    provider_name, models = load_model_config()

    try:
        if not args.check:
            base_url = os.environ.get("TFY_BASE_URL", "").strip()
            api_key = os.environ.get("TFY_API_KEY", "").strip()
            if not base_url or not api_key:
                print("ERROR: TFY_BASE_URL and TFY_API_KEY must be set in .env", file=sys.stderr)
                return 2
            client.settings.model_providers.create_or_update(
                manifest=build_manifest(provider_name, base_url, api_key, models)
            )
            print(f"registered provider '{provider_name}' (custom, OpenAI-compatible) -> {base_url}")
            print(f"  {len(models)} models from {MODELS_PATH.relative_to(REPO)}")

        # AvailableModel: name is already the FQN "<provider>/<model>"; provider.name is the provider
        # (site-packages/trueforge_sdk/types/available_model.py; observed on TrueForge 0.188).
        listed = client.models.list()
        names: dict[str, str | None] = {}
        for item in listed.data:
            if item.provider.name == provider_name:
                fqn = item.name if "/" in item.name else f"{item.provider.name}/{item.name}"
                names[fqn] = item.warning
        for m in models:
            fqn = f"{provider_name}/{m['name']}"
            warn = f"  (warning: {redact(names[fqn])})" if names.get(fqn) else ""
            print(f"  {'OK     ' if fqn in names else 'MISSING'} {fqn}  ->  {m['model_id']}{warn}")
        missing = [m for m in models if f"{provider_name}/{m['name']}" not in names]
        return 1 if missing else 0
    except Exception as exc:  # never let an SDK error echo key material
        print(f"ERROR: {redact(f'{type(exc).__name__}: {exc}')}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
