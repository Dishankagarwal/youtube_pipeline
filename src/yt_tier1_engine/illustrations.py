"""Optional stylized inserts. Do not send scripts, sources or credentials to the model."""
import base64
import hashlib
import io
import logging
import os
from pathlib import Path
import re

import httpx
from PIL import Image, ImageDraw, ImageOps

from .visuals import _font

MODEL = "@cf/black-forest-labs/flux-1-schnell"


def generate(subject: str, folder: Path) -> Path | None:
    account = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.getenv("CLOUDFLARE_AI_TOKEN", "").strip()
    if (os.getenv("STORYFOUNDRY_FLUX") != "1" or not token
            or not re.fullmatch("[a-fA-F0-9]{32}", account)):
        return None
    prompt = (
        f"Editorial illustration of {subject[:90]}. Tactile miniature practical set, "
        "detailed cinematic lighting, tungsten highlights, blue hour shadows, "
        "35mm lens, shallow depth, centered wide composition, no words, no logos, "
        "no identifiable people, no charts or screenshots."
    )
    path = folder / ("flux_" + hashlib.sha256(prompt.encode()).hexdigest()[:20] + ".jpg")
    if path.is_file():
        return path
    try:
        response = httpx.post(f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{MODEL}",
                              headers={"Authorization": f"Bearer {token}"},
                              json={"prompt": prompt, "steps": 4}, timeout=40)
        response.raise_for_status()
        payload = base64.b64decode(response.json()["result"]["image"], validate=True)
        with Image.open(io.BytesIO(payload)) as image:
            frame = ImageOps.fit(image.convert("RGB"), (1280, 720), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(frame)
        draw.text((32, 30), "AI ILLUSTRATION", font=_font(22, True), fill="white",
                  stroke_width=3, stroke_fill="black")
        folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        frame.save(tmp, format="JPEG", quality=94)
        tmp.replace(path)
        return path
    except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError, Image.DecompressionBombError):
        logging.getLogger(__name__).warning("AI illustration unavailable. Continuing locally.")
        return None
