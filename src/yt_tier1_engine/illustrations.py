"""Optional stylized inserts. Do not send scripts, sources or credentials to the model."""
import base64
import hashlib
import io
import logging
import os
from pathlib import Path
import re

import httpx
from PIL import Image, ImageOps

MODEL = "@cf/black-forest-labs/flux-1-schnell"


def generate(subject: str, folder: Path) -> Path | None:
    account = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.getenv("CLOUDFLARE_AI_TOKEN", "").strip()
    if (os.getenv("STORYFOUNDRY_FLUX") != "1" or not token
            or not re.fullmatch("[a-fA-F0-9]{32}", account)):
        return None
    prompt = (
        f"Single full-bleed cinematic editorial scene. {subject[:200]}. "
        "Compose for a horizontal 16:9 documentary frame with the action inside the middle "
        "horizontal band. Layer foreground, subject and environment. Natural perspective, "
        "physically plausible materials, controlled highlights, motivated practical light, "
        "rich shadow detail, restrained film grain. Show the decisive instant of the action. "
        "Use anonymous subjects, unbranded objects, blank surfaces and screens facing away. "
        "No typography, lettering, titles, labels, subtitles, signs, logos, UI, diagrams, "
        "split screen, collage, watermarks, recognizable people or fabricated news imagery."
    )
    path = folder / ("flux_" + hashlib.sha256(prompt.encode()).hexdigest()[:20] + ".jpg")
    if path.is_file() and path.stat().st_size:
        return path
    try:
        response = httpx.post(f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{MODEL}",
                              headers={"Authorization": f"Bearer {token}"},
                              json={"prompt": prompt, "steps": 4}, timeout=40)
        response.raise_for_status()
        payload = base64.b64decode(response.json()["result"]["image"], validate=True)
        with Image.open(io.BytesIO(payload)) as image:
            frame = ImageOps.fit(image.convert("RGB"), (1280, 720), Image.Resampling.LANCZOS)
        folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        frame.save(tmp, format="JPEG", quality=94)
        tmp.replace(path)
        return path
    except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError, Image.DecompressionBombError):
        logging.getLogger(__name__).warning("AI illustration unavailable. Continuing locally.")
        return None
