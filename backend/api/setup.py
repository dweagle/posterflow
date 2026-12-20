from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session
from database import get_db
from models.setting import get_setting

router = APIRouter(prefix="/api/setup", tags=["setup"])


class SetupStatus(BaseModel):
    setup_complete: bool


@router.get("/status")
def get_setup_status(db: Session = Depends(get_db)) -> SetupStatus:
    """Check if initial setup is complete"""
    setting = get_setting(db, "setup_complete")
    
    if setting and setting.value == "true":
        return SetupStatus(setup_complete=True)
    
    return SetupStatus(setup_complete=False)