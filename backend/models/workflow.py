from sqlalchemy import Column, Integer, String, Boolean, Text
from sqlalchemy.orm import Session
from sqlalchemy.sql import func
from typing import Any, Dict, List, Optional
import json
from database import Base
from util.utc_datetime import UTCDateTime
from util.workflow_steps import new_workflow_steps, saved_steps


class Workflow(Base):
    """A named, saved workflow (a combination of enabled steps)."""
    __tablename__ = "workflows"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    config = Column(Text, nullable=False)  # JSON string of the FlowConfig step selection
    is_default = Column(Boolean, nullable=False, default=False)
    created_at = Column(UTCDateTime, server_default=func.now())
    updated_at = Column(UTCDateTime, onupdate=func.now())

    def __repr__(self) -> str:
        return f"<Workflow(id={self.id}, name='{self.name}')>"


def list_workflows(db: Session) -> List[Workflow]:
    return db.query(Workflow).order_by(Workflow.id.asc()).all()


def get_workflow(db: Session, workflow_id: int) -> Optional[Workflow]:
    return db.query(Workflow).filter(Workflow.id == workflow_id).first()


def get_default_workflow(db: Session) -> Optional[Workflow]:
    """Return the workflow flagged as default, falling back to the earliest one."""
    wf = db.query(Workflow).filter(Workflow.is_default == True).order_by(Workflow.id.asc()).first()  # noqa: E712
    if wf:
        return wf
    return db.query(Workflow).order_by(Workflow.id.asc()).first()


def workflow_steps(wf: Workflow) -> Dict[str, Any]:
    """Every step of a saved workflow, as the page shows it and a run takes it."""
    try:
        saved = json.loads(wf.config)
    except (ValueError, TypeError):
        saved = None
    return saved_steps(saved)


def get_workflow_config(db: Session, workflow_id: Optional[int] = None) -> Dict[str, Any]:
    """The steps a run takes: the named workflow's, else the default workflow's, else a new workflow's."""
    wf: Optional[Workflow] = None
    if workflow_id is not None:
        wf = get_workflow(db, workflow_id)
    if wf is None:
        wf = get_default_workflow(db)
    if wf is None:
        return new_workflow_steps()
    return workflow_steps(wf)
