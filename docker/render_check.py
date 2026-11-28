"""Smoke: exports one piece inside the API container with the Chromium sandbox enabled."""

from marketpilot.creative import html_render, render

brand = render.Brand("Marca ficticia", "#ffffff", "#111111", "#1d4ed8", "inter")
with html_render.studio(brand, 0.5) as studio:
    png = studio.png("minimal", (1080, 1080), render.Slide("Prueba de render"))
if png[1:4] != b"PNG":
    raise SystemExit("no es un PNG")
print("render con sandbox: ok")
