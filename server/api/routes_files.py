"""Group file routes (per-channel): upload, list, download."""

from __future__ import annotations

import mimetypes
import hashlib

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..channel_storage import FILE_CATEGORIES

router = APIRouter(tags=["files"])


@router.get("/channels/{channel_id}/files")
async def list_files(channel_id: str, request: Request):
    store = request.app.state.store
    return {
        "files": await store.list_files(channel_id),
        "folders": await store.list_file_folders(channel_id),
        "categories": FILE_CATEGORIES,
    }


@router.post("/channels/{channel_id}/files")
async def upload_file(
    channel_id: str,
    request: Request,
    file: UploadFile = File(...),
    folder: str = Form(""),
):
    store = request.app.state.store
    data = await file.read()
    try:
        gf = await store.save_file(
            team=channel_id,
            name=file.filename or "upload",
            data=data,
            mime=file.content_type or "application/octet-stream",
            uploaded_by="you",
            folder=folder.strip(),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await request.app.state.hub.emit_member_event(channel_id, "you", {"type": "files_changed"})
    return gf.to_dict()


class CreateFolderBody(BaseModel):
    folder: str = Field(min_length=1, max_length=240)


@router.post("/channels/{channel_id}/file-folders")
async def create_folder(channel_id: str, body: CreateFolderBody, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    try:
        folder = await request.app.state.store.create_file_folder(channel_id, body.folder.strip())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await request.app.state.hub.emit_member_event(channel_id, "you", {"type": "files_changed"})
    return {"ok": True, "folder": folder}


class RenameFolderBody(BaseModel):
    old_folder: str = Field(min_length=1, max_length=240)
    new_folder: str = Field(min_length=1, max_length=240)


@router.post("/channels/{channel_id}/file-folders/rename")
async def rename_folder(channel_id: str, body: RenameFolderBody, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    try:
        folder = await request.app.state.store.rename_file_folder(channel_id, body.old_folder, body.new_folder)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await request.app.state.hub.emit_member_event(channel_id, "you", {"type": "files_changed"})
    return {"ok": True, "folder": folder}


class DeleteFolderBody(BaseModel):
    folder: str = Field(min_length=1, max_length=240)
    mode: str = Field(default="empty")


@router.post("/channels/{channel_id}/file-folders/delete")
async def delete_folder(channel_id: str, body: DeleteFolderBody, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    try:
        result = await request.app.state.store.delete_file_folder(channel_id, body.folder, mode=body.mode)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await request.app.state.hub.emit_member_event(channel_id, "you", {"type": "files_changed"})
    return {"ok": True, **result}


class RenameFileBody(BaseModel):
    file_id: str = Field(min_length=1, max_length=240)
    new_name: str = Field(min_length=1, max_length=200)


@router.post("/channels/{channel_id}/file-rename")
async def rename_file(channel_id: str, body: RenameFileBody, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    try:
        new_id = await request.app.state.store.rename_file(channel_id, body.file_id, body.new_name)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await request.app.state.hub.emit_member_event(channel_id, "you", {"type": "files_changed"})
    return {"ok": True, "file_id": new_id}


class MoveFileBody(BaseModel):
    file_id: str = Field(min_length=1, max_length=240)
    folder: str = Field(default="", max_length=240)


@router.post("/channels/{channel_id}/file-move")
async def move_file(channel_id: str, body: MoveFileBody, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    try:
        new_id = await request.app.state.store.move_file(channel_id, body.file_id, body.folder.strip())
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(409, "目标文件夹已存在同名文件") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await request.app.state.hub.emit_member_event(channel_id, "you", {"type": "files_changed"})
    return {"ok": True, "file_id": new_id, "folder": body.folder.strip()}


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


@router.delete("/channels/{channel_id}/files/{file_id:path}")
async def delete_file(channel_id: str, file_id: str, request: Request):
    if request.app.state.registry.channel_spec(channel_id) is None:
        raise HTTPException(404, "unknown channel")
    deleted = await request.app.state.store.delete_file(channel_id, file_id)
    if not deleted:
        raise HTTPException(404, "file not found")
    await request.app.state.hub.emit_member_event(channel_id, "you", {"type": "files_changed"})
    return {"ok": True, "file_id": file_id}
