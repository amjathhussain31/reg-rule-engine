"""`GatewayClient` (ICD-6, P3.3): how agents call models. It talks only to the gateway, with the agent's own service
token; it never holds a provider key (invariant 1) and never picks a model. Gateway answers are mapped to the error
taxonomy of 27.4, so Temporal retries exactly the errors worth retrying (`TransientProviderError`) and nothing else.
"""
from __future__ import annotations

from collections.abc import Sequence

import httpx

from services.contracts import errors
from services.contracts.models import ChatResult

# gateway error code -> contract error. Anything not listed is mapped by status below.
_BY_CODE: dict[str, type[errors.ContractError]] = {
    "unlabelled_input": errors.PolicyViolation,
    "restricted_data": errors.PolicyViolation,
    "task_not_allowed": errors.PolicyViolation,
    "unknown_task": errors.PolicyViolation,
    "too_many_artifacts": errors.SchemaFailure,
    "unauthenticated": errors.PolicyViolation,
    "budget_exceeded": errors.PolicyViolation,
    "missing_headers": errors.SchemaFailure,
    "bad_request": errors.SchemaFailure,
    "policy_unavailable": errors.PolicyUnavailable,
    "label_store_unavailable": errors.PolicyUnavailable,
    "all_providers_failed": errors.TransientProviderError,
}


class HttpGatewayClient:
    def __init__(self, base_url: str, service_token: str, case_id: str, *, timeout_s: float = 120.0,
                 client: httpx.Client | None = None):
        if not case_id:
            raise ValueError("a case id is required")
        self._base = base_url.rstrip("/")
        self._token, self._case = service_token, case_id
        self._http = client or httpx.Client(timeout=timeout_s)

    def for_case(self, case_id: str) -> HttpGatewayClient:
        """The same gateway and session, for another case (the case id travels in X-Case-Id)."""
        c = object.__new__(HttpGatewayClient)
        c.__dict__.update(self.__dict__)
        if not case_id:
            raise ValueError("a case id is required")
        c._case = case_id
        return c

    def chat(self, task: str, input_artifacts: Sequence[str], messages: Sequence[dict],
             exclude_families: Sequence[str] = ()) -> ChatResult:
        if not input_artifacts:
            raise errors.PolicyViolation("every prompt must name its labelled input artefacts")
        if not messages:
            raise errors.SchemaFailure("messages must not be empty")
        headers = {"Authorization": f"Bearer {self._token}", "X-Case-Id": self._case, "X-Task": task,
                   "X-Input-Artifacts": ",".join(input_artifacts)}
        if exclude_families:
            headers["X-Exclude-Families"] = ",".join(exclude_families)
        try:
            resp = self._http.post(f"{self._base}/v1/chat/completions", headers=headers,
                                   json={"messages": list(messages)})
        except httpx.HTTPError:
            raise errors.TransientProviderError("the model gateway could not be reached") from None
        if resp.status_code == 200:
            return self._parse(resp)
        raise self._map(resp)

    @staticmethod
    def _parse(resp: httpx.Response) -> ChatResult:
        try:
            content = resp.json()["choices"][0]["message"]["content"]
            return ChatResult(content=content, model_used=resp.headers["X-Model-Used"],
                              data_class=resp.headers["X-Data-Class"].upper())
        except (KeyError, IndexError, ValueError, TypeError):
            raise errors.TransientProviderError("the model gateway sent a malformed answer") from None

    @staticmethod
    def _map(resp: httpx.Response) -> errors.ContractError:
        code, message = "", ""
        try:
            err = resp.json()["error"]
            code, message = str(err.get("code", "")), str(err.get("message", ""))[:200]
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
        cls = _BY_CODE.get(code)
        if cls is None:  # an unknown code: decide by status, never by guessing "it is fine"
            if resp.status_code in (400, 422):
                cls = errors.SchemaFailure
            elif resp.status_code in (401, 403, 429):
                cls = errors.PolicyViolation
            elif resp.status_code == 503:
                cls = errors.PolicyUnavailable
            elif 400 <= resp.status_code < 500:  # any other 4xx is a caller or policy error: never retried
                cls = errors.PolicyViolation
            else:
                cls = errors.TransientProviderError
        return cls(f"gateway {resp.status_code} {code}: {message}".strip())
