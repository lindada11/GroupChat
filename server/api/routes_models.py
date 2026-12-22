"""Model catalog routes (global, per-backend).

Models carry their own base_url + api_key so a single model entry is a
complete, self-contained endpoint (model name + where to reach it + how to
auth). Keys are masked in list responses; a dedicated unmask endpoint returns
the raw key only on demand (so the UI can pre-fill an edit form). The
``backend`` field identifies the harness that should consume the model:
codex, claude, pi, or kimi. These are harness/API integrations, not vendor
subscription plans.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(tags=["models"])

# Only harnesses with a model-pool adapter may own an API model entry. Other
# backends (Cursor, Antigravity, JiuwenSwarm) expose their own model/session
# controls and must not be mistaken for subscription plans here.
MODEL_BACKENDS = ("codex", "claude", "pi", "kimi")


class CreateModelBody(BaseModel):
    id: str
    backend: str  # "codex" | "claude" | "pi" | "kimi"
    label: str = ""
    base_url: str = ""
    api_key: str = ""


@router.get("/models")
async def list_models(request: Request):
    config = request.app.state.config
    return {"models": [m.to_dict() for m in config.models]}


@router.post("/models")
async def create_model(body: CreateModelBody, request: Request):
    config = request.app.state.config
    mid = body.id.strip()
    if not mid or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", mid):
        raise HTTPException(400, "模型名必须为 [A-Za-z0-9][A-Za-z0-9._-]*")
    if body.backend not in MODEL_BACKENDS:
        raise HTTPException(400, "模型池仅支持 codex、claude、pi、kimi harness")
    if config.model(mid, body.backend) is not None:
        raise HTTPException(409, f"模型 {mid} 已存在")
    from ..config import ModelSpec
    spec = ModelSpec(
        id=mid, backend=body.backend,
        label=body.label.strip() or mid,
        base_url=body.base_url.strip(),
        api_key=body.api_key.strip(),
    )
    config.upsert_model(spec)
    return spec.to_dict()


@router.put("/models/{backend}/{model_id}")
async def update_model(backend: str, model_id: str, body: CreateModelBody, request: Request):
    """Replace a model entry (id/backend fixed from path; label/url/key updated)."""
    config = request.app.state.config
    if backend not in MODEL_BACKENDS:
        raise HTTPException(400, "模型池仅支持 codex、claude、pi、kimi harness")
    if body.backend != backend:
        raise HTTPException(400, "模型后端必须与路径一致")
    spec = config.model(model_id, backend)
    if spec is None:
        raise HTTPException(404, f"未知模型 {model_id}")
    spec.label = body.label.strip() or model_id
    spec.base_url = body.base_url.strip()
    # only overwrite the key if a non-empty value is sent (so a masked
    # "••••" string from the form doesn't clobber the stored key)
    if body.api_key.strip():
        spec.api_key = body.api_key.strip()
    config.upsert_model(spec)
    return spec.to_dict()


@router.delete("/models/{backend}/{model_id}")
async def delete_model(backend: str, model_id: str, request: Request):
    config = request.app.state.config
    ok = config.remove_model(model_id, backend)
    if not ok:
        raise HTTPException(404, f"未知模型 {model_id}")
    return {"ok": True, "id": model_id, "backend": backend}
