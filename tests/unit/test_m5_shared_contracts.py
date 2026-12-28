"""M5 public boundaries forbid request authority and retain unknown metrics."""

from pathlib import Path
from typing import get_type_hints

import pytest

from agentstack.contracts import (
    InitChange,
    Initializer,
    SurfaceRequest,
    SurfaceResponse,
    SurfaceService,
)


def test_request_cannot_grant_approval_or_verification() -> None:
    with pytest.raises(ValueError, match="Extra inputs"):
        SurfaceRequest.model_validate({"action": "delegate", "task": "work", "approved": True})


def test_request_requires_action_specific_identity() -> None:
    with pytest.raises(ValueError, match="task_id"):
        SurfaceRequest(action="merge")


def test_approval_pending_is_not_success() -> None:
    with pytest.raises(ValueError, match="not execution success"):
        SurfaceResponse(ok=True, needs_approval=True)


def test_generated_path_cannot_escape() -> None:
    with pytest.raises(ValueError, match="relative"):
        InitChange(path="../outside", operation="create", content="bad")


def test_public_ports_resolve_annotations() -> None:
    assert get_type_hints(Initializer.plan)["root"] is Path
    assert get_type_hints(SurfaceService.call)["return"] is SurfaceResponse
