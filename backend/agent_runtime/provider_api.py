"""AI model provider configuration routes. The app takes no API key."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

import local_mode
from agent_runtime import provider_settings
from deps import current_user, require_auth

router = APIRouter()


class ProviderBody(BaseModel):
    model_config = ConfigDict(extra="allow")
    provider: Literal["google_vertex"] | str
    model: str | None = None
    job_models: dict[str, str | None] | None = None


def admin(request):
    from deps import is_assistant_turn
    user = current_user(request)
    if (
        local_mode.enabled()
        or user.get("role") in ("precon_manager", "owner")
        or (is_assistant_turn(user) and user.get("person_role") in ("precon_manager", "owner"))
    ):
        return
    raise HTTPException(403, "Only a signed-in account admin can configure the assistant provider")


@router.get("/api/settings/assistant-provider")
def provider_status(fresh: bool = False, _: None = Depends(require_auth)):
    return provider_settings.status(fresh=fresh)


@router.put("/api/settings/assistant-provider")
def configure_provider(body: ProviderBody, request: Request, _: None = Depends(require_auth)):
    admin(request)
    extra = set((body.model_extra or {}).keys())
    if body.provider != "google_vertex" or extra & {"key", "api_key", "token"}:
        raise HTTPException(
            409,
            "No API keys are used: sign in with Google or Claude under Settings → Account & AI to run Gemini and Claude.",
        )
    provider_settings.set_provider(body.provider, model=body.model, job_models=body.job_models)
    return provider_settings.status()
