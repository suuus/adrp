"""Minimal standard-library clients for Microsoft Graph (SharePoint) and Azure Key Vault.

Tokens come from an explicit environment variable or the signed-in Azure CLI, so
ADRP never stores credentials. Endpoints can be redirected for tests or sovereign
clouds with ADRP_GRAPH_BASE and ADRP_KEYVAULT_INSECURE_HOSTS.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

GRAPH_RESOURCE = "https://graph.microsoft.com"
VAULT_RESOURCE = "https://vault.azure.net"
KEYVAULT_API = "7.4"
TOKEN_ENV = {GRAPH_RESOURCE: "ADRP_GRAPH_TOKEN", VAULT_RESOURCE: "ADRP_KEYVAULT_TOKEN"}


class RemoteError(RuntimeError):
    """Raised when a remote call fails or a token cannot be obtained."""


def graph_base() -> str:
    return os.environ.get("ADRP_GRAPH_BASE", "https://graph.microsoft.com/v1.0").rstrip("/")


def managed_identity_token(resource: str) -> str | None:
    """Token from the App Service / Container Apps managed identity endpoint, when present."""
    endpoint = os.environ.get("IDENTITY_ENDPOINT")
    header = os.environ.get("IDENTITY_HEADER")
    if not endpoint or not header:
        return None
    query = {"resource": resource, "api-version": "2019-08-01"}
    if os.environ.get("AZURE_CLIENT_ID"):
        query["client_id"] = os.environ["AZURE_CLIENT_ID"]
    req = urllib.request.Request(
        f"{endpoint}?{urllib.parse.urlencode(query)}", headers={"X-IDENTITY-HEADER": header, "Metadata": "true"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            token = json.loads(response.read()).get("access_token")
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        raise RemoteError(f"managed identity token request failed: {exc}") from exc
    if not isinstance(token, str):
        raise RemoteError("managed identity returned no access_token")
    return token


def federated_token(resource: str) -> str | None:
    """App token in the tenant that holds the records, for when that tenant differs from the host's.

    Set ADRP_GRAPH_CLIENT_ID and ADRP_GRAPH_TENANT_ID to a multi-tenant app. The app proves itself with the
    managed identity's assertion (a federated credential, no secret) or, where federation is impossible,
    with ADRP_GRAPH_CLIENT_SECRET.
    """
    client_id = os.environ.get("ADRP_GRAPH_CLIENT_ID")
    tenant_id = os.environ.get("ADRP_GRAPH_TENANT_ID")
    if resource != GRAPH_RESOURCE or not client_id or not tenant_id:
        return None
    fields = {"client_id": client_id, "scope": f"{resource}/.default", "grant_type": "client_credentials"}
    secret = os.environ.get("ADRP_GRAPH_CLIENT_SECRET")
    if secret:
        fields["client_secret"] = secret
    else:
        assertion = managed_identity_token("api://AzureADTokenExchange")
        if not assertion:
            raise RemoteError(
                "ADRP_GRAPH_CLIENT_ID needs a managed identity (IDENTITY_ENDPOINT) or ADRP_GRAPH_CLIENT_SECRET"
            )
        fields["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
        fields["client_assertion"] = assertion
    login = os.environ.get("ADRP_LOGIN_BASE", "https://login.microsoftonline.com").rstrip("/")
    form = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(
        f"{login}/{urllib.parse.quote(tenant_id)}/oauth2/v2.0/token",
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            token = json.loads(response.read()).get("access_token")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RemoteError(f"federated token exchange failed with {exc.code}: {detail}") from exc
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        raise RemoteError(f"federated token exchange failed: {exc}") from exc
    if not isinstance(token, str):
        raise RemoteError("federated token exchange returned no access_token")
    return token


def access_token(resource: str) -> str:
    """Explicit token variable, then a federated app token, then managed identity, then the Azure CLI."""
    explicit = os.environ.get(TOKEN_ENV[resource])
    if explicit:
        return explicit
    federated = federated_token(resource)
    if federated:
        return federated
    managed = managed_identity_token(resource)
    if managed:
        return managed
    az = shutil.which("az")
    if not az:
        raise RemoteError(f"set {TOKEN_ENV[resource]}, run with a managed identity, or sign in with the Azure CLI (az login)")
    result = subprocess.run(
        [az, "account", "get-access-token", "--resource", resource, "--query", "accessToken", "-o", "tsv"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise RemoteError(f"could not get a token for {resource}: {result.stderr.strip()[:300]}")
    return result.stdout.strip()


def request(
    method: str,
    url: str,
    *,
    token: str | None = None,
    body: bytes | None = None,
    content_type: str | None = None,
    accept_json: bool = True,
) -> tuple[bytes, dict[str, str]]:
    headers = {"User-Agent": "adrp"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if content_type:
        headers["Content-Type"] = content_type
    if accept_json:
        headers["Accept"] = "application/json"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            return response.read(), {key.lower(): value for key, value in response.headers.items()}
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:500].decode("utf-8", "replace")
        raise RemoteError(f"{method} {url} failed with {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RemoteError(f"{method} {url} failed: {exc.reason}") from exc


def request_json(method: str, url: str, *, token: str, payload: Any | None = None) -> Any:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    raw, _ = request(method, url, token=token, body=body, content_type="application/json" if body else None)
    return json.loads(raw) if raw else {}


def share_id(url: str) -> str:
    encoded = base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip("=")
    return f"u!{encoded}"


@dataclass
class RemoteFile:
    name: str
    web_url: str
    etag: str | None
    drive_id: str
    item_id: str
    download_url: str | None


class SharePointClient:
    """Read and publish decision records in SharePoint document libraries through Graph."""

    def __init__(self, token: str | None = None) -> None:
        self.token_from_az = not token and not os.environ.get(TOKEN_ENV[GRAPH_RESOURCE]) and not (
            os.environ.get("IDENTITY_ENDPOINT") and os.environ.get("IDENTITY_HEADER")
        )
        self.token = token or access_token(GRAPH_RESOURCE)
        self.base = graph_base()

    def files_call(self, method: str, url: str, **kwargs: Any) -> tuple[bytes, dict[str, str]]:
        """Calls on drives and shares; explain the Azure CLI's missing SharePoint scopes on 403."""
        try:
            return request(method, url, token=self.token, **kwargs)
        except RemoteError as exc:
            if self.token_from_az and " failed with 403" in str(exc):
                raise RemoteError(
                    f"{exc}\nThe Azure CLI's Microsoft Graph token has no Sites or Files scopes. Set ADRP_GRAPH_TOKEN "
                    "to a delegated token with Sites.Read.All (Sites.ReadWrite.All to publish), or run with a managed "
                    "identity granted Sites.Selected. See docs/PLATFORMS.md."
                ) from exc
            raise

    def files_json(self, method: str, url: str, payload: Any | None = None) -> Any:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        raw, _ = self.files_call(method, url, body=body, content_type="application/json" if body else None)
        return json.loads(raw) if raw else {}

    def resolve(self, url: str) -> dict[str, Any]:
        return self.files_json("GET", f"{self.base}/shares/{share_id(url.rstrip('/'))}/driveItem")

    def list_json(self, folder_url: str) -> list[RemoteFile]:
        folder = self.resolve(folder_url)
        if "folder" not in folder:
            raise RemoteError(f"{folder_url} is not a folder")
        drive_id = folder["parentReference"]["driveId"]
        url = f"{self.base}/drives/{drive_id}/items/{folder['id']}/children?$top=200"
        files: list[RemoteFile] = []
        while url:
            page = self.files_json("GET", url)
            for item in page.get("value", []):
                if "file" in item and item.get("name", "").lower().endswith(".json"):
                    files.append(
                        RemoteFile(
                            name=item["name"],
                            web_url=item["webUrl"],
                            etag=item.get("eTag"),
                            drive_id=drive_id,
                            item_id=item["id"],
                            download_url=item.get("@microsoft.graph.downloadUrl"),
                        )
                    )
            url = page.get("@odata.nextLink")
        return sorted(files, key=lambda item: item.name)

    def download(self, item: RemoteFile) -> bytes:
        if item.download_url:
            raw, _ = request("GET", item.download_url, accept_json=False)
            return raw
        raw, _ = self.files_call(
            "GET", f"{self.base}/drives/{item.drive_id}/items/{item.item_id}/content", accept_json=False
        )
        return raw

    def upload(self, folder_url: str, name: str, content: bytes) -> dict[str, Any]:
        folder = self.resolve(folder_url)
        drive_id = folder["parentReference"]["driveId"]
        path = urllib.parse.quote(name)
        raw, _ = self.files_call(
            "PUT",
            f"{self.base}/drives/{drive_id}/items/{folder['id']}:/{path}:/content?@microsoft.graph.conflictBehavior=fail",
            body=content,
            content_type="application/json",
        )
        item = json.loads(raw)
        item.setdefault("parentReference", {}).setdefault("driveId", drive_id)
        return item

    def apply_retention_label(self, drive_id: str, item_id: str, label: str) -> dict[str, Any]:
        return self.files_json("PATCH", f"{self.base}/drives/{drive_id}/items/{item_id}/retentionLabel", {"name": label})

    def retention_label(self, drive_id: str, item_id: str) -> dict[str, Any] | None:
        """The Purview retention label on an item, or None when it carries none."""
        try:
            label = self.files_json("GET", f"{self.base}/drives/{drive_id}/items/{item_id}/retentionLabel")
        except RemoteError as exc:
            if " failed with 404" in str(exc):
                return None
            raise
        return label if label.get("name") else None

    def me(self) -> dict[str, Any]:
        return request_json("GET", f"{self.base}/me?$select=id,userPrincipalName,displayName", token=self.token)

    def member_of(self, group_ids: list[str]) -> list[str]:
        result = request_json(
            "POST", f"{self.base}/me/checkMemberGroups", token=self.token, payload={"groupIds": group_ids}
        )
        return list(result.get("value", []))

    def organization_id(self) -> str | None:
        result = request_json("GET", f"{self.base}/organization?$select=id", token=self.token)
        values = result.get("value", [])
        return values[0]["id"] if values else None


def keyvault_url(kid: str, operation: str = "") -> str:
    parsed = urllib.parse.urlparse(kid)
    insecure = {host.strip() for host in os.environ.get("ADRP_KEYVAULT_INSECURE_HOSTS", "").split(",") if host.strip()}
    if parsed.scheme != "https" and parsed.netloc not in insecure:
        raise RemoteError("Key Vault key ids must use https")
    suffix = f"/{operation}" if operation else ""
    return f"{kid.rstrip('/')}{suffix}?api-version={KEYVAULT_API}"


def keyvault_sign(kid: str, digest: bytes, token: str | None = None) -> bytes:
    token = token or access_token(VAULT_RESOURCE)
    value = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    result = request_json("POST", keyvault_url(kid, "sign"), token=token, payload={"alg": "RS256", "value": value})
    signature = result.get("value")
    if not isinstance(signature, str):
        raise RemoteError("Key Vault returned no signature")
    return base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))


def keyvault_key(kid: str, token: str | None = None) -> dict[str, Any]:
    token = token or access_token(VAULT_RESOURCE)
    return request_json("GET", keyvault_url(kid), token=token)
