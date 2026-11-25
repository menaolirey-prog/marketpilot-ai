# Block 2.2: vertical reels

`POST /v1/creative/reels` builds a silent 720x1280 H.264 MP4 (15-30 s, crossfades, burned-in subtitles) from an APPROVED carousel render whose content still passes the claim verifier. Local FFmpeg (installed in the API image), 2 encoder threads, one render at a time per process, free-memory check (300 MB), timeout, ffprobe validation, 10 MB cap, tenant RLS, second-person approval, download. Known limits: subtitles repeat the slide text; no audio; synchronous request; the render lock is per process.
