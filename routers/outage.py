from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request

from api_response import ApiError, ok
from config import get_settings
from dependencies.auth import require_permission
from repository import audit as audit_repo
from repository import outage_vcs as vcs
from schemas.power_schemas import (
    BranchBody,
    CheckoutBody,
    CommitBody,
    CreateRepoBody,
    MergeBody,
    ResetBody,
    ResolveBody,
    RevertBody,
    SaveWorkspaceBody,
    TagBody,
)

settings = get_settings()
router = APIRouter(prefix=f"{settings.API_PREFIX}/power/outage", tags=["大修排程"])

VIEW = "power.outage.view"
EDIT = "power.outage.edit"
APPROVE = "power.outage.approve"
Year = Annotated[int, Path(ge=2000, le=2100)]

_ERRORS = {
    "REPO_NOT_FOUND": (404, "此年度尚未建立大修排程"),
    "REPO_EXISTS": (400, "此年度已建立大修排程"),
    "COMMIT_NOT_FOUND": (404, "版本不存在"),
    "BRANCH_NOT_FOUND": (404, "分支不存在"),
    "TAG_NOT_FOUND": (404, "標籤不存在"),
    "REF_EXISTS": (400, "名稱已被使用"),
    "REF_NAME_INVALID": (400, "名稱只能用中英文、數字、底線、點、斜線與連字號"),
    "MAIN_PROTECTED": (400, "main 分支不可刪除"),
    "BRANCH_IN_USE": (400, "仍有人的工作區在這個分支上，無法刪除"),
    "DETACHED_READONLY": (400, "目前是唯讀檢視，請先切到分支或從這一版建立分支"),
    "WORKSPACE_STALE": (409, "工作區已在其他視窗變更，請重新載入"),
    "CHECKOUT_DIRTY": (409, "工作區有未提交的變更，請先 commit 或捨棄"),
    "BRANCH_MOVED": (409, "分支已有人更新，請先按「更新」合併最新版本再 commit"),
    "CONFLICTS_PENDING": (409, "還有衝突沒有處理"),
    "MERGE_IN_PROGRESS": (409, "正在合併中，請先完成或捨棄"),
    "NOTHING_TO_COMMIT": (400, "沒有任何變更"),
    "INVALID_BLOCKS": (400, "有方塊不符規則，請先修正紅框方塊"),
    "APPROVE_REQUIRED": (403, "變更 main 需要核定權限"),
    "MERGE_SELF": (400, "不能把分支合併到自己"),
    "ALREADY_UP_TO_DATE": (400, "目前分支已包含來源分支的所有變更"),
    "NO_CONFLICTS": (400, "沒有需要處理的衝突"),
    "CONFLICT_UNRESOLVED": (400, "每一項衝突都要選擇保留哪一邊"),
    "REVERT_ROOT": (400, "初始版本無法還原"),
    "ALREADY_AT_COMMIT": (400, "分支已經在這一版"),
}


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _raise(exc: ValueError) -> None:
    code = str(exc)
    status, message = _ERRORS.get(code, (400, "操作失敗"))
    raise ApiError(status, message, code, getattr(exc, "data", None)) from exc


async def _audit(user: dict, action: str, year: int, detail: dict, request: Request) -> None:
    await audit_repo.awrite_audit(
        user["account"], action, target=f"outage:{year}", detail=detail, ip=_ip(request)
    )


def _can_approve(user: dict) -> bool:
    return APPROVE in (user.get("permissions") or [])


@router.get("/repos")
async def list_repos(user: dict = Depends(require_permission(VIEW))):
    return ok(await vcs.alist_repos())


@router.post("/repos")
async def create_repo(body: CreateRepoBody, request: Request, user: dict = Depends(require_permission(EDIT))):
    try:
        row = await vcs.acreate_repo(body.plan_year, user["account"])
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_repo_create", body.plan_year, {}, request)
    return ok(row, "已建立年度大修排程")


@router.get("/repos/{year}/units")
async def year_units(year: Year, user: dict = Depends(require_permission(VIEW))):
    return ok(await vcs.ascreen_units(year, user))


@router.get("/repos/{year}/workspace")
async def get_workspace(year: Year, user: dict = Depends(require_permission(VIEW))):
    try:
        return ok(await vcs.aworkspace(year, user))
    except ValueError as exc:
        _raise(exc)


@router.put("/repos/{year}/workspace")
async def save_workspace(year: Year, body: SaveWorkspaceBody, user: dict = Depends(require_permission(EDIT))):
    try:
        blocks = [b.model_dump() for b in body.blocks]
        adjustments = [a.model_dump() for a in body.adjustments] if body.adjustments is not None else None
        return ok(await vcs.asave_workspace(year, user, body.base_commit_id, blocks, body.expected_version, adjustments))
    except ValueError as exc:
        _raise(exc)


@router.post("/repos/{year}/workspace/discard")
async def discard(year: Year, request: Request, user: dict = Depends(require_permission(VIEW))):
    try:
        state = await vcs.adiscard(year, user)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_discard", year, {"branch": state["branch"]}, request)
    return ok(state, "已捨棄工作區變更")


@router.post("/repos/{year}/checkout")
async def checkout(year: Year, body: CheckoutBody, request: Request, user: dict = Depends(require_permission(VIEW))):
    try:
        state = await vcs.acheckout(year, user, body.branch)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_checkout", year, {"target": body.branch}, request)
    return ok(state)


@router.post("/repos/{year}/commit")
async def commit(year: Year, body: CommitBody, request: Request, user: dict = Depends(require_permission(EDIT))):
    try:
        state = await vcs.acommit(year, user, body.message, body.expected_head, _can_approve(user), body.expected_version)
    except ValueError as exc:
        _raise(exc)
    await _audit(
        user,
        "outage_commit",
        year,
        {"branch": state["branch"], "commit_id": state["base_commit_id"], "message": body.message},
        request,
    )
    return ok(state, "已提交新版本")


@router.post("/repos/{year}/update")
async def update(year: Year, request: Request, user: dict = Depends(require_permission(EDIT))):
    try:
        state = await vcs.aupdate(year, user)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_update", year, {"branch": state["branch"], "conflicts": len(state["conflicts"])}, request)
    return ok(state, "已更新到分支最新版本")


@router.post("/repos/{year}/merge")
async def merge(year: Year, body: MergeBody, request: Request, user: dict = Depends(require_permission(EDIT))):
    try:
        state = await vcs.amerge(year, user, body.source, _can_approve(user))
    except ValueError as exc:
        _raise(exc)
    await _audit(
        user,
        "outage_merge",
        year,
        {"into": state["branch"], "source": body.source, "fast_forward": state.get("fast_forward"), "conflicts": len(state["conflicts"])},
        request,
    )
    msg = "已快轉合併" if state.get("fast_forward") else "已合併到工作區，確認後請 commit"
    return ok(state, msg)


@router.post("/repos/{year}/resolve")
async def resolve(year: Year, body: ResolveBody, request: Request, user: dict = Depends(require_permission(EDIT))):
    try:
        state = await vcs.aresolve(year, user, body.choices)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_resolve", year, {"choices": body.choices}, request)
    return ok(state, "衝突已處理")


@router.post("/repos/{year}/revert")
async def revert(year: Year, body: RevertBody, request: Request, user: dict = Depends(require_permission(EDIT))):
    try:
        state = await vcs.arevert(year, user, body.commit_id)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_revert", year, {"commit_id": body.commit_id}, request)
    return ok(state, "已在工作區套用還原，確認後請 commit")


@router.get("/repos/{year}/refs")
async def refs(year: Year, user: dict = Depends(require_permission(VIEW))):
    try:
        return ok(await vcs.alist_refs(year))
    except ValueError as exc:
        _raise(exc)


@router.post("/repos/{year}/branches")
async def create_branch(year: Year, body: BranchBody, request: Request, user: dict = Depends(require_permission(EDIT))):
    try:
        row = await vcs.acreate_branch(year, body.name, body.commit_id, user["account"])
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_branch_create", year, row, request)
    return ok(row, "分支已建立")


@router.delete("/repos/{year}/branches/{name:path}")
async def delete_branch(year: Year, name: str, request: Request, user: dict = Depends(require_permission(EDIT))):
    try:
        await vcs.adelete_branch(year, name, user["account"])
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_branch_delete", year, {"name": name}, request)
    return ok(None, "分支已刪除")


@router.post("/repos/{year}/tags")
async def create_tag(year: Year, body: TagBody, request: Request, user: dict = Depends(require_permission(APPROVE))):
    try:
        row = await vcs.acreate_tag(year, body.name, body.commit_id, user["account"])
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_tag_create", year, row, request)
    return ok(row, "標籤已建立")


@router.delete("/repos/{year}/tags/{name:path}")
async def delete_tag(year: Year, name: str, request: Request, user: dict = Depends(require_permission(APPROVE))):
    try:
        await vcs.adelete_tag(year, name)
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_tag_delete", year, {"name": name}, request)
    return ok(None, "標籤已刪除")


@router.post("/repos/{year}/reset")
async def reset(year: Year, body: ResetBody, request: Request, user: dict = Depends(require_permission(APPROVE))):
    try:
        row = await vcs.areset(year, body.branch, body.commit_id, user["account"])
    except ValueError as exc:
        _raise(exc)
    await _audit(user, "outage_reset", year, row, request)
    return ok(row, "分支已重設，原版本仍保留在 reflog")


@router.get("/repos/{year}/log")
async def log(
    year: Year,
    page: Annotated[int, Query(ge=1, le=1000000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
    user: dict = Depends(require_permission(VIEW)),
):
    try:
        return ok(await vcs.alog(year, page=page, page_size=page_size))
    except ValueError as exc:
        _raise(exc)


@router.get("/repos/{year}/commits/{commit_id}")
async def commit_detail(year: Year, commit_id: int, user: dict = Depends(require_permission(VIEW))):
    try:
        return ok(await vcs.acommit_detail(year, commit_id))
    except ValueError as exc:
        _raise(exc)


@router.get("/repos/{year}/diff")
async def diff(
    year: Year,
    a: int = Query(..., ge=1),
    b: int = Query(..., ge=1),
    user: dict = Depends(require_permission(VIEW)),
):
    try:
        return ok(await vcs.adiff(year, a, b))
    except ValueError as exc:
        _raise(exc)
