import base64
import hashlib
import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
from pathlib import Path
from typing import Any

from test_cli import draft_record
from test_governance import spine, statute

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "src" / "adrp" / "cli.py"
AS_OF = "2026-10-02T12:00:00Z"
SCOPE = "customer platform"
USER = "ratifier@contoso.example"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def probable_prime(bits: int, rng: random.Random) -> int:
    while True:
        candidate = rng.getrandbits(bits) | (1 << (bits - 1)) | 1
        if all(candidate % p for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)):
            d, r = candidate - 1, 0
            while d % 2 == 0:
                d, r = d // 2, r + 1
            for _ in range(16):
                x = pow(rng.randrange(2, candidate - 1), d, candidate)
                if x in (1, candidate - 1):
                    continue
                for _ in range(r - 1):
                    x = pow(x, 2, candidate)
                    if x == candidate - 1:
                        break
                else:
                    break
            else:
                return candidate


def rsa_key(seed: int) -> tuple[int, int, int]:
    rng = random.Random(seed)
    e = 65537
    while True:
        p, q = probable_prime(512, rng), probable_prime(512, rng)
        phi = (p - 1) * (q - 1)
        if p != q and phi % e:
            return p * q, e, pow(e, -1, phi)


class FakeAzure:
    """Just enough of Microsoft Graph and Key Vault to exercise ADRP end to end."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}  # web url -> bytes
        self.labels: dict[str, str] = {}
        self.folders: dict[str, str] = {}
        self.items: dict[str, str] = {}
        self.groups = {"grp-security"}
        self.user = USER
        self.graph_auth: set[str] = set()
        self.exchanges: list[dict[str, list[str]]] = []
        n, e, d = rsa_key(7)
        self.key = {"n": n, "e": e, "d": d}
        handler = self.handler()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.kid = f"{self.base}/keys/adrp/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()

    def env(self) -> dict[str, str]:
        host = self.base.removeprefix("http://")
        return {
            "ADRP_GRAPH_BASE": f"{self.base}/v1.0",
            "ADRP_GRAPH_TOKEN": "graph-token",
            "ADRP_KEYVAULT_TOKEN": "vault-token",
            "ADRP_KEYVAULT_INSECURE_HOSTS": host,
        }

    def handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def reply(self, payload: Any, status: int = 200, raw: bytes | None = None) -> None:
                body = raw if raw is not None else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def body(self) -> bytes:
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def item_id(self, url: str) -> str:
                return hashlib.sha256(url.encode()).hexdigest()[:16]

            def do_GET(self) -> None:
                path = urllib.parse.unquote(self.path.split("?")[0])
                prefix = "/v1.0/drives/drive1/items/"
                if path.startswith("/v1.0/"):
                    fake.graph_auth.add(self.headers.get("Authorization", ""))
                if path == "/msi":
                    resource = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["resource"][0]
                    ok = self.headers.get("X-IDENTITY-HEADER") == "msi-secret"
                    self.reply({"access_token": f"mi:{resource}"} if ok else {"error": "header"}, 200 if ok else 401)
                    return
                if self.label_get(path):
                    return
                if path.startswith("/v1.0/shares/u!"):
                    token = path.split("/")[3][2:]
                    url = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
                    fake.folders[self.item_id(url)] = url
                    self.reply({"id": self.item_id(url), "folder": {}, "parentReference": {"driveId": "drive1"}, "webUrl": url})
                elif path.startswith(prefix) and path.endswith("/children"):
                    folder = fake.folders[path[len(prefix):-len("/children")]]
                    items = []
                    for url, content in sorted(fake.files.items()):
                        if url.rsplit("/", 1)[0] == folder:
                            fake.items[self.item_id(url)] = url
                            items.append({
                                "id": self.item_id(url),
                                "name": url.rsplit("/", 1)[1],
                                "file": {},
                                "webUrl": url,
                                "eTag": f'"{hashlib.sha256(content).hexdigest()[:8]}"',
                                "@microsoft.graph.downloadUrl": f"{fake.base}/download/{self.item_id(url)}",
                            })
                    self.reply({"value": items})
                elif path.startswith("/download/"):
                    self.reply(None, raw=fake.files[fake.items[path.rsplit("/", 1)[1]]])
                elif path == "/v1.0/me":
                    self.reply({"id": "oid-1", "userPrincipalName": fake.user, "displayName": "Ratifier"})
                elif path == "/v1.0/organization":
                    self.reply({"value": [{"id": "tenant-1"}]})
                elif path == "/keys/adrp/v1":
                    key = fake.key
                    size = (key["n"].bit_length() + 7) // 8
                    self.reply({"key": {"kid": fake.kid, "kty": "RSA", "n": b64url(key["n"].to_bytes(size, "big")), "e": b64url(key["e"].to_bytes(3, "big"))}})
                else:
                    self.reply({"error": path}, 404)

            def do_POST(self) -> None:
                path = self.path.split("?")[0]
                if path == "/records-tenant/oauth2/v2.0/token":
                    form = urllib.parse.parse_qs(self.body().decode())
                    fake.exchanges.append(form)
                    proof = form.get("client_assertion") == ["mi:api://AzureADTokenExchange"] or form.get("client_secret") == ["s3cret"]
                    trusted = proof and form["client_id"] == ["adrp-app"]
                    self.reply({"access_token": "federated-graph"} if trusted else {"error": "invalid_client"}, 200 if trusted else 401)
                    return
                payload = json.loads(self.body() or b"{}")
                if path == "/v1.0/me/checkMemberGroups":
                    self.reply({"value": [group for group in payload["groupIds"] if group in fake.groups]})
                elif path == "/keys/adrp/v1/sign":
                    if self.headers.get("Authorization") != "Bearer vault-token":
                        self.reply({"error": "auth"}, 401)
                        return
                    digest = base64.urlsafe_b64decode(payload["value"] + "==")
                    key = fake.key
                    size = (key["n"].bit_length() + 7) // 8
                    info = bytes.fromhex("3031300d060960864801650304020105000420") + digest
                    encoded = b"\x00\x01" + b"\xff" * (size - len(info) - 3) + b"\x00" + info
                    signature = pow(int.from_bytes(encoded, "big"), key["d"], key["n"]).to_bytes(size, "big")
                    self.reply({"kid": fake.kid, "value": b64url(signature)})
                else:
                    self.reply({"error": path}, 404)

            def do_PUT(self) -> None:
                path = urllib.parse.unquote(self.path.split("?")[0])
                folder_id, name = path[len("/v1.0/drives/drive1/items/"):].removesuffix(":/content").split(":/", 1)
                url = f"{fake.folders[folder_id]}/{name}"
                if url in fake.files:
                    self.reply({"error": "exists"}, 409)
                    return
                fake.files[url] = self.body()
                fake.items[self.item_id(url)] = url
                self.reply({"id": self.item_id(url), "webUrl": url, "eTag": '"1"'}, 201)

            def do_PATCH(self) -> None:
                path = urllib.parse.unquote(self.path.split("?")[0])
                item = path[len("/v1.0/drives/drive1/items/"):-len("/retentionLabel")]
                name = json.loads(self.body())["name"]
                if name == "Missing label":
                    self.reply({"error": {"code": "notSupported"}}, 400)
                    return
                fake.labels[fake.items[item]] = name
                self.reply({"name": name})

            def label_get(self, path: str) -> bool:
                prefix, suffix = "/v1.0/drives/drive1/items/", "/retentionLabel"
                if not (path.startswith(prefix) and path.endswith(suffix)):
                    return False
                name = fake.labels.get(fake.items.get(path[len(prefix):-len(suffix)], ""))
                if name:
                    self.reply({"name": name, "retentionSettings": {"isRecordLocked": True}})
                else:
                    self.reply({"error": {"code": "itemNotFound"}}, 404)
                return True

        return Handler


class PlatformTest(unittest.TestCase):
    def setUp(self) -> None:
        self.azure = FakeAzure()
        self.addCleanup(self.azure.close)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.decisions = self.root / "decisions"
        self.security = f"{self.azure.base}/sites/security/Decisions"
        self.business = f"{self.azure.base}/sites/business/Decisions"

    def run_cli(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=ROOT,
            text=True,
            input=stdin,
            capture_output=True,
            check=False,
            env={**os.environ, **self.azure.env()},
        )

    def ok(self, *args: str) -> Any:
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout) if result.stdout.strip() else None

    def draft(self, decision_id: str, governance: dict[str, Any], **autonomy: list[str]) -> dict[str, Any]:
        record = draft_record()
        record["decision_id"] = decision_id
        record["record_id"] = str(uuid.uuid4())
        record["context"]["scope"] = [SCOPE]
        record["lifecycle"]["expires_at"] = "2027-10-01T00:00:00Z"
        record["autonomy"] = {"proceed": autonomy.get("proceed", []), "always_ask": [], "never": autonomy.get("never", [])}
        record["governance"] = governance
        return record

    def ratify(self, record: dict[str, Any], *extra: str, output: Path | None = None, confirmed_by: str = "independent reviewer") -> subprocess.CompletedProcess[str]:
        draft = self.root / "decision-drafts" / f"{record['decision_id']}-{uuid.uuid4()}.json"
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text(json.dumps(record), encoding="utf-8")
        output = output or self.decisions / f"{record['decision_id']}.v001.json"
        return self.run_cli(
            "ratify", "--target", str(draft), "--output", str(output),
            "--confirmed-by", confirmed_by, "--approval-meaning", "Approved.",
            "--context-fingerprint", "sha256:" + "a" * 64, "--confirm-execution-contract",
            "--ratifier-domain", "audit", "--timestamp", "2026-10-01T08:00:00Z", *extra,
        )

    def registry(self, policy: dict[str, Any] | None = None) -> dict[str, Any]:
        value = spine()
        authorities = value["registry"]["authorities"]
        authorities[1]["sources"] = [self.security]
        authorities[1]["ratifier_group"] = "grp-security"
        authorities[2]["sources"] = [self.business]
        if policy:
            value["registry"]["ratification_policy"] = policy
        return value

    def constitution(self, *extra: str, policy: dict[str, Any] | None = None) -> None:
        for record in (
            self.draft("SPINE-001", self.registry(policy)),
            self.draft("CONST-001", {"kind": "constitution", "altitude": "organisation", "authority_domain": "board", "topics": ["agent autonomy"], "derives_from": ["SPINE-001"]}),
        ):
            result = self.ratify(record, *extra, confirmed_by=USER if extra else "independent reviewer")
            self.assertEqual(result.returncode, 0, result.stderr)

    def publish_remote(self, folder: str, record: dict[str, Any]) -> None:
        self.azure.files[f"{folder}/{record['decision_id']}.json"] = json.dumps(record).encode()

    def remote_ratified(self, record: dict[str, Any]) -> dict[str, Any]:
        output = self.root / "remote" / f"{uuid.uuid4()}.json"
        result = self.ratify(record, output=output)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(output.read_text())

    def test_pull_imports_registered_sources_and_detects_change(self) -> None:
        self.constitution()
        security = self.remote_ratified(self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"]), never=["Disable MFA"]))
        trespass = self.remote_ratified(self.draft("BIZ-001", statute("business", ["identity"], ["CONST-001"])))
        self.publish_remote(self.security, security)
        self.publish_remote(self.business, trespass)
        self.azure.files[f"{self.security}/notes.json"] = b'{"hello": "world"}'
        destination = self.decisions / "imported"
        common = ["pull", "--registry", str(self.decisions), "--destination", str(destination), "--as-of", AS_OF]

        planned = self.ok(*common, "--dry-run")
        self.assertEqual(planned["summary"], {"would_import": 2, "skipped": 1})
        self.assertFalse(destination.exists())

        accept = ["--confirm-scope", "--accept-authority", "--acceptance-basis", "Registered source", "--accepted-by", "platform owner"]
        pulled = self.ok(*common, *accept)
        by_id = {item.get("decision_id"): item for item in pulled["results"]}
        self.assertEqual(by_id["SEC-001"]["local_disposition"], "accepted")
        self.assertEqual(by_id["BIZ-001"]["local_disposition"], "needs_review")
        self.assertIn("void: topic identity is enumerated to security", by_id["BIZ-001"]["standing"]["reasons"])
        self.assertEqual(json.loads((destination / "SEC-001" / "v001.json").read_bytes()), security)

        outcome = self.ok("autonomy", str(self.decisions), "--scope", SCOPE, "--action", "Disable MFA", "--as-of", AS_OF)
        self.assertEqual(outcome["outcome"], "NEVER")
        self.assertEqual(self.ok(*common)["summary"], {"unchanged": 2, "skipped": 1})

        self.azure.files[f"{self.security}/SEC-001.json"] = json.dumps(security, indent=4).encode()
        changed = self.run_cli(*common)
        self.assertEqual(changed.returncode, 1)
        self.assertEqual(json.loads(changed.stdout)["summary"]["conflict"], 1)

        security["title"] = "Silently edited upstream"
        self.publish_remote(self.security, security)
        tampered = json.loads(self.run_cli(*common).stdout)
        rejected = next(item for item in tampered["results"] if item["status"] == "rejected")
        self.assertIn("fingerprint", rejected["reason"])

        rogue = self.run_cli(*common, "--source", f"{self.azure.base}/sites/marketing")
        self.assertEqual(rogue.returncode, 2)
        self.assertIn("not a registered source", rogue.stderr)

    def test_discover_classifies_work_iq_and_m365_hits(self) -> None:
        self.constitution()
        hits = self.root / "hits.json"
        hits.write_text(json.dumps({"value": [
            {"webUrl": f"{self.security}/SEC-001.json", "name": "SEC-001.json"},
            {"url": "https://contoso.sharepoint.com/sites/marketing/policy.docx", "title": "Marketing policy"},
            f"{self.business}/",
        ]}))
        result = self.ok("discover", "--registry", str(self.decisions), "--candidates-file", str(hits), "--as-of", AS_OF)
        statuses = [(item["status"], item.get("authority")) for item in result["candidates"]]
        self.assertEqual(statuses, [("registered_candidate", "security"), ("unregistered", None), ("registered_candidate", "business")])
        self.assertIn("adrp pull", result["candidates"][0]["next"])
        lookalike = self.ok("discover", "--registry", str(self.decisions), "--candidate", f"{self.security}-evil/SEC-001.json", "--as-of", AS_OF)
        self.assertEqual(lookalike["candidates"][0]["status"], "unregistered")
        encoded = self.security.replace("http://127.0.0.1", "HTTP://127.0.0.1").replace("Decisions", "Decisions%20") + "/x.json?web=1"
        self.azure.files.clear()
        self.assertEqual(self.ok("discover", "--registry", str(self.decisions), "--candidate", encoded.replace("%20", ""), "--as-of", AS_OF)["candidates"][0]["status"], "registered_candidate")

    def test_pull_from_registered_local_folder_writes_sidecar_before_snapshot(self) -> None:
        mirror = self.root / "mirror" / "security"
        mirror.mkdir(parents=True)
        self.security = mirror.as_uri()
        self.constitution()
        record = self.remote_ratified(self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"])))
        (mirror / "SEC-001.json").write_text(json.dumps(record))
        destination = self.decisions / "imported"
        result = self.ok("pull", "--registry", str(self.decisions), "--destination", str(destination), "--authority", "security", "--as-of", AS_OF)
        imported = result["results"][0]
        self.assertEqual((imported["status"], imported["standing"]["standing"]), ("imported", "granted"))
        self.assertEqual(imported["local_disposition"], "needs_review")
        self.assertEqual(json.loads((destination / "SEC-001" / "v001.source.json").read_text())["source_uri"], f"{self.security}/SEC-001.json")

        # An interrupted import leaves only the sidecar; the next pull imports again instead of reporting unchanged.
        (destination / "SEC-001" / "v001.json").unlink()
        again = self.ok("pull", "--registry", str(self.decisions), "--destination", str(destination), "--authority", "security", "--as-of", AS_OF)
        self.assertEqual(again["results"][0]["status"], "imported")
        self.assertTrue((destination / "SEC-001" / "v001.json").exists())

        # A meta-spine is never accepted through a pull, even with every acceptance flag.
        (mirror / "SPINE-001.json").write_text((self.decisions / "SPINE-001.v001.json").read_text())
        spine_pull = self.ok(
            "pull", "--registry", str(self.decisions), "--destination", str(self.root / "elsewhere"), "--authority", "security",
            "--confirm-scope", "--accept-authority", "--acceptance-basis", "b", "--accepted-by", "a", "--as-of", AS_OF,
        )
        spine_result = next(item for item in spine_pull["results"] if item.get("decision_id") == "SPINE-001")
        self.assertNotEqual(spine_result.get("local_disposition"), "accepted")

    def test_pull_judges_a_record_with_its_ancestor_from_the_same_batch(self) -> None:
        mirror = self.root / "mirror" / "security"
        mirror.mkdir(parents=True)
        self.security = mirror.as_uri()
        self.constitution()
        parent = self.remote_ratified(self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"])))
        child = self.remote_ratified(self.draft("SEC-002", statute("security", ["identity"], ["SEC-001"])))
        # The child sorts first, so it is fetched before its ancestor.
        (mirror / "a-SEC-002.json").write_text(json.dumps(child))
        (mirror / "b-SEC-001.json").write_text(json.dumps(parent))
        destination = self.decisions / "imported"
        flags = ("--confirm-scope", "--accept-authority", "--acceptance-basis", "registered", "--accepted-by", "owner", "--as-of", AS_OF)
        base = ("pull", "--registry", str(self.decisions), "--destination", str(destination), "--authority", "security")
        # The registry's own meta-spine, published alongside, is already held locally.
        (mirror / "c-SPINE-001.json").write_text((self.decisions / "SPINE-001.v001.json").read_text())
        preview = self.ok(*base, "--dry-run", *flags)
        self.assertEqual(preview["results"][-1]["status"], "unchanged")
        preview["results"].pop()
        self.assertEqual([item["standing"]["standing"] for item in preview["results"]], ["granted", "granted"])
        pulled = self.ok(*base, *flags)
        self.assertEqual(
            [(item["decision_id"], item.get("local_disposition", item["status"])) for item in pulled["results"]],
            [("SEC-002", "accepted"), ("SEC-001", "accepted"), ("SPINE-001", "unchanged")],
        )
        self.assertFalse((destination / "SPINE-001").exists())

    def test_pull_with_federated_cross_tenant_token(self) -> None:
        self.constitution()
        self.publish_remote(self.security, self.remote_ratified(self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"]))))
        env = {**os.environ, **self.azure.env(), "IDENTITY_ENDPOINT": f"{self.azure.base}/msi", "IDENTITY_HEADER": "msi-secret",
               "ADRP_GRAPH_CLIENT_ID": "adrp-app", "ADRP_GRAPH_TENANT_ID": "records-tenant", "ADRP_LOGIN_BASE": self.azure.base}
        env.pop("ADRP_GRAPH_TOKEN")
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "pull", "--registry", str(self.decisions), "--destination", str(self.decisions / "imported"),
             "--authority", "security", "--dry-run", "--as-of", AS_OF],
            cwd=ROOT, text=True, capture_output=True, check=False, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["summary"], {"would_import": 1})
        self.assertEqual(self.azure.graph_auth, {"Bearer federated-graph"})
        self.assertEqual(self.azure.exchanges[0]["scope"], ["https://graph.microsoft.com/.default"])

        # Where federation is impossible (for example a Foundry agent identity across tenants), a secret works instead.
        for name in ("IDENTITY_ENDPOINT", "IDENTITY_HEADER"):
            env.pop(name)
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "pull", "--registry", str(self.decisions), "--destination", str(self.decisions / "imported"),
             "--authority", "security", "--dry-run", "--as-of", AS_OF],
            cwd=ROOT, text=True, capture_output=True, check=False, env={**env, "ADRP_GRAPH_CLIENT_SECRET": "s3cret"},
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertNotIn("client_assertion", self.azure.exchanges[-1])

    def test_identity_signature_policy_and_publish(self) -> None:
        jwk = self.ok("keys", "export", "--key-id", self.azure.kid)
        policy = {"identity": "entra", "signature": "required", "signing_keys": [jwk], "record_label": "ISEE Decision Record"}
        signed = ["--verify-identity", "entra", "--sign-key", self.azure.kid]
        self.constitution(*signed, "--ratifier-domain", "business", policy=policy)
        with_registry = [*signed, "--registry", str(self.decisions)]

        record = self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"]), never=["Disable MFA"])
        unregistered = self.ratify(record, *with_registry, confirmed_by=USER)
        self.assertIn("--ratifier-domain audit is not a registered authority or court", unregistered.stderr)
        result = self.ratify(record, *with_registry, "--ratifier-domain", "Business", confirmed_by=USER)
        self.assertEqual(result.returncode, 0, result.stderr)
        ratified = json.loads((self.decisions / "SEC-001.v001.json").read_text())
        self.assertEqual(ratified["ratification"]["identity"]["group_id"], None)
        self.assertTrue(ratified["ratification"]["signature_ref"].startswith("jws:"))

        missing = self.ratify(self.draft("SEC-002", statute("security", ["secrets"], ["CONST-001"])), "--registry", str(self.decisions), confirmed_by=USER)
        self.assertIn("requires --verify-identity entra", missing.stderr)
        impostor = self.ratify(self.draft("SEC-003", statute("security", ["secrets"], ["CONST-001"])), *with_registry, confirmed_by="someone@else")
        self.assertIn("signed-in Entra user", impostor.stderr)

        business = self.draft("BIZ-001", statute("business", ["pricing"], ["CONST-001"]))
        by_security = ["--verify-identity", "entra", "--sign-key", self.azure.kid, "--registry", str(self.decisions)]
        self.azure.groups.clear()
        outsider = self.ratify(business, *by_security, "--ratifier-domain", "security", confirmed_by=USER)
        self.assertIn("not in the security ratifier group", outsider.stderr)
        self.azure.groups.add("grp-security")
        member = self.ratify(business, *by_security, "--ratifier-domain", "security", output=self.decisions / "BIZ-001.json", confirmed_by=USER)
        self.assertEqual(member.returncode, 0, member.stderr)
        self.assertEqual(json.loads((self.decisions / "BIZ-001.json").read_text())["ratification"]["identity"]["group_id"], "grp-security")

        unsigned = self.draft("SEC-006", statute("security", ["secrets"], ["CONST-001"]))
        self.assertEqual(self.ratify(unsigned, output=self.decisions / "SEC-006.json").returncode, 0)
        tampered = json.loads((self.decisions / "SEC-001.v001.json").read_text())
        tampered["ratification"]["approval_meaning"] = "Approved for everything."
        (self.decisions / "SEC-001.v001.json").write_text(json.dumps(tampered))

        resolution = self.ok("resolve", str(self.decisions), "--scope", SCOPE, "--as-of", AS_OF)
        reasons = {item["decision_id"]: item["reasons"] for item in resolution["excluded"]}
        self.assertIn("invalid signature: signature does not verify", reasons["SEC-001"])
        self.assertIn("identity not verified: the ratifier has no Entra identity", reasons["SEC-006"])
        self.assertIn("ratifier domain audit is not a registered authority or court", reasons["SEC-006"])
        self.assertIn("unsigned: the ratification policy requires a Key Vault signature", reasons["SEC-006"])
        self.assertIn("BIZ-001", {item["decision_id"] for item in resolution["active"]})
        signatures = self.run_cli("verify-signatures", str(self.decisions), "--registry", str(self.decisions), "--as-of", AS_OF)
        self.assertEqual(signatures.returncode, 1)

        published = self.ok("publish", "--target", str(self.decisions / "BIZ-001.json"), "--registry", str(self.decisions))
        self.assertEqual(published["web_url"], f"{self.business}/BIZ-001.v001.json")
        self.assertEqual(self.azure.labels[published["web_url"]], "ISEE Decision Record")
        self.assertEqual(self.azure.files[published["web_url"]], (self.decisions / "BIZ-001.json").read_bytes())
        mislabelled = self.run_cli("publish", "--target", str(self.decisions / "CONST-001.v001.json"), "--registry", str(self.decisions), "--label", "Missing label")
        self.assertEqual(mislabelled.returncode, 2)
        self.assertIn("uploaded http", mislabelled.stderr)
        self.assertIn("could not apply retention label 'Missing label'", mislabelled.stderr)

        # Pull only trusts governed records that carry the policy's Purview label.
        raw = self.azure.files[published["web_url"]]
        self.azure.files[f"{self.business}/BIZ-001.unlabelled.json"] = raw
        self.azure.files[f"{self.business}/BIZ-001.other.json"] = raw
        self.azure.labels[f"{self.business}/BIZ-001.other.json"] = "General"
        pulled = json.loads(self.run_cli(
            "pull", "--registry", str(self.decisions), "--destination", str(self.root / "pulled"),
            "--authority", "business", "--dry-run", "--as-of", AS_OF,
        ).stdout)
        by_url = {item["source_uri"].rsplit("/", 1)[1]: item for item in pulled["results"]}
        # The correctly labelled copy is the record published from this registry, so it is already held.
        self.assertEqual(by_url["BIZ-001.v001.json"]["status"], "unchanged")
        self.assertEqual(by_url["BIZ-001.unlabelled.json"]["status"], "rejected")
        self.assertIn("no Purview retention label", by_url["BIZ-001.unlabelled.json"]["reason"])
        self.assertIn("labelled 'General'", by_url["BIZ-001.other.json"]["reason"])

        refused = self.run_cli("publish", "--target", str(self.decisions / "SEC-006.json"), "--registry", str(self.decisions))
        self.assertIn("ratification policy", refused.stderr)

        # A new meta-spine version must satisfy the policy of the one it replaces.
        takeover = self.draft("SPINE-001", self.registry({"identity": "asserted", "signature": "none", "signing_keys": [], "record_label": None}))
        takeover["record_version"] = 2
        self.assertEqual(self.ratify(takeover, "--ratifier-domain", "security", output=self.decisions / "SPINE-001.v002.json").returncode, 0)
        resolution = self.run_cli("resolve", str(self.decisions), "--scope", SCOPE, "--as-of", AS_OF)
        self.assertIn("is not ratified under the policy of v1", resolution.stdout)
        blocked = json.loads(self.run_cli("autonomy", str(self.decisions), "--scope", SCOPE, "--action", "Rotate keys", "--as-of", AS_OF).stdout)
        self.assertEqual(blocked["outcome"], "UNRESOLVED")

    def test_service_speaks_foundry_invocations_and_mcp(self) -> None:
        self.constitution()
        self.assertEqual(self.ratify(self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"]), never=["Disable MFA"])).returncode, 0)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT), "serve", "--decisions", str(self.decisions), "--port", str(port),
             "--ledger", str(self.root / "serve.jsonl")],
            cwd=ROOT,
            env={**os.environ, **self.azure.env(), "ADRP_SERVE_API_KEY": "secret"},
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(process.kill)
        base = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"{base}/readiness") as response:
                    self.assertEqual(json.loads(response.read())["status"], "ready")
                break
            except OSError:
                time.sleep(0.05)

        def post(path: str, payload: Any, key: str | None = "secret") -> tuple[int, Any]:
            headers = {"Content-Type": "application/json", **({"x-api-key": key} if key else {})}
            request = urllib.request.Request(f"{base}{path}", data=json.dumps(payload).encode(), headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request) as response:
                    body = response.read()
                    return response.status, json.loads(body) if body else None
            except urllib.error.HTTPError as exc:
                with exc:
                    return exc.code, json.loads(exc.read() or b"null")

        self.assertEqual(post("/invocations", {"operation": "tools"}, key=None)[0], 401)
        # An unauthorised body must not be parsed as the next request on a kept-alive connection.
        with socket.create_connection(("127.0.0.1", port)) as raw:
            raw.sendall(b"POST /mcp HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\n{}GET /liveness HTTP/1.1\r\nHost: x\r\n\r\n")
            raw.settimeout(5)
            received = b""
            while chunk := raw.recv(4096):
                received += chunk
        self.assertIn(b"401", received)
        self.assertNotIn(b"400", received)
        status, decision = post("/invocations", {"operation": "autonomy", "scope": SCOPE, "action": "Disable MFA"})
        self.assertEqual((status, decision["outcome"]), (200, "NEVER"))
        self.assertTrue(decision["matches"]["never"][0]["record_fingerprint"].startswith("sha256:"))
        self.assertEqual(post("/invocations", {"operation": "autonomy", "scope": SCOPE, "action": "Disable MFA", "as_of": "2020-01-01T00:00:00Z"})[0], 400)
        self.assertTrue(post("/invocations", {"operation": "resolve", "scope": SCOPE, "as_of": AS_OF})[1]["hypothetical"])
        self.assertEqual(post("/mcp", [])[1]["error"]["code"], -32600)
        self.assertEqual(post("/invocations", {"operation": "autonomy", "scope": SCOPE})[0], 400)
        self.assertEqual(post("/invocations", {"operation": "registry"})[1]["registry"], "SPINE-001")

        status, init = post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(post("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})[0], 202)
        tools = post("/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})[1]["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools}, {"adrp_resolve", "adrp_autonomy", "adrp_registry", "adrp_discover", "adrp_report"})
        self.assertFalse(next(tool for tool in tools if tool["name"] == "adrp_report")["annotations"]["readOnlyHint"])
        call = post("/mcp", {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "adrp_autonomy", "arguments": {"scope": SCOPE, "action": "Deploy"}}})[1]
        self.assertEqual(call["result"]["structuredContent"]["outcome"], "UNRESOLVED")
        reported = post("/mcp", {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "adrp_report", "arguments": {
            "answer_id": decision["answer_id"], "status": "declined", "detail": "told the user no"}}})[1]
        self.assertTrue(reported["result"]["structuredContent"]["self_reported"])
        process.terminate()
        self.assertEqual(process.wait(timeout=5), 0)
        events = [json.loads(line) for line in (self.root / "serve.jsonl").read_text().splitlines()]
        never = next(event for event in events if event.get("answer_id") == decision["answer_id"] and event["event"] == "check")
        self.assertEqual((never["outcome"], never["decisions"], never["status"]), ("NEVER", ["SEC-001"], "answered"))
        self.assertTrue(never["records"][0].split("@")[1].startswith("sha256:"))
        report = next(event for event in events if event["event"] == "action")
        self.assertEqual((report["answer_id"], report["status"], report["self_reported"]), (decision["answer_id"], "declined", True))

        stdio = self.run_cli(
            "mcp", "--decisions", str(self.decisions),
            stdin="\n".join(json.dumps(message) for message in [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": [1]},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "adrp_resolve", "arguments": {"scope": SCOPE, "as_of": AS_OF}}},
            ]) + "\n",
        )
        replies = [json.loads(line) for line in stdio.stdout.splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [1, 9, 2])
        self.assertEqual(replies[1]["error"]["code"], -32602)
        self.assertEqual(replies[2]["result"]["structuredContent"]["summary"]["active_records"], 3)

    def test_service_answers_authzen_and_serves_acs_policies(self) -> None:
        self.constitution()
        record = self.draft("SEC-001", statute("security", ["identity"], ["CONST-001"]),
                            never=["Disable MFA"], proceed=["Read sign-in logs"])
        record["autonomy"]["always_ask"] = ["Reset a user's password"]
        self.assertEqual(self.ratify(record).returncode, 0)
        acs_map = self.root / "acs.json"
        acs_map.write_text(json.dumps({"policies": [{"tenant_id": "contoso", "policy_id": "helpdesk", "scope": SCOPE, "tools": {
            "disable_mfa": "Disable MFA", "read_logs": "Read sign-in logs",
            "reset_password": {"action": "Reset a user's password"}, "delete_tenant": "Delete the tenant"}}]}))
        routes = self.root / "routes.json"
        routes.write_text(json.dumps({"scope": SCOPE, "routes": {"DELETE /users/{userId}/mfa": "Disable MFA",
                                                                  "get /users/{userId}/sign-ins": {"action": "Read sign-in logs"}}}))
        envelope = self.ok("acs", "--decisions", str(self.decisions), "--policies", str(acs_map), "--tenant", "contoso", "--policy", "helpdesk")
        self.assertIn('tool_name_from: $.tool_call.name', envelope["manifest"])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT), "serve", "--decisions", str(self.decisions), "--port", str(port),
             "--ledger", str(self.root / "serve.jsonl"), "--acs-policies", str(acs_map), "--authzen-routes", str(routes)],
            cwd=ROOT, env={**os.environ, **self.azure.env(), "ADRP_SERVE_API_KEY": "secret"}, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(process.kill)
        base = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(f"{base}/liveness").close()
                break
            except OSError:
                time.sleep(0.05)

        def call(path: str, payload: Any = None, key: str | None = "secret", headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
            request = urllib.request.Request(
                f"{base}{path}", data=None if payload is None else json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {}), **(headers or {})},
                method="GET" if payload is None else "POST",
            )
            try:
                with urllib.request.urlopen(request) as response:
                    return response.status, dict(response.headers), response.read()
            except urllib.error.HTTPError as exc:
                with exc:
                    return exc.code, dict(exc.headers), exc.read()

        def ask(action: str, **extra: Any) -> dict[str, Any]:
            return {"subject": {"type": "agent", "id": "helpdesk-bot"}, "action": {"name": action},
                    "resource": {"type": "scope", "id": SCOPE}, **extra}

        # AuthZEN 1.0: only PROCEED is true; the context says why and whether a human may lift it.
        config = json.loads(call("/.well-known/authzen-configuration", key=None)[2])
        self.assertEqual(config["access_evaluation_endpoint"], f"{base}/access/v1/evaluation")
        self.assertEqual(call("/access/v1/evaluation", ask("Disable MFA"), key=None)[0], 401)
        status, headers, body = call("/access/v1/evaluation", ask("Disable MFA"), headers={"X-Request-ID": "req-7"})
        never = json.loads(body)
        self.assertEqual((status, headers.get("X-Request-ID"), never["decision"]), (200, "req-7", False))
        self.assertEqual((never["context"]["adrp"]["outcome"], never["context"]["adrp"]["decisions"]), ("NEVER", ["SEC-001"]))
        self.assertFalse(never["context"]["adrp"]["approval_required"])
        self.assertTrue(json.loads(call("/access/v1/evaluation", ask("Read sign-in logs"))[2])["decision"])
        batch = json.loads(call("/access/v1/evaluations", {
            **ask("ignored"), "evaluations": [{"action": {"name": "Read sign-in logs"}}, {"action": {"name": "Reset a user's password"}},
                                              {"action": {"name": "Disable MFA"}}],
            "options": {"evaluations_semantic": "deny_on_first_deny"}})[2])["evaluations"]
        self.assertEqual([item["context"]["adrp"]["outcome"] for item in batch], ["PROCEED", "ALWAYS_ASK"])
        self.assertTrue(batch[1]["context"]["adrp"]["approval_required"])
        self.assertEqual(call("/access/v1/evaluation", {"subject": {}, "resource": {"id": SCOPE}})[0], 400)
        # API gateways send the HTTP method and the route template; the route map names the governed action.
        def route(method: str, path: str) -> dict[str, Any]:
            return json.loads(call("/access/v1/evaluation", {"subject": {"type": "identity", "id": "alice"}, "action": {"name": method},
                                                            "resource": {"type": "route", "id": path, "properties": {"path": "/users/7/mfa"}}})[2])
        mfa = route("DELETE", "/users/{userId}/mfa")
        self.assertEqual((mfa["decision"], mfa["context"]["adrp"]["outcome"], mfa["context"]["adrp"]["route"]),
                         (False, "NEVER", "DELETE /users/{userId}/mfa"))
        self.assertTrue(route("GET", "/users/{userId}/sign-ins")["decision"])
        self.assertEqual(route("POST", "/users")["context"]["adrp"]["outcome"], "UNRESOLVED")

        # ACS remote policy contract v1: strong ETag over the exact bytes, 304 without a body.
        path = "/v1/tenants/contoso/policies/helpdesk"
        self.assertEqual(call(path, key=None)[0], 401)
        self.assertEqual(call("/v1/tenants/contoso/policies/other")[0], 404)
        status, headers, body = call(path)
        self.assertEqual((status, headers["Content-Type"]), (200, "application/json"))
        self.assertEqual(headers["ETag"], '"' + hashlib.sha256(body).hexdigest() + '"')
        self.assertEqual(call(path, headers={"If-None-Match": headers["ETag"]})[:3:2], (304, b""))
        policy = json.loads(body)
        self.assertEqual((policy["schema_version"], policy["tenant_id"], policy["policy_id"]), (1, "contoso", "helpdesk"))
        lease = datetime.fromisoformat(policy["expires_at"].replace("Z", "+00:00")) - datetime.fromisoformat(policy["issued_at"].replace("Z", "+00:00"))
        self.assertEqual(lease.total_seconds(), 900)
        verdicts = policy["bundles"]["adrp"]["data"][0]["document"]["tools"]
        self.assertEqual({name: verdict["decision"] for name, verdict in verdicts.items()},
                         {"disable_mfa": "deny", "read_logs": "allow", "reset_password": "escalate", "delete_tenant": "escalate"})
        self.assertEqual(verdicts["reset_password"]["approval"]["outcome"], "ALWAYS_ASK")
        self.assertTrue(verdicts["disable_mfa"]["evidence"]["artefact"].startswith("sha256:"))
        self.assertEqual(policy["manifest"], envelope["manifest"])

        process.terminate()
        self.assertEqual(process.wait(timeout=5), 0)
        events = [json.loads(line) for line in (self.root / "serve.jsonl").read_text().splitlines()]
        checked = next(event for event in events if event.get("outcome") == "NEVER")
        self.assertEqual((checked["tool"], checked["actor"]), ("authzen", "agent:helpdesk-bot"))

    def test_acs_revisions_are_stable_in_a_window_and_monotonic_across_changes(self) -> None:
        sys.path.insert(0, str(ROOT / "src"))
        from adrp import engines

        outcome = {"value": "PROCEED"}
        answer = lambda action, scope: {"outcome": outcome["value"], "matches": {"never": [], "always_ask": [], "proceed": []}}
        service = engines.AcsService({("t", "p"): {"tools": {"run": ("Run", SCOPE)}}}, answer)
        start = datetime.fromisoformat("2026-10-01T00:00:00+00:00")
        first = json.loads(service.envelope("t", "p", start))
        self.assertEqual(service.envelope("t", "p", start.replace(second=50)), service.envelope("t", "p", start))
        outcome["value"] = "NEVER"  # Intent changes mid-window: a new revision at once, below the next window's.
        changed = json.loads(service.envelope("t", "p", start.replace(minute=1)))
        later = json.loads(service.envelope("t", "p", start.replace(minute=4)))
        self.assertLess(first["revision"], changed["revision"])
        self.assertLess(changed["revision"], later["revision"])
        self.assertEqual(changed["bundles"]["adrp"]["data"][0]["document"]["tools"]["run"]["decision"], "deny")


if __name__ == "__main__":
    unittest.main()
