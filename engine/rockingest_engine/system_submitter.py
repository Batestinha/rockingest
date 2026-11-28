"""Platform's restricted machine principal and its exact automatic approval grants."""
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx

PATH = "/internal/v1/rockingest/automatic-submitter"
META = {"applicationKey":"climbing-ingest", "purpose":"automatic_import", "kind":"SERVICE"}
AUTHORIZATION = "platform.rockingest-automatic-authorization.v1"


def request(suffix="", body=None):
    origin = os.environ.get("ROCKINGEST_SYSTEM_SUBMITTER_ORIGIN", "")
    parsed = urlsplit(origin)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("","/"):
        raise RuntimeError("platform_system_submitter_not_configured")
    path = os.environ.get("ROCKINGEST_SYSTEM_SUBMITTER_TOKEN_FILE")
    if not path:
        raise RuntimeError("platform_system_submitter_not_configured")
    credential = Path(path).read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", credential):
        raise RuntimeError("invalid_platform_system_submitter_credential")
    with httpx.Client(verify=os.environ.get("ROCKINGEST_SYSTEM_SUBMITTER_CA_FILE") or True,
                      timeout=5.0,trust_env=False,follow_redirects=False) as client:
        url = origin.rstrip("/")+PATH+suffix
        headers = {"authorization":"Bearer "+credential}
        response = client.post(url,headers=headers,json=body) if body is not None else client.get(url,headers=headers)
    if response.status_code not in (200,201) or len(response.content)>8192:
        raise RuntimeError(f"platform_system_submitter_refused_{response.status_code}")
    return response.json()


def principal():
    result = request()
    identifier = str(UUID(result["principalId"]))
    if result != {"contract":"platform.rockingest-system-submitter.v1", **META, "principalId":identifier}:
        raise ValueError("platform_system_principal_mismatch")
    return identifier


def authorize(payload, sha, authorization_id=None):
    binding = {"principalId":payload["submittedByPrincipalId"],"requestId":payload["idempotencyKey"],
               "sourceId":payload["sourceId"],"versionId":payload["sourceDocumentId"],
               "originalSha256":payload["sourceSha256"],"payloadSha256":sha}
    if authorization_id:
        binding["authorizationId"] = str(authorization_id)
    result = request("/verify" if authorization_id else "/authorizations",binding)
    identifier = str(UUID(result["authorizationId"]))
    if result != {"contract":AUTHORIZATION,**META,"authorizationId":identifier,**binding}:
        raise ValueError("platform_system_authorization_mismatch")
    return identifier
