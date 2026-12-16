"""Brand Streamlit's page shell: title, favicon and a loading screen shown while the app's JavaScript loads.

Streamlit serves a static index.html with an empty ``<div id="root">`` and the title "Streamlit". The browser
shows that blank page until the JavaScript bundle has downloaded and the app has connected, which takes a few
seconds. React replaces whatever is inside #root on its first render, so a splash placed there is shown
instantly and removed automatically.

Run at image build time (see Dockerfile). Idempotent, and never fails the build: if Streamlit's markup changes,
it prints a warning and leaves the file untouched.
"""
from __future__ import annotations

import sys
from pathlib import Path

MARKER = "<!-- ten-brand-loading -->"
TITLE = "Dataroom Analyzer | TEN Capital"
DESCRIPTION = "TEN Capital's fundraising readiness review for pitch decks and data rooms."

SPLASH = f"""{MARKER}
<style>
  #ten-splash {{ position: fixed; inset: 0; display: flex; align-items: center; justify-content: center;
    background: radial-gradient(1200px 600px at 20% 0%, #16283F 0%, #0B1526 60%); color: #F3F6FA;
    font-family: Inter, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; z-index: 2147483647; }}
  #ten-splash .box {{ text-align: center; padding: 24px; }}
  #ten-splash img {{ width: 64px; height: 64px; border-radius: 50%; background: #fff; padding: 6px; }}
  #ten-splash h1 {{ font-size: 26px; font-weight: 700; margin: 18px 0 6px; letter-spacing: -0.01em; }}
  #ten-splash h1 span {{ color: #ED5644; }}
  #ten-splash p {{ font-size: 14px; color: #9FB0C6; margin: 0; }}
  #ten-splash .bar {{ width: 180px; height: 3px; margin: 22px auto 0; border-radius: 3px; overflow: hidden;
    background: #1E354F; }}
  #ten-splash .bar::after {{ content: ""; display: block; width: 40%; height: 100%;
    background: linear-gradient(90deg, #ED5644, #F1A31F); animation: ten-load 1.2s ease-in-out infinite; }}
  @keyframes ten-load {{ 0% {{ transform: translateX(-100%); }} 100% {{ transform: translateX(250%); }} }}
  @media (prefers-reduced-motion: reduce) {{ #ten-splash .bar::after {{ animation: none; width: 100%; }} }}
</style>
<div id="ten-splash" role="status" aria-live="polite">
  <div class="box">
    <img src="./app/static/favicon.png" alt="TEN Capital" />
    <h1>Dataroom <span>Analyzer</span></h1>
    <p>TEN Capital · Loading your secure workspace…</p>
    <div class="bar"></div>
  </div>
</div>"""


def patch(html: str) -> str:
    if MARKER in html:
        return html
    for old, new in (
        ('<div id="root"></div>', f'<div id="root">{SPLASH}</div>'),
        ("<title>Streamlit</title>",
         f'<title>{TITLE}</title>\n<meta name="description" content="{DESCRIPTION}" />'),
        ('href="./favicon.png"', 'href="./app/static/favicon.png"'),
    ):
        if old not in html:
            raise ValueError(f"marker not found: {old}")
        html = html.replace(old, new, 1)
    return html


def main() -> int:
    import streamlit

    index = Path(streamlit.__file__).parent / "static" / "index.html"
    try:
        original = index.read_text(encoding="utf-8")
        patched = patch(original)
    except (OSError, ValueError) as exc:
        print(f"brand_loading_screen: skipped ({exc}); Streamlit's default page shell is used.", file=sys.stderr)
        return 0
    if patched != original:
        index.write_text(patched, encoding="utf-8")
        print(f"brand_loading_screen: patched {index}")
    else:
        print("brand_loading_screen: already patched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
