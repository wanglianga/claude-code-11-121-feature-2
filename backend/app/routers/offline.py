"""离线检票路由：终端管理、票包、离线扫码、封存移交、同步、异常队列、退款守护。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..schemas import (
    IssuePackageRequest,
    LocalClockRequest,
    OfflineModeRequest,
    OfflineScanRequest,
    ResolveExceptionRequest,
    SealRequest,
    TerminalRequest,
    TransferRequest,
)
from ..offline import service as off
from ..offline.terminal_store import TerminalError

router = APIRouter(prefix="/offline", tags=["offline"])


def _error(e: Exception) -> HTTPException:
    return HTTPException(409, str(e))


@router.get("/public-key")
def public_key():
    """终端内置的验证公钥（演示用，确认终端只持公钥）。"""
    from ..offline import crypto

    return {"algorithm": "Ed25519", "public_key_pem": crypto.public_key_pem()}


@router.get("/terminals")
def terminals(db: Session = Depends(get_db)):
    return off.list_terminals(db)


@router.post("/mode")
def set_mode(req: OfflineModeRequest, db: Session = Depends(get_db)):
    try:
        return off.set_offline(db, req.terminal_code, req.offline)
    except off.OfflineError as e:
        raise _error(e)


@router.post("/restart")
def restart(req: TerminalRequest, db: Session = Depends(get_db)):
    try:
        return off.restart_terminal(db, req.terminal_code)
    except off.OfflineError as e:
        raise _error(e)


@router.post("/local-clock/advance")
def advance_local_clock(req: LocalClockRequest, db: Session = Depends(get_db)):
    try:
        return off.advance_local_clock(db, req.terminal_code, req.minutes)
    except off.OfflineError as e:
        raise _error(e)


@router.get("/packages")
def packages(
    performance_id: int | None = None,
    terminal_code: str | None = None,
    db: Session = Depends(get_db),
):
    return off.list_packages(db, performance_id, terminal_code)


@router.post("/packages/issue")
def issue(req: IssuePackageRequest, db: Session = Depends(get_db)):
    try:
        return off.issue_package(
            db,
            req.terminal_code,
            req.performance_id,
            req.ticket_codes,
            req.order_id,
            req.ttl_minutes,
        )
    except off.OfflineError as e:
        raise _error(e)


@router.post("/scan")
def scan(req: OfflineScanRequest, db: Session = Depends(get_db)):
    try:
        return off.terminal_scan(
            db, req.terminal_code, req.ticket_code, req.performance_id, req.gate
        )
    except (off.OfflineError, TerminalError) as e:
        raise _error(e)


@router.post("/seal")
def seal(req: SealRequest, db: Session = Depends(get_db)):
    try:
        return off.seal_package(db, req.terminal_code, req.package_no)
    except (off.OfflineError, TerminalError) as e:
        raise _error(e)


@router.post("/transfers/request")
def transfer_request(req: TransferRequest, db: Session = Depends(get_db)):
    try:
        return off.request_transfer(
            db,
            req.source_terminal,
            req.target_terminal,
            req.performance_id,
            req.reason or "",
        )
    except off.OfflineError as e:
        raise _error(e)


@router.get("/transfers")
def transfers(db: Session = Depends(get_db)):
    return off.list_transfers(db)


@router.post("/transfers/{transfer_id}/issue")
def transfer_issue(transfer_id: int, db: Session = Depends(get_db)):
    try:
        return off.issue_transfer(db, transfer_id)
    except off.OfflineError as e:
        raise _error(e)


@router.post("/sync")
def sync(req: TerminalRequest, db: Session = Depends(get_db)):
    try:
        return off.sync_terminal(db, req.terminal_code)
    except off.OfflineError as e:
        raise _error(e)


@router.get("/sync-records")
def sync_records(terminal_code: str | None = None, db: Session = Depends(get_db)):
    return off.list_sync_records(db, terminal_code)


@router.get("/local/{terminal_code}")
def local(terminal_code: str, db: Session = Depends(get_db)):
    try:
        return off.local_view(db, terminal_code)
    except off.OfflineError as e:
        raise _error(e)


@router.post("/exceptions/resolve")
def resolve_exception(req: ResolveExceptionRequest, db: Session = Depends(get_db)):
    try:
        return off.resolve_exception(db, req.terminal_code, req.exception_id)
    except off.OfflineError as e:
        raise _error(e)


@router.get("/refund-guards")
def refund_guards(db: Session = Depends(get_db)):
    return off.list_guards(db)
