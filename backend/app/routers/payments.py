from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..schemas import PaymentAction, PaymentSubmit
from ..services import payments as pay_svc
from ..services.payments import PaymentError

router = APIRouter(prefix="/payments", tags=["payments"])


@router.post("/submit")
def submit(req: PaymentSubmit, db: Session = Depends(get_db)):
    try:
        return pay_svc.submit(db, req.order_id, req.idempotency_key)
    except PaymentError as e:
        raise HTTPException(409, str(e))


@router.get("/receipts")
def receipts(order_id: int | None = None, db: Session = Depends(get_db)):
    return pay_svc.list_receipts(db, order_id)


@router.get("/receipts/{payment_no}")
def get_receipt(payment_no: str, db: Session = Depends(get_db)):
    try:
        return pay_svc.get_receipt(db, payment_no)
    except PaymentError as e:
        raise HTTPException(404, str(e))


@router.get("/idempotency/{key}")
def by_idempotency(key: str, db: Session = Depends(get_db)):
    found = pay_svc.find_by_idempotency(db, key)
    if found is None:
        raise HTTPException(404, "未找到该幂等键对应的支付请求")
    return found


@router.post("/receipts/{payment_no}/processing")
def processing(payment_no: str, db: Session = Depends(get_db)):
    try:
        return pay_svc.mark_processing(db, payment_no)
    except PaymentError as e:
        raise HTTPException(404, str(e))


@router.post("/receipts/{payment_no}/succeed")
def succeed(payment_no: str, body: PaymentAction | None = None, db: Session = Depends(get_db)):
    try:
        return pay_svc.succeed(db, payment_no, body.note if body else None)
    except PaymentError as e:
        raise HTTPException(409, str(e))


@router.post("/receipts/{payment_no}/fail")
def fail(payment_no: str, body: PaymentAction | None = None, db: Session = Depends(get_db)):
    try:
        return pay_svc.fail(db, payment_no, body.note if body else None)
    except PaymentError as e:
        raise HTTPException(409, str(e))


@router.post("/receipts/{payment_no}/cancel")
def cancel(payment_no: str, body: PaymentAction | None = None, db: Session = Depends(get_db)):
    try:
        return pay_svc.cancel(db, payment_no, body.note if body else None)
    except PaymentError as e:
        raise HTTPException(409, str(e))


@router.get("/refunds")
def list_refunds(db: Session = Depends(get_db)):
    return pay_svc.list_refunds(db)


@router.post("/refunds/{refund_id}/process")
def process_refund(refund_id: int, db: Session = Depends(get_db)):
    try:
        return pay_svc.process_refund(db, refund_id)
    except PaymentError as e:
        raise HTTPException(404, str(e))
