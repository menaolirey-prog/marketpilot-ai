"""Official LinkedIn adapter: OAuth 2.0 (3-legged), the member or an organisation page as author,
image upload and the versioned Posts API. Video is not implemented (explicit error).

Posting as an organisation needs LinkedIn's Community Management API approval for the app.
The LinkedIn-Version header (YYYYMM) is configurable; versions expire, check it at activation.
"""

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

from marketpilot.publishing.social import Post, Reply, SocialError, Transport, api_error

DEFAULT_VERSION = "202510"
MEMBER_SCOPES = ("openid", "profile", "w_member_social")
ORG_SCOPES = ("w_organization_social", "r_organization_admin")
_RESERVED = re.compile(r"([\\|{}@\[\]()<>*_~])")
_TAG = re.compile(r"#([\wÀ-ÿ]+)")


def commentary(text: str) -> str:
    """LinkedIn «little text»: reserved characters are escaped; #tags become real hashtags."""
    escaped = _RESERVED.sub(r"\\\1", text)
    return _TAG.sub(lambda m: "{hashtag|\\#|" + m.group(1) + "}", escaped)


@dataclass(frozen=True)
class Author:
    urn: str  # urn:li:person:… or urn:li:organization:…
    name: str
    kind: str  # "linkedin_member" | "linkedin_organization"


class LinkedInClient:
    def __init__(self, transport: Transport, version: str = DEFAULT_VERSION) -> None:
        self.t = transport
        self.version = version

    def _headers(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", "LinkedIn-Version": self.version,
                "X-Restli-Protocol-Version": "2.0.0"}  # fmt: skip

    @staticmethod
    def _ok(reply: Reply) -> Any:
        if reply.status >= 400:
            raise api_error(reply, "linkedin")
        return reply.body

    def authorize_url(
        self, client_id: str, redirect_uri: str, state: str, organization: bool
    ) -> str:
        scopes = MEMBER_SCOPES + (ORG_SCOPES if organization else ())
        query = urlencode({"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
                           "state": state, "scope": " ".join(scopes)})  # fmt: skip
        return f"https://www.linkedin.com/oauth/v2/authorization?{query}"

    def exchange_code(
        self, client_id: str, secret: str, redirect_uri: str, code: str
    ) -> tuple[str, int]:
        body = self._ok(self.t("POST", "https://www.linkedin.com/oauth/v2/accessToken", form={
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "client_id": client_id, "client_secret": secret}))  # fmt: skip
        return str(body["access_token"]), int(body.get("expires_in", 0))

    def authors(self, token: str, organization: bool) -> list[Author]:
        me = self._ok(
            self.t(
                "GET",
                "https://api.linkedin.com/v2/userinfo",
                headers={"Authorization": f"Bearer {token}"},
            )
        )
        out = [
            Author(
                f"urn:li:person:{me['sub']}", str(me.get("name") or "Miembro"), "linkedin_member"
            )
        ]
        if organization:
            acls = self._ok(self.t("GET", "https://api.linkedin.com/rest/organizationAcls", headers=self._headers(token),
                                   params={"q": "roleAssignee", "role": "ADMINISTRATOR", "state": "APPROVED"}))  # fmt: skip
            for element in acls.get("elements", []):
                urn = str(element["organization"])
                org_id = urn.rsplit(":", 1)[-1]
                org = self._ok(self.t("GET", f"https://api.linkedin.com/rest/organizations/{org_id}",
                                      headers=self._headers(token)))  # fmt: skip
                out.append(
                    Author(urn, str(org.get("localizedName") or urn), "linkedin_organization")
                )
        return out

    def _image(self, token: str, author: str, data: bytes) -> str:
        init = self._ok(self.t("POST", "https://api.linkedin.com/rest/images", headers=self._headers(token),
                               params={"action": "initializeUpload"},
                               json_body={"initializeUploadRequest": {"owner": author}}))  # fmt: skip
        value = init["value"]
        put = self.t(
            "PUT", value["uploadUrl"], data=data, headers={"Authorization": f"Bearer {token}"}
        )
        if put.status >= 400:
            raise api_error(put, "linkedin")
        return str(value["image"])

    def publish(self, token: str, author: str, post: Post) -> str:
        if any(m.kind == "video" for m in post.media):
            raise SocialError("linkedin_video_not_supported")
        images = [self._image(token, author, m.data) for m in post.media[:20]]
        body: dict[str, Any] = {
            "author": author, "commentary": commentary(post.text), "visibility": "PUBLIC",
            "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
            "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False,
        }  # fmt: skip
        if len(images) == 1:
            body["content"] = {"media": {"id": images[0]}}
        elif images:
            body["content"] = {"multiImage": {"images": [{"id": i} for i in images]}}
        reply = self.t(
            "POST",
            "https://api.linkedin.com/rest/posts",
            headers=self._headers(token),
            json_body=body,
        )
        self._ok(reply)
        urn = reply.headers.get("x-restli-id")
        if not urn:
            raise SocialError("linkedin_missing_post_id")
        return urn


def post_url(urn: str) -> str:
    return f"https://www.linkedin.com/feed/update/{quote(urn)}/"
