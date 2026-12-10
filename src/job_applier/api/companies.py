"""Company rows: list them and flip the post-ingest ``is_blocked`` toggle."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from job_applier.api.schemas import (
    CompanyOut,
)
from job_applier.api.serializers import company_out as _company_out
from job_applier.models.db import (
    Company,
    get_session,
)

router = APIRouter(tags=["companies"])


@router.get("/api/companies", response_model=list[CompanyOut])
def list_companies(session: Session = Depends(get_session)) -> list[CompanyOut]:
    companies = session.exec(select(Company).order_by(Company.name)).all()
    return [_company_out(c) for c in companies]


@router.post("/api/companies/{company_id}/block", response_model=CompanyOut)
def block_company(company_id: int, blocked: bool = True, session: Session = Depends(get_session)) -> CompanyOut:
    c = session.get(Company, company_id)
    if c is None:
        raise HTTPException(404, "company not found")
    c.is_blocked = blocked
    session.add(c)
    session.commit()
    session.refresh(c)
    return _company_out(c)
