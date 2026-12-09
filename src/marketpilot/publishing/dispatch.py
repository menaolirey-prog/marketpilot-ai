"""Turns a scheduled publication into a call to the official adapter, through the simulator or
the real API. Real publishing needs, all at once: the server switch, a real connection with a
readable token and a confirmation by a second person (checked in the database as well).
"""

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, text

from marketpilot.publishing import linkedin, meta, social
from marketpilot.publishing.simulator import SIM_TOKEN, Simulator
from marketpilot.publishing.social import Media, Post, SocialError, Transport
from marketpilot.publishing.verify import approved_piece


@dataclass(frozen=True)
class Outgoing:
    mode: str  # "simulador" | "real"
    channel: str
    kind: str
    external_id: str
    page_id: str | None
    token: str
    post: Post


class SocialPublisher:
    def __init__(
        self,
        simulator: Transport | None = None,
        real: Transport | None = None,
        real_enabled: bool = False,
        public_media_base: str | None = None,
        graph_version: str = meta.DEFAULT_VERSION,
        linkedin_version: str = linkedin.DEFAULT_VERSION,
    ) -> None:
        self.transports: dict[str, Transport] = {
            "simulador": simulator or Simulator(graph_version, linkedin_version),
            "real": real or social.https_transport,
        }
        self.real_enabled = real_enabled
        self.public_media_base = public_media_base.rstrip("/") if public_media_base else None
        self.versions = (graph_version, linkedin_version)

    def prepare(self, conn: Connection, tenant_id: uuid.UUID, job: Any) -> Outgoing:
        """Reads everything needed inside the job's transaction. Raises SocialError if not allowed."""
        row = conn.execute(
            text(
                "SELECT id, kind, external_id, page_id, mode, status, token_ciphertext FROM social_connections "
                "WHERE id = :c"
            ),
            {"c": job.connection_id},
        ).one_or_none()
        if row is None or row.status != "activa":
            raise SocialError("connection_inactive")
        if row.mode == "real":
            if not self.real_enabled:
                raise SocialError("real_publishing_disabled")
            if job.confirmed_by is None:
                raise SocialError("not_confirmed")
            key = social.token_key()
            if key is None:
                raise SocialError("token_key_missing")
            token = social.unseal(bytes(row.token_ciphertext), tenant_id, row.id, key)
        else:
            token = SIM_TOKEN
        _, piece = approved_piece(conn, job.campaign_id, job.piece_ref)
        text_ = social.caption(piece, job.channel)
        reel_id = getattr(job, "reel_id", None)
        if reel_id is not None:
            mp4 = conn.execute(
                text("SELECT mp4 FROM creative_reels WHERE id = :i"), {"i": reel_id}
            ).scalar_one()
            url = self._public_url(row.mode, job.render_id, 0)
            video = Media("video", bytes(mp4), "video/mp4", url[:-4] + ".mp4" if url else None)
            return Outgoing(
                row.mode,
                job.channel,
                row.kind,
                row.external_id,
                row.page_id,
                token,
                Post(text_, (video,)),
            )
        images = conn.execute(
            text(
                "SELECT slide_no, png FROM creative_pieces WHERE render_id = :r ORDER BY slide_no"
            ),
            {"r": job.render_id},
        ).all()
        media = tuple(
            Media(
                "image",
                bytes(img.png),
                "image/png",
                self._public_url(row.mode, job.render_id, img.slide_no),
            )
            for img in images
        )
        return Outgoing(
            row.mode, job.channel, row.kind, row.external_id, row.page_id, token, Post(text_, media)
        )

    def _public_url(self, mode: str, render_id: uuid.UUID, slide: int) -> str | None:
        if mode == "simulador":
            return f"https://simulador.marketpilot.invalid/media/{render_id}/{slide}.png"
        if self.public_media_base is None:
            return None  # Instagram will refuse it with public_media_url_required
        return f"{self.public_media_base}/{render_id}/{slide}.png"

    def send(self, out: Outgoing) -> str:
        transport = self.transports[out.mode]
        graph_version, linkedin_version = self.versions
        if out.channel == "facebook":
            ref = meta.MetaClient(transport, graph_version).publish_facebook(
                out.external_id, out.token, out.post
            )
        elif out.channel == "instagram":
            ref = meta.MetaClient(transport, graph_version).publish_instagram(
                out.external_id, out.token, out.post
            )
        elif out.channel == "linkedin":
            author = (
                f"urn:li:person:{out.external_id}"
                if out.kind == "linkedin_member"
                else f"urn:li:organization:{out.external_id}"
            )
            ref = linkedin.LinkedInClient(transport, linkedin_version).publish(
                out.token, author, out.post
            )
        else:
            raise SocialError("channel_not_supported")
        return ("SIM-" if out.mode == "simulador" else "") + ref
