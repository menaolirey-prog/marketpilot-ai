"""Contract simulator for the Meta Graph and LinkedIn APIs. It publishes NOWHERE.

It accepts exactly the requests the adapters must send (paths, required fields, tokens, version
headers, upload-before-publish, Instagram containers that become FINISHED after polling) and
answers in the documented shapes, so the adapters can be tested end to end without accounts.
Failures can be injected to test retries. Every request is recorded (without tokens).
"""

import itertools
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from marketpilot.publishing.social import Reply

SIM_TOKEN = "SIMULADO"  # noqa: S105  # pragma: allowlist secret -- the only token the simulator accepts
SIM_PAGE, SIM_IG, SIM_PERSON, SIM_ORG = (
    "910000000000001",
    "178400000000001",
    "sim-person",
    "90000001",
)


@dataclass
class Simulator:
    graph_version: str = "v23.0"
    linkedin_version: str = "202510"
    fail_next: list[tuple[int, Any]] = field(default_factory=list)  # (status, body) to return next
    container_polls: int = 2  # Instagram containers report IN_PROGRESS this many times
    calls: list[tuple[str, str]] = field(default_factory=list)
    posts: list[dict[str, Any]] = field(default_factory=list)
    _ids: Any = field(default_factory=lambda: itertools.count(1))
    _containers: dict[str, dict[str, Any]] = field(default_factory=dict)
    _uploads: set[str] = field(default_factory=set)
    _reels: dict[str, bool] = field(default_factory=dict)

    def __call__(self, method: str, url: str, *, headers: Mapping[str, str] | None = None,
                 params: Mapping[str, Any] | None = None, json_body: Any = None,
                 form: Mapping[str, Any] | None = None, data: bytes | None = None) -> Reply:  # fmt: skip
        parts = urlsplit(url)
        self.calls.append((method, f"{parts.hostname}{parts.path}"))
        if self.fail_next:
            status, body = self.fail_next.pop(0)
            return Reply(status, body)
        args: dict[str, Any] = {
            **dict(parse_qsl(parts.query)),
            **dict(params or {}),
            **dict(form or {}),
        }
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        if data is not None and headers.get("content-type", "").startswith("multipart/form-data"):
            args.update(_multipart_fields(data, headers["content-type"]))
        if parts.hostname in ("graph.facebook.com", "rupload.facebook.com"):
            return self._graph(method, parts.hostname, parts.path, args, headers, data)
        if parts.hostname in ("api.linkedin.com", "www.linkedin.com"):
            return self._linkedin(method, parts.path, args, headers, json_body, data)
        return Reply(404, {"error": {"message": "unknown host", "code": 803}})

    def _id(self) -> str:
        return str(1_000_000 + next(self._ids))

    # ---- Graph -------------------------------------------------------------------------------
    def _graph(self, method: str, host: str, path: str, a: dict[str, Any], h: dict[str, str],
               data: bytes | None) -> Reply:  # fmt: skip
        def err(msg: str, code: int = 100, status: int = 400) -> Reply:
            return Reply(
                status, {"error": {"message": msg, "type": "OAuthException", "code": code}}
            )

        if host == "rupload.facebook.com":
            video_id = path.rsplit("/", 1)[-1]
            if h.get("authorization") != f"OAuth {SIM_TOKEN}" or video_id not in self._reels:
                return err("invalid upload", 190, 401)
            if not data or h.get("file_size") != str(len(data)) or h.get("offset") != "0":
                return err("bad upload headers")
            self._reels[video_id] = True
            return Reply(200, {"success": True})
        prefix = f"/{self.graph_version}/"
        if not path.startswith(prefix):
            return err("unsupported version", 2635)
        route = path[len(prefix) :]
        if route == "oauth/access_token":
            if a.get("grant_type") == "fb_exchange_token":
                return Reply(
                    200,
                    {"access_token": SIM_TOKEN, "token_type": "bearer", "expires_in": 5_184_000},
                )
            if not all(a.get(k) for k in ("client_id", "client_secret", "redirect_uri", "code")):
                return err("missing oauth params")
            return Reply(
                200, {"access_token": "SIMULADO-CORTO", "token_type": "bearer", "expires_in": 3600}
            )
        if a.get("access_token") != SIM_TOKEN:
            return err("Invalid OAuth access token", 190, 401)
        if route == "me/accounts":
            return Reply(200, {"data": [{"id": SIM_PAGE, "name": "Página simulada", "access_token": SIM_TOKEN,
                                         "tasks": ["CREATE_CONTENT", "MANAGE"],
                                         "instagram_business_account": {"id": SIM_IG, "username": "cuenta_simulada"}}]})  # fmt: skip
        if route == f"{SIM_PAGE}/photos" and method == "POST":
            if "source" not in a:
                return err("source required")
            pid = self._id()
            if a.get("published") == "false":
                return Reply(200, {"id": pid})
            self.posts.append(
                {"network": "facebook", "kind": "photo", "text": a.get("caption", "")}
            )
            return Reply(200, {"id": pid, "post_id": f"{SIM_PAGE}_{pid}"})
        if route == f"{SIM_PAGE}/feed" and method == "POST":
            media = [v for k, v in a.items() if k.startswith("attached_media[")]
            if not media:
                return err("attached_media required")
            self.posts.append(
                {
                    "network": "facebook",
                    "kind": "album",
                    "text": a.get("message", ""),
                    "media": len(media),
                }
            )
            return Reply(200, {"id": f"{SIM_PAGE}_{self._id()}"})
        if route == f"{SIM_PAGE}/video_reels" and method == "POST":
            if a.get("upload_phase") == "start":
                vid = self._id()
                self._reels[vid] = False
                return Reply(
                    200,
                    {
                        "video_id": vid,
                        "upload_url": f"https://rupload.facebook.com/video-upload/{self.graph_version}/{vid}",
                    },
                )
            if a.get("upload_phase") == "finish":
                if not self._reels.get(str(a.get("video_id"))):
                    return err("video not uploaded")
                self.posts.append(
                    {"network": "facebook", "kind": "reel", "text": a.get("description", "")}
                )
                return Reply(200, {"success": True})
            return err("upload_phase required")
        if route == f"{SIM_IG}/media" and method == "POST":
            if a.get("media_type") == "CAROUSEL":
                children = str(a.get("children", "")).split(",")
                if not 2 <= len(children) <= 10 or any(c not in self._containers for c in children):
                    return err("invalid children")
            elif a.get("media_type") == "REELS":
                if not str(a.get("video_url", "")).startswith("https://"):
                    return err("video_url must be public https")
            elif not str(a.get("image_url", "")).startswith("https://"):
                return err("image_url must be public https")
            cid = self._id()
            self._containers[cid] = {"polls": 0, "fields": a}
            return Reply(200, {"id": cid})
        if route in self._containers and method == "GET":
            box = self._containers[route]
            box["polls"] += 1
            return Reply(
                200,
                {
                    "status_code": "FINISHED"
                    if box["polls"] > self.container_polls
                    else "IN_PROGRESS",
                    "id": route,
                },
            )
        if route == f"{SIM_IG}/media_publish" and method == "POST":
            found = self._containers.get(str(a.get("creation_id")))
            if found is None or found["polls"] <= self.container_polls:
                return err("Media ID is not available", 9007)
            fields = found["fields"]
            self.posts.append(
                {
                    "network": "instagram",
                    "kind": fields.get("media_type", "IMAGE"),
                    "text": fields.get("caption", ""),
                }
            )
            return Reply(200, {"id": self._id()})
        return err(f"unsupported route {route}", 803, 404)

    # ---- LinkedIn ----------------------------------------------------------------------------
    def _linkedin(self, method: str, path: str, a: dict[str, Any], h: dict[str, str], body: Any,
                  data: bytes | None) -> Reply:  # fmt: skip
        def err(status: int, msg: str, code: int = 100) -> Reply:
            return Reply(status, {"status": status, "serviceErrorCode": code, "message": msg})

        if path == "/oauth/v2/accessToken":
            if a.get("grant_type") != "authorization_code" or not all(
                a.get(k) for k in ("code", "client_id", "client_secret", "redirect_uri")
            ):
                return err(400, "invalid_request")
            return Reply(200, {"access_token": SIM_TOKEN, "expires_in": 5_184_000})
        if h.get("authorization") != f"Bearer {SIM_TOKEN}":
            return err(401, "Invalid access token", 65600)
        if path == "/v2/userinfo":
            return Reply(200, {"sub": SIM_PERSON, "name": "Miembro simulado"})
        if path.startswith("/mediaUpload/") and method == "PUT":
            if not data:
                return err(400, "empty upload")
            self._uploads.add(path.rsplit("/", 1)[-1])
            return Reply(201, None)
        if not path.startswith("/rest/"):
            return err(404, "not found")
        if (
            h.get("linkedin-version") != self.linkedin_version
            or h.get("x-restli-protocol-version") != "2.0.0"
        ):
            return err(426, "LinkedIn-Version header missing or not active", 0)
        if path == "/rest/organizationAcls":
            return Reply(
                200,
                {
                    "elements": [
                        {
                            "organization": f"urn:li:organization:{SIM_ORG}",
                            "role": "ADMINISTRATOR",
                            "state": "APPROVED",
                        }
                    ]
                },
            )
        if path == f"/rest/organizations/{SIM_ORG}":
            return Reply(200, {"id": int(SIM_ORG), "localizedName": "Organización simulada"})
        if path == "/rest/images" and a.get("action") == "initializeUpload":
            owner = (body or {}).get("initializeUploadRequest", {}).get("owner", "")
            if not re.fullmatch(r"urn:li:(person|organization):[\w-]+", owner):
                return err(422, "invalid owner")
            key = self._id()
            return Reply(
                200,
                {
                    "value": {
                        "uploadUrl": f"https://api.linkedin.com/mediaUpload/{key}",
                        "image": f"urn:li:image:{key}",
                    }
                },
            )
        if path == "/rest/posts" and method == "POST":
            missing = [
                k
                for k in ("author", "commentary", "visibility", "distribution", "lifecycleState")
                if k not in (body or {})
            ]
            if missing:
                return err(422, f"missing {missing}")
            content = body.get("content") or {}
            ids = (
                [content["media"]["id"]]
                if "media" in content
                else [i["id"] for i in content.get("multiImage", {}).get("images", [])]
            )
            if any(i.rsplit(":", 1)[-1] not in self._uploads for i in ids):
                return err(422, "image not uploaded")
            self.posts.append(
                {
                    "network": "linkedin",
                    "kind": "post",
                    "text": body["commentary"],
                    "media": len(ids),
                    "author": body["author"],
                }
            )
            urn = f"urn:li:share:{self._id()}"
            return Reply(201, None, {"x-restli-id": urn})
        return err(404, f"unsupported {path}")


def _multipart_fields(data: bytes, content_type: str) -> dict[str, Any]:
    boundary = content_type.split("boundary=", 1)[-1].encode()
    out: dict[str, Any] = {}
    for part in data.split(b"--" + boundary):
        head, _, value = part.partition(b"\r\n\r\n")
        m = re.search(rb'name="([^"]+)"', head)
        if m:
            out[m.group(1).decode()] = (
                value.rstrip(b"\r\n").decode("utf-8", "replace")
                if b"filename=" not in head
                else "<file>"
            )
    return out
