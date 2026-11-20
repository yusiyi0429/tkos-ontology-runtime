from __future__ import annotations

from memory_service.context_graph.service import (
    ContextGraphError,
    GraphInvariantError,
)

GovernanceError = ContextGraphError


class ProposalNotFoundError(GovernanceError):
    pass


class ProposalAlreadyDecidedError(GovernanceError):
    pass


class InvalidProposalContentError(GraphInvariantError):
    pass


__all__ = [
    "GovernanceError",
    "InvalidProposalContentError",
    "ProposalAlreadyDecidedError",
    "ProposalNotFoundError",
]
