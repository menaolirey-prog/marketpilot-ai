"""Official Meta Graph API adapter: OAuth for a Facebook Page, its linked Instagram professional
account, and publishing photos, carousels and reels. No private APIs, no cookies, no automation of
human behaviour: only the documented endpoints with the permissions the business grants.

The Graph API version is configurable and must be checked against Meta's changelog at activation.
"""

import secrets
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from marketpilot.publishing.social import Media, Post, Reply, SocialError, Transport, api_error

DEFAULT_VERSION = "v23.0"
SCOPES = (
    "pages_show_list", "pages_read_engagement", "pages_manage_posts", "business_management",
    "instagram_basic", "instagram_content_publish",
)  # fmt: skip
POLL_TRIES = 20


def multipart(fields: dict[str, str], name: str, media: Media) -> tuple[bytes, str]:
    boundary = "mp" + secrets.token_hex(12)
    out = bytearray()
    for key, value in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
    out += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="media"\r\n'
        f"Content-Type: {media.content_type}\r\n\r\n"
    ).encode()
    out += media.data + f"\r\n--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


@dataclass(frozen=True)
class Account:
    kind: str  # "facebook_page" | "instagram"
    external_id: str
    name: str
    token: str  # page token (also used for the linked Instagram account)
    page_id: str


class MetaClient:
    def __init__(self, transport: Transport, version: str = DEFAULT_VERSION,
                 sleep: Callable[[float], None] = time.sleep) -> None:  # fmt: skip
        self.t = transport
        self.v = version
        self.sleep = sleep

    def _url(self, path: str) -> str:
        return f"https://graph.facebook.com/{self.v}/{path.lstrip('/')}"

    def _ok(self, reply: Reply) -> Any:
        if reply.status >= 400 or not isinstance(reply.body, dict) or "error" in reply.body:
            raise api_error(reply, "meta")
        return reply.body

    # -- OAuth (the person logs in on facebook.com; MarketPilot never sees the password) --------
    def authorize_url(self, app_id: str, redirect_uri: str, state: str) -> str:
        query = urlencode({"client_id": app_id, "redirect_uri": redirect_uri, "state": state,
                           "scope": ",".join(SCOPES), "response_type": "code"})  # fmt: skip
        return f"https://www.facebook.com/{self.v}/dialog/oauth?{query}"

    def exchange_code(self, app_id: str, secret: str, redirect_uri: str, code: str) -> str:
        short = self._ok(self.t("GET", self._url("oauth/access_token"), params={
            "client_id": app_id, "client_secret": secret, "redirect_uri": redirect_uri, "code": code}))  # fmt: skip
        long = self._ok(self.t("GET", self._url("oauth/access_token"), params={
            "grant_type": "fb_exchange_token", "client_id": app_id, "client_secret": secret,
            "fb_exchange_token": short["access_token"]}))  # fmt: skip
        return str(long["access_token"])

    def accounts(self, user_token: str) -> list[Account]:
        body = self._ok(self.t("GET", self._url("me/accounts"), params={
            "fields": "id,name,access_token,tasks,instagram_business_account{id,username}",
            "access_token": user_token}))  # fmt: skip
        out: list[Account] = []
        for page in body.get("data", []):
            if "CREATE_CONTENT" not in (page.get("tasks") or []):
                continue  # the person cannot publish on this page
            out.append(
                Account("facebook_page", page["id"], page["name"], page["access_token"], page["id"])
            )
            ig = page.get("instagram_business_account")
            if ig:
                out.append(Account("instagram", ig["id"], "@" + ig.get("username", ig["id"]),
                                   page["access_token"], page["id"]))  # fmt: skip
        return out

    # -- Facebook Page -----------------------------------------------------------------------
    def _photo(
        self, page_id: str, token: str, media: Media, published: bool, text: str = ""
    ) -> str:
        fields = {"access_token": token, "published": "true" if published else "false"}
        if text:
            fields["caption"] = text
        data, ctype = multipart(fields, "source", media)
        body = self._ok(
            self.t(
                "POST", self._url(f"{page_id}/photos"), data=data, headers={"Content-Type": ctype}
            )
        )
        return str(body.get("post_id") or body["id"])

    def publish_facebook(self, page_id: str, token: str, post: Post) -> str:
        images = [m for m in post.media if m.kind == "image"]
        videos = [m for m in post.media if m.kind == "video"]
        if videos:
            return self._facebook_reel(page_id, token, videos[0], post.text)
        if len(images) == 1:
            return self._photo(page_id, token, images[0], True, post.text)
        if not images:
            raise SocialError("meta_media_required")
        ids = [self._photo(page_id, token, m, False) for m in images[:10]]
        form = {"message": post.text, "access_token": token}
        for i, media_id in enumerate(ids):
            form[f"attached_media[{i}]"] = '{"media_fbid":"' + media_id + '"}'
        return str(self._ok(self.t("POST", self._url(f"{page_id}/feed"), form=form))["id"])

    def _facebook_reel(self, page_id: str, token: str, video: Media, text: str) -> str:
        start = self._ok(self.t("POST", self._url(f"{page_id}/video_reels"),
                                form={"upload_phase": "start", "access_token": token}))  # fmt: skip
        video_id = str(start["video_id"])
        upload = self.t("POST", f"https://rupload.facebook.com/video-upload/{self.v}/{video_id}", data=video.data,
                        headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(video.data))})  # fmt: skip
        if upload.status >= 400 or not (
            isinstance(upload.body, dict) and upload.body.get("success")
        ):
            raise api_error(upload, "meta")
        self._ok(self.t("POST", self._url(f"{page_id}/video_reels"), form={
            "upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED",
            "description": text, "access_token": token}))  # fmt: skip
        return video_id

    # -- Instagram (content publishing API: media is fetched by Meta from public HTTPS URLs) ----
    def _container(self, ig_id: str, token: str, fields: dict[str, str]) -> str:
        return str(
            self._ok(
                self.t("POST", self._url(f"{ig_id}/media"), form={**fields, "access_token": token})
            )["id"]
        )

    def _wait(self, container: str, token: str) -> None:
        for _ in range(POLL_TRIES):
            status = self._ok(self.t("GET", self._url(container), params={
                "fields": "status_code", "access_token": token}))["status_code"]  # fmt: skip
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise SocialError(f"meta_container_{status.lower()}")
            self.sleep(3)
        raise SocialError("meta_container_timeout", transient=True)

    def publish_instagram(self, ig_id: str, token: str, post: Post) -> str:
        if any(m.public_url is None for m in post.media):
            raise SocialError("public_media_url_required")
        urls: Sequence[Media] = post.media
        if not urls:
            raise SocialError("meta_media_required")
        if urls[0].kind == "video":
            container = self._container(ig_id, token, {"media_type": "REELS", "video_url": str(urls[0].public_url),
                                                       "caption": post.text})  # fmt: skip
        elif len(urls) == 1:
            container = self._container(
                ig_id, token, {"image_url": str(urls[0].public_url), "caption": post.text}
            )
        else:
            children = [self._container(ig_id, token, {"image_url": str(m.public_url), "is_carousel_item": "true"})
                        for m in urls[:10]]  # fmt: skip
            for child in children:
                self._wait(child, token)
            container = self._container(ig_id, token, {"media_type": "CAROUSEL", "children": ",".join(children),
                                                       "caption": post.text})  # fmt: skip
        self._wait(container, token)
        return str(self._ok(self.t("POST", self._url(f"{ig_id}/media_publish"),
                                   form={"creation_id": container, "access_token": token}))["id"])  # fmt: skip
