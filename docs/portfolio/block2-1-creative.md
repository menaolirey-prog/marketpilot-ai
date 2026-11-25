# Block 2.1: brand kit and PNG pieces

API `/v1/creative`: versioned brand kits (colours, bundled OFL font, optional PNG logo) approved by a second person; post, vertical post, horizontal ad and 5-slide carousel PNGs rendered with Pillow from APPROVED content that still passes the claim verifier. Text is never rewritten or truncated. Pieces are stored under tenant RLS, approved by a second person, and downloaded as PNG or ZIP. No video, frontend or external services yet. The `mp_renderer` role (optional, no login without a password) is reserved for a later video worker.
