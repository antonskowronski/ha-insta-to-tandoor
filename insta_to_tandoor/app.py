"""Instagram -> Tandoor recipe importer.

POST /import with {"url": "<instagram post or reel link>"} (or {"text": "<caption>"})
and the recipe is created in Tandoor. Designed to be called from an iOS Shortcut
on the share sheet; GET / serves a small form for use from any browser.
"""

from __future__ import annotations

import base64
import html
import json
import logging
import os
import re
import secrets
from typing import Optional

import anthropic
import httpx
import yt_dlp
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

log = logging.getLogger("insta-to-tandoor")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def _load_home_assistant_options(path: str = "/data/options.json") -> None:
    """When running as a Home Assistant app, settings come from the app's Configuration tab."""
    try:
        with open(path) as f:
            opts = json.load(f)
    except FileNotFoundError:
        return
    names = {
        "tandoor_url": "TANDOOR_URL", "tandoor_public_url": "TANDOOR_PUBLIC_URL",
        "tandoor_token": "TANDOOR_TOKEN", "anthropic_api_key": "ANTHROPIC_API_KEY",
        "import_token": "IMPORT_TOKEN", "recipe_language": "RECIPE_LANGUAGE",
        "extra_keywords": "EXTRA_KEYWORDS", "instagram_cookies": "INSTAGRAM_COOKIES",
        "claude_model": "CLAUDE_MODEL",
    }
    for key, env in names.items():
        value = opts.get(key)
        if value not in (None, ""):
            os.environ[env] = str(value).strip()


_load_home_assistant_options()

TANDOOR_URL = os.environ.get("TANDOOR_URL", "").rstrip("/")
TANDOOR_PUBLIC_URL = os.environ.get("TANDOOR_PUBLIC_URL", "").rstrip("/") or TANDOOR_URL  # for links you open
TANDOOR_TOKEN = os.environ.get("TANDOOR_TOKEN", "")
IMPORT_TOKEN = os.environ.get("IMPORT_TOKEN", "")
INSTAGRAM_COOKIES = os.environ.get("INSTAGRAM_COOKIES") or None  # path to a cookies.txt
if INSTAGRAM_COOKIES and not os.path.exists(INSTAGRAM_COOKIES):
    log.warning("Instagram cookies file %s not found; continuing without it", INSTAGRAM_COOKIES)
    INSTAGRAM_COOKIES = None
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
RECIPE_LANGUAGE = os.environ.get("RECIPE_LANGUAGE", "")  # e.g. "English"; empty = keep original
EXTRA_KEYWORDS = [k.strip() for k in os.environ.get("EXTRA_KEYWORDS", "instagram").split(",") if k.strip()]
MAX_IMAGES = 4
BROWSER_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)


# --------------------------------------------------------------------------- #
# 1. Get the post from Instagram
# --------------------------------------------------------------------------- #
class Post(BaseModel):
    url: str
    caption: str = ""
    author: str = ""
    image_urls: list[str] = []


class _QuietLogger:
    def debug(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): log.info("yt-dlp: %s", msg)


SHORTCODE_RE = re.compile(r"instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/([\w-]+)")


def fetch_post(url: str) -> Post:
    if not SHORTCODE_RE.search(url):
        raise HTTPException(400, "That doesn't look like an Instagram post or reel link.")
    post = Post(url=url.split("?")[0])

    # yt-dlp handles reels and most posts; it may need cookies when Instagram wants a login.
    try:
        opts = {"skip_download": True, "quiet": True, "no_warnings": True, "noplaylist": False,
                "logger": _QuietLogger()}
        if INSTAGRAM_COOKIES:
            opts["cookiefile"] = INSTAGRAM_COOKIES
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        entries = info.get("entries") or [info]
        post.caption = info.get("description") or entries[0].get("description") or ""
        post.author = info.get("uploader") or info.get("channel") or ""
        for e in entries:
            if e.get("thumbnail"):
                post.image_urls.append(e["thumbnail"])
    except Exception as e:  # noqa: BLE001 - any failure falls through to the embed page
        log.info("yt-dlp could not read %s: %s", url, e)

    # Fallback: the public embed page usually has the caption and first image without a login.
    if not post.caption:
        embed = _fetch_embed(url)
        post.caption = embed.caption
        post.author = post.author or embed.author
        post.image_urls = post.image_urls or embed.image_urls

    post.image_urls = list(dict.fromkeys(post.image_urls))[:MAX_IMAGES]
    return post


def _fetch_embed(url: str) -> Post:
    code = SHORTCODE_RE.search(url).group(1)
    embed_url = f"https://www.instagram.com/p/{code}/embed/captioned/"
    try:
        r = httpx.get(embed_url, headers={"User-Agent": BROWSER_UA}, follow_redirects=True, timeout=20)
        r.raise_for_status()
    except httpx.HTTPError as e:
        log.info("embed page failed for %s: %s", url, e)
        return Post(url=url)
    page = r.text
    caption = ""
    m = re.search(r'<div class="Caption">(.*?)<div class="CaptionComments">', page, re.S)
    if m:
        body = re.sub(r'<a class="CaptionUsername".*?</a>', "", m.group(1), count=1, flags=re.S)
        body = re.sub(r"<br\s*/?>", "\n", body)
        caption = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
    author = ""
    m = re.search(r'class="UsernameText">([^<]+)<', page)
    if m:
        author = html.unescape(m.group(1)).strip()
    images = [html.unescape(u) for u in re.findall(r'class="EmbeddedMediaImage"[^>]*src="([^"]+)"', page)]
    if not caption:  # last resort: the post page's preview tags carry the caption
        try:
            p = httpx.get(f"https://www.instagram.com/p/{code}/", headers={"User-Agent": BROWSER_UA},
                          follow_redirects=True, timeout=20).text
            m = re.search(r'<meta (?:property|name)="og:description" content="([^"]*)"', p)
            if m:  # looks like: 1,234 likes, 56 comments - user on May 1, 2026: "caption..."
                desc = html.unescape(m.group(1))
                caption = re.sub(r'^.*?:\s*"(.*)"\.?\s*$', r"\1", desc, flags=re.S)
            m = re.search(r'<meta property="og:image" content="([^"]+)"', p)
            if m and not images:
                images = [html.unescape(m.group(1))]
        except httpx.HTTPError as e:
            log.info("post page failed for %s: %s", url, e)
    return Post(url=url, caption=caption, author=author, image_urls=images)


def download_images(urls: list[str]) -> list[tuple[bytes, str]]:
    out = []
    for u in urls:
        try:
            r = httpx.get(u, headers={"User-Agent": BROWSER_UA}, follow_redirects=True, timeout=20)
            r.raise_for_status()
            ctype = r.headers.get("content-type", "image/jpeg").split(";")[0]
            if ctype in ("image/jpeg", "image/png", "image/webp", "image/gif"):
                out.append((r.content, ctype))
        except httpx.HTTPError as e:
            log.info("image download failed %s: %s", u, e)
    return out


# --------------------------------------------------------------------------- #
# 2. Turn the caption (and pictures) into a structured recipe with Claude
# --------------------------------------------------------------------------- #
class Ingredient(BaseModel):
    amount: Optional[float] = Field(description="Numeric amount, e.g. 0.5 for '1/2'. null if none given ('salt to taste').")
    unit: Optional[str] = Field(description="Unit as written, e.g. 'g', 'cup', 'tbsp'. null if none (e.g. '2 eggs').")
    food: str = Field(description="The ingredient itself, singular where natural, without amount/unit, e.g. 'garlic'.")
    note: Optional[str] = Field(description="Preparation or extra detail, e.g. 'finely chopped', 'or to taste'.")


class Step(BaseModel):
    instruction: str = Field(description="The instruction text for this step (markdown allowed).")
    ingredients: list[Ingredient] = Field(description="Ingredients used in this step. Each ingredient appears in exactly one step.")


class Recipe(BaseModel):
    is_recipe: bool = Field(description="false if the post contains no recipe at all.")
    name: str
    description: str = Field(description="One or two sentences describing the dish.")
    servings: Optional[int]
    servings_text: Optional[str] = Field(description="Word for servings if not 'servings', e.g. 'cookies', 'bowls'.")
    working_time_minutes: Optional[int] = Field(description="Active prep + cooking time in minutes, if stated or clearly implied.")
    waiting_time_minutes: Optional[int] = Field(description="Passive time (resting, marinating, baking unattended) in minutes.")
    keywords: list[str] = Field(description="3-6 short lowercase tags, e.g. 'dinner', 'vegetarian', 'pasta'.")
    steps: list[Step]


SYSTEM_PROMPT = """You convert recipes posted on Instagram into structured recipes for the Tandoor recipe manager.

The recipe is usually in the caption, sometimes partly or fully in the attached pictures (text on the image or a recipe card). Use both.
- Ignore hashtags, emojis used as decoration, calls to follow/like/save, giveaways, and links.
- Keep amounts and units as the author wrote them; do not convert units. Turn fractions into decimals.
- If the caption gives one ingredient list and separate steps, put each ingredient into the first step that uses it. If that isn't clear, put all ingredients in the first step.
- For ingredient groups (e.g. "For the sauce:"), keep the grouping by making a step per group.
- Do not invent ingredients, amounts or steps that aren't in the post. If the post shows only a list of ingredients, write the method from what the post says, keeping it short.
- If there is no recipe in the post, set is_recipe to false and leave the other fields minimal."""


def extract_recipe(post: Post, images: list[tuple[bytes, str]]) -> Recipe:
    client = anthropic.Anthropic()
    content: list[dict] = []
    for data, media_type in images:
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": media_type, "data": base64.standard_b64encode(data).decode()},
        })
    lang = f"Write the recipe in {RECIPE_LANGUAGE}." if RECIPE_LANGUAGE else "Keep the recipe in the language of the post."
    content.append({
        "type": "text",
        "text": f"Instagram post by @{post.author or 'unknown'} ({post.url}).\n{lang}\n\nCaption:\n<caption>\n{post.caption}\n</caption>",
    })

    response = client.beta.messages.parse(
        model=CLAUDE_MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
        output_format=Recipe,
        output_config={"effort": "medium"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason == "refusal":
        raise HTTPException(422, "Claude declined to process this post.")
    if response.stop_reason == "max_tokens" or response.parsed_output is None:
        raise HTTPException(502, "Claude's answer was cut off or unreadable; try again.")
    return response.parsed_output


# --------------------------------------------------------------------------- #
# 3. Create it in Tandoor
# --------------------------------------------------------------------------- #
def to_tandoor(recipe: Recipe, post: Post) -> dict:
    steps = []
    for s in recipe.steps:
        ingredients = []
        for i, ing in enumerate(s.ingredients):
            ingredients.append({
                "food": {"name": ing.food.strip()[:128]},
                "unit": {"name": ing.unit.strip()[:128]} if ing.unit and ing.unit.strip() else None,
                "amount": ing.amount or 0,
                "no_amount": ing.amount is None,
                "note": (ing.note or "")[:256],
                "order": i,
            })
        steps.append({"instruction": s.instruction, "ingredients": ingredients})

    description = recipe.description
    if post.author:
        description = f"{description}\n\nBy @{post.author} on Instagram." if description else f"By @{post.author} on Instagram."

    keywords = list(dict.fromkeys(k.strip().lower() for k in recipe.keywords + EXTRA_KEYWORDS if k.strip()))
    return {
        "name": recipe.name[:128],
        "description": description[:512],
        "servings": recipe.servings or 1,
        "servings_text": (recipe.servings_text or "")[:32],
        "working_time": recipe.working_time_minutes or 0,
        "waiting_time": recipe.waiting_time_minutes or 0,
        "keywords": [{"name": k[:64]} for k in keywords],
        "steps": steps,
        "source_url": post.url if post.url.startswith("http") else None,
        "internal": True,
    }


def create_in_tandoor(payload: dict, image: tuple[bytes, str] | None) -> dict:
    headers = {"Authorization": f"Bearer {TANDOOR_TOKEN}"}
    with httpx.Client(base_url=TANDOOR_URL, headers=headers, timeout=60) as t:
        r = t.post("/api/recipe/", json=payload)
        if r.status_code >= 400:
            log.error("Tandoor rejected recipe: %s %s", r.status_code, r.text[:2000])
            raise HTTPException(502, f"Tandoor rejected the recipe ({r.status_code}): {r.text[:500]}")
        created = r.json()
        if image:
            data, media_type = image
            ext = {"image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(media_type, "jpg")
            ri = t.put(f"/api/recipe/{created['id']}/image/", files={"image": (f"instagram.{ext}", data, media_type)})
            if ri.status_code >= 400:
                log.warning("image upload failed: %s %s", ri.status_code, ri.text[:500])
        return created


# --------------------------------------------------------------------------- #
# Web app
# --------------------------------------------------------------------------- #
app = FastAPI(title="Instagram to Tandoor")


class ImportRequest(BaseModel):
    url: Optional[str] = None
    text: Optional[str] = None  # paste the caption yourself if Instagram blocks fetching


class ImportResult(BaseModel):
    id: int
    name: str
    link: str
    message: str


def check_token(authorization: str = Header(default="")) -> None:
    if not IMPORT_TOKEN:
        raise HTTPException(500, "IMPORT_TOKEN is not set on the server.")
    supplied = authorization.removeprefix("Bearer ").strip()
    if not secrets.compare_digest(supplied, IMPORT_TOKEN):
        raise HTTPException(401, "Wrong or missing token.")


@app.post("/import", response_model=ImportResult, dependencies=[Depends(check_token)])
def import_recipe(req: ImportRequest) -> ImportResult:
    url = (req.url or "").strip()
    text = (req.text or "").strip()
    if not url and not text:
        raise HTTPException(400, "Send a url or text.")

    # The share sheet sometimes sends "caption text https://instagram.com/..." in one string.
    if url and not url.startswith("http"):
        m = re.search(r"https?://\S+", url)
        url = m.group(0) if m else ""

    if url:
        post = fetch_post(url)
        if text:
            post.caption = text
    else:
        post = Post(url="", caption=text)

    images = download_images(post.image_urls)
    if not post.caption and not images:
        raise HTTPException(
            422,
            "Couldn't read this post from Instagram. Add an Instagram cookies file on the server, "
            "or paste the caption as text instead.",
        )

    recipe = extract_recipe(post, images)
    if not recipe.is_recipe or not recipe.steps:
        raise HTTPException(422, "No recipe found in this post.")

    created = create_in_tandoor(to_tandoor(recipe, post), images[0] if images else None)
    link = f"{TANDOOR_PUBLIC_URL}/recipe/{created['id']}"
    log.info("created recipe %s %r from %s", created["id"], created["name"], post.url or "text")
    return ImportResult(id=created["id"], name=created["name"], link=link, message=f"Added “{created['name']}” to Tandoor")


@app.get("/health")
def health() -> dict:
    return {"ok": True}


FORM = """<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Instagram → Tandoor</title>
<style>body{font:16px system-ui;max-width:34rem;margin:2rem auto;padding:0 1rem}
input,textarea,button{font:inherit;width:100%;box-sizing:border-box;margin:.3rem 0 1rem;padding:.6rem}
textarea{height:8rem}#out{white-space:pre-wrap}</style></head><body>
<h1>Instagram → Tandoor</h1>
<label>Instagram link<input id=url placeholder="https://www.instagram.com/p/..."></label>
<label>Or paste the caption<textarea id=text></textarea></label>
<label>Import token<input id=tok type=password></label>
<button id=go>Import</button><p id=out></p>
<script>
tok.value=localStorage.tok||"";
go.onclick=async()=>{localStorage.tok=tok.value;out.textContent="Importing… (this takes 10–40 s)";go.disabled=true;
try{const r=await fetch("import",{method:"POST",headers:{"Content-Type":"application/json",Authorization:"Bearer "+tok.value},
body:JSON.stringify({url:url.value||null,text:text.value||null})});const j=await r.json();
if(r.ok){out.innerHTML="";const a=document.createElement("a");a.href=j.link;a.textContent=j.message;out.append(a)}
else out.textContent="Error: "+(j.detail||r.status)}catch(e){out.textContent="Error: "+e}go.disabled=false};
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def form() -> str:
    return FORM
