"""RFC 7807 Problem Details helpers and router validation route for WanderMatch (docs/PANCHAMI.md §12)."""

from typing import Any, Callable, Coroutine, Dict, List, Optional

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

PROBLEM_BASE_URI = "https://wandermatch.app/errors"


def build_problem_detail(
    *,
    error_type: str,
    title: str,
    status: int,
    detail: str,
    instance: str,
    code: str,
    invalid_params: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Build an RFC 7807 Problem Details dictionary matching §12 wire format."""
    resolved_type = (
        error_type
        if error_type.startswith("http://") or error_type.startswith("https://")
        else f"{PROBLEM_BASE_URI}/{error_type.lstrip('/')}"
    )
    return {
        "type": resolved_type,
        "title": title,
        "status": status,
        "detail": detail,
        "instance": instance,
        "code": code,
        "invalidParams": invalid_params if invalid_params is not None else [],
    }


def problem_detail_response(
    *,
    error_type: str,
    title: str,
    status: int,
    detail: str,
    instance: str,
    code: str,
    invalid_params: Optional[List[Dict[str, str]]] = None,
) -> JSONResponse:
    """Return an RFC 7807 JSONResponse with application/problem+json media type."""
    payload = build_problem_detail(
        error_type=error_type,
        title=title,
        status=status,
        detail=detail,
        instance=instance,
        code=code,
        invalid_params=invalid_params,
    )
    return JSONResponse(
        status_code=status,
        content=payload,
        media_type="application/problem+json",
    )


def _validation_errors_to_problem_response(
    path: str, errors: List[Any], default_status: int = 422
) -> JSONResponse:
    """Convert Pydantic/FastAPI validation error items into §12 RFC 7807 Problem Details."""
    invalid_params: List[Dict[str, str]] = []
    status_code = default_status
    code = "ERR_VALIDATION"
    error_type = "validation-error"
    detail = "Request validation failed."

    for err in errors:
        loc_parts = [
            str(part)
            for part in err.get("loc", ())
            if part not in ("body", "query", "path", "header")
        ]
        name = ".".join(loc_parts) if loc_parts else "request"
        msg = str(err.get("msg", "Invalid value"))
        invalid_params.append({"name": name, "reason": msg})

        if "VAL_EMPTY_NO_COMMENT" in msg:
            status_code = 400
            code = "VAL_EMPTY_NO_COMMENT"
            error_type = "val-empty-no-comment"
            detail = "A non-empty comment explaining the objection is required when voting NO."
        elif "VAL_INVALID_ENTITY_TYPE" in msg:
            status_code = 400
            code = "VAL_INVALID_ENTITY_TYPE"
            error_type = "val-invalid-entity-type"
            detail = "Unsupported entityType value."
        elif loc_parts and loc_parts[-1] == "value" and err.get("type") == "string_pattern_mismatch":
            status_code = 400
            code = "VAL_INVALID_VOTE_VALUE"
            error_type = "val-invalid-vote-value"
            detail = "Vote value must be 'yes' or 'no'."

    return problem_detail_response(
        error_type=error_type,
        title="Validation Error",
        status=status_code,
        detail=detail,
        instance=path,
        code=code,
        invalid_params=invalid_params,
    )


def request_validation_error_to_problem_response(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Map FastAPI RequestValidationError into §12 RFC 7807 Problem Details."""
    return _validation_errors_to_problem_response(request.url.path, list(exc.errors()))


def pydantic_validation_error_to_problem_response(
    request: Request, exc: Exception, default_status: int = 400
) -> JSONResponse:
    """Map manually raised Pydantic ValidationError into §12 RFC 7807 Problem Details."""
    return _validation_errors_to_problem_response(
        request.url.path, list(exc.errors()), default_status=default_status
    )


_DOMAIN_ERROR_STATUS_MAP: Dict[str, tuple[int, str, str, str]] = {
    "EntityNotFoundError": (404, "entity-not-found", "Entity Not Found", "ERR_ENTITY_NOT_FOUND"),
    "UnauthorizedDomainActionError": (
        403,
        "unauthorized-domain-action",
        "Forbidden",
        "ERR_UNAUTHORIZED_DOMAIN_ACTION",
    ),
    "MandatoryCommentMissingError": (
        400,
        "val-empty-no-comment",
        "Validation Error",
        "VAL_EMPTY_NO_COMMENT",
    ),
    "MalformedPayloadError": (400, "malformed-payload", "Bad Request", "ERR_MALFORMED_PAYLOAD"),
    "VersionConflictError": (409, "version-conflict", "Conflict", "ERR_VERSION_CONFLICT"),
    "InvalidStateTransitionError": (
        409,
        "invalid-state-transition",
        "Conflict",
        "ERR_INVALID_STATE_TRANSITION",
    ),
    "IneligibleCandidateError": (
        409,
        "ineligible-candidate",
        "Conflict",
        "ERR_INELIGIBLE_CANDIDATE",
    ),
    "ConsensusNotReachedError": (
        409,
        "consensus-not-reached",
        "Conflict",
        "ERR_CONSENSUS_NOT_REACHED",
    ),
    "ProposalScopeMismatchError": (
        409,
        "proposal-scope-mismatch",
        "Conflict",
        "ERR_PROPOSAL_SCOPE_MISMATCH",
    ),
    "ConcurrentReconciliationError": (
        409,
        "concurrent-reconciliation",
        "Conflict",
        "ERR_CONCURRENT_RECONCILIATION",
    ),
    "StaleSnapshotError": (409, "stale-snapshot", "Conflict", "ERR_STALE_SNAPSHOT"),
    "LeaseExpiredError": (409, "lease-expired", "Conflict", "ERR_LEASE_EXPIRED"),
    "EarlyBranchingUnavailableError": (
        409,
        "early-branching-unavailable",
        "Conflict",
        "ERR_EARLY_BRANCHING_UNAVAILABLE",
    ),
}


def domain_error_to_problem_response(
    request: Request, exc: Exception
) -> Optional[JSONResponse]:
    """Map Sharvani's DomainError hierarchy to RFC 7807 without eager imports."""
    mro_names = [cls.__name__ for cls in type(exc).__mro__]
    spec = None
    for name in mro_names:
        if name in _DOMAIN_ERROR_STATUS_MAP:
            spec = _DOMAIN_ERROR_STATUS_MAP[name]
            break
    if spec is None:
        if "DomainError" not in mro_names:
            return None
        spec = (400, "domain-error", "Domain Error", "ERR_DOMAIN_ERROR")

    status_code, error_type, title, code = spec
    detail = str(exc) or title
    return problem_detail_response(
        error_type=error_type,
        title=title,
        status=status_code,
        detail=detail,
        instance=request.url.path,
        code=code,
    )


class RFC7807ValidationRoute(APIRoute):
    """APIRoute that converts RequestValidationError into §12 RFC 7807 responses."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            try:
                return await original_route_handler(request)
            except RequestValidationError as exc:
                return request_validation_error_to_problem_response(request, exc)
            except Exception as exc:
                mapped = domain_error_to_problem_response(request, exc)
                if mapped is not None:
                    return mapped
                raise

        return custom_route_handler
