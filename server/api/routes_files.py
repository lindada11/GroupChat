"""Group file routes (per-channel): upload, list, download."""

from __future__ import annotations

import mimetypes
import hashlib

from fastapi import APIRouter, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

router = APIRouter(tags=["files"])


@router.get("/channels/{channel_id}/files")
async def list_files(channel_id: str, request: Request):
    store = request.app.state.store
    return {"files": await store.list_files(channel_id)}


@router.post("/channels/{channel_id}/files")
async def upload_file(channel_id: str, request: Request, file: UploadFile = File(...)):
    store = request.app.state.store
    data = await file.read()
    gf = await store.save_file(
        team=channel_id,
        name=file.filename or "upload",
        data=data,
        mime=file.content_type or "application/octet-stream",
        uploaded_by="you",
    )
    await request.app.state.hub.emit_member_event(channel_id, "you", {"type": "files_changed"})
    return gf.to_dict()


@router.get("/channels/{channel_id}/file-content")
async def file_content(channel_id: str, file_id: str, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    path = await request.app.state.store.file_path(channel_id, file_id)
    if path is None:
        raise HTTPException(404, "file not found")
    if path.stat().st_size > 128000:
        raise HTTPException(413, "file too large for text editing")
    data = path.read_bytes()
    try:
        content = data.decode("utf-8")
        if "\x00" in content:
            raise UnicodeError("binary data")
    except UnicodeError as exc:
        raise HTTPException(415, "only UTF-8 text files can be edited") from exc
    return {"file_id": file_id, "content": content, "revision": hashlib.sha256(data).hexdigest()}


@router.get("/channels/{channel_id}/report-preview")
async def report_preview(channel_id: str, file_id: str, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    path = await request.app.state.store.file_path(channel_id, file_id)
    if path is None:
        raise HTTPException(404, "file not found")
    if path.suffix.lower() not in {".html", ".htm"}:
        raise HTTPException(415, "only HTML reports can be previewed here")
    return FileResponse(path, media_type="text/html", headers={
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'",
        "X-Content-Type-Options": "nosniff",
    })


class EditFileBody(BaseModel):
    content: str = Field(max_length=128000)
    base_revision: str


@router.put("/channels/{channel_id}/files/{file_id:path}")
async def edit_file(channel_id: str, file_id: str, body: EditFileBody, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    path = await request.app.state.store.file_path(channel_id, file_id)
    if path is None:
        raise HTTPException(404, "file not found")
    if path.stat().st_size > 128000 or "\x00" in body.content:
        raise HTTPException(413, "file is not editable text")
    if hashlib.sha256(path.read_bytes()).hexdigest() != body.base_revision:
        raise HTTPException(409, "文件已被修改，请重新加载后保存")
    data = body.content.encode("utf-8")
    if len(data) > 128000:
        raise HTTPException(413, "text file exceeds 128 KB")
    temporary = path.with_name(path.name + ".groupchat.tmp")
    temporary.write_bytes(data)
    temporary.replace(path)
    await request.app.state.hub.emit_member_event(channel_id, "you", {"type": "files_changed"})
    return {"ok": True, "revision": hashlib.sha256(data).hexdigest()}


@router.get("/channels/{channel_id}/files/{file_id:path}")
async def download_file(channel_id: str, file_id: str, request: Request):
    store = request.app.state.store
    path = await store.file_path(channel_id, file_id)
    if path is None or not path.exists():
        raise HTTPException(404, "file not found")
    # Files are stored as `<id>-<original name>`.  Do not expose the storage
    # prefix to users: browsers/mobile download sheets should show the same
    # filename they saw in the group file list.
    prefix = f"{file_id}-"
    filename = path.name[len(prefix):] if path.name.startswith(prefix) else path.name
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return FileResponse(path, filename=filename, media_type=media_type)
