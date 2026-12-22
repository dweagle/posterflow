"""A workflow's steps: their shape, what a new workflow starts with, and the one reader of saved steps."""
from typing import Any, Dict, List

from pydantic import Field

from util.api_models import AnswerModel


class FlowJobConfig(AnswerModel):
    enabled: bool = True
    stop_on_error: bool = True


class SyncFlowJobConfig(AnswerModel):
    """Sync Drives step. Poster and artwork drives are separate drive types. Artwork is
    opt-in, matching the Asset Renamer's Include selector (which defaults to posters)."""
    enabled: bool = True
    stop_on_error: bool = True
    posters: bool = True
    artwork: bool = False


class DetectFlowJobConfig(AnswerModel):
    """Detect Unmatched step: one slot-aware pass over the Include selection, no per-asset toggle."""
    enabled: bool = True
    stop_on_error: bool = True


class CleanupFlowJobConfig(AnswerModel):
    enabled: bool = True
    delete_unknown: bool = False


class IdarrFlowJobConfig(AnswerModel):
    enabled: bool = False
    stop_on_error: bool = False
    scope_indices: List[int] = Field(default_factory=list)
    sync_after_run: bool = False


class FlowConfig(AnswerModel):
    """A workflow's steps: what a save may carry, and what is answered with every step filled in."""

    idarr: IdarrFlowJobConfig = Field(default_factory=IdarrFlowJobConfig)
    sync_drives: SyncFlowJobConfig = Field(default_factory=SyncFlowJobConfig)
    rename_assets: FlowJobConfig = FlowJobConfig(enabled=True, stop_on_error=True)
    detect_unmatched: DetectFlowJobConfig = Field(default_factory=DetectFlowJobConfig)
    border_replacer: FlowJobConfig = FlowJobConfig(enabled=False, stop_on_error=True)
    asset_upload: FlowJobConfig = FlowJobConfig(enabled=False, stop_on_error=False)
    cleanup_assets: CleanupFlowJobConfig = Field(default_factory=CleanupFlowJobConfig)


def new_workflow_steps() -> Dict[str, Any]:
    """The steps a new workflow starts with."""
    return FlowConfig().model_dump()


def _with_rename_step(saved: Dict[str, Any]) -> Dict[str, Any]:
    """Steps saved with the two earlier rename steps, read as the one rename step."""
    if "rename_assets" in saved or not ("rename_posters" in saved or "rename_artwork" in saved):
        return saved
    posters = saved.get("rename_posters") if isinstance(saved.get("rename_posters"), dict) else {}
    artwork = saved.get("rename_artwork") if isinstance(saved.get("rename_artwork"), dict) else {}
    return {
        **saved,
        "rename_assets": {
            "enabled": bool(posters.get("enabled", False)) or bool(artwork.get("enabled", False)),
            "stop_on_error": bool(posters.get("stop_on_error", True)),
        },
    }


def saved_steps(saved: Any) -> Dict[str, Any]:
    """Every step of a saved workflow, as the page shows it and a run takes it.

    A step the workflow does not name is off, and a value a named step leaves out is a new
    workflow's. Steps that cannot be read are a new workflow's.
    """
    fresh = new_workflow_steps()
    if not isinstance(saved, dict):
        return fresh
    saved = _with_rename_step(saved)

    steps: Dict[str, Any] = {}
    for name, new_step in fresh.items():
        given = saved.get(name)
        if not isinstance(given, dict):
            steps[name] = {**new_step, "enabled": False}
            continue
        step: Dict[str, Any] = {}
        for key, new_value in new_step.items():
            if key == "enabled":
                step[key] = bool(given.get(key, False))
            elif key == "scope_indices":
                indices = given.get(key) if isinstance(given.get(key), list) else []
                step[key] = [int(index) for index in indices if isinstance(index, (int, float))]
            else:
                step[key] = bool(given.get(key, new_value))
        steps[name] = step
    return steps
