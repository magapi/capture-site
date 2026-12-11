#!/usr/bin/env python3
"""capture-site: capture web pages, or a whole site through its sitemap,
as a PDF for humans and Markdown for LLMs, with video links listed and, on request,
the images saved page by page.

Why: `chrome --headless --print-to-pdf` silently produces blank pages on sites whose
content only appears when you scroll (IntersectionObserver reveals, Framer, GSAP...).
This tool really scrolls each page, forces reveal animations, opens collapsed blocks,
then checks its own output.

  python3 capture_site.py URL [URL ...] -o out
  python3 capture_site.py --sitemap https://site.com/sitemap.xml --exclude '/blog/' -o out
  python3 capture_site.py --sitemap https://site.com/sitemap.xml --list
  python3 capture_site.py URL --images -o out     # also save the images of each page

Never asks anything. Exit code: 0 all pages OK, 1 at least one page flagged (read the
WARNING lines), 2 nothing to capture (bad arguments, unreadable sitemap).
"""
import argparse
import csv
import datetime
import gzip
import json
import os
import re
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from markdownify import markdownify
from PIL import Image, ImageStat
from playwright.sync_api import sync_playwright
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

VIEWPORT = {"width": 1440, "height": 1000}
SCALE = 2
A4 = (595.0, 842.0)        # points
MIN_TEXT_CHARS = 200       # less text than this: the page is probably empty
MIN_IMAGE_BYTES = 1500     # smaller files are icons or tracking pixels
SITEMAP_USER_AGENT = "Mozilla/5.0 (compatible; capture-site)"   # urllib's own is often refused

# Kill animations and transitions, and show what a script left at opacity 0.
FORCE_VISIBLE = """() => {
  const s = document.createElement('style');
  s.textContent = `*,*::before,*::after{animation-duration:0s!important;animation-delay:0s!important;
    transition-duration:0s!important;transition-delay:0s!important}
    [style*="opacity: 0"],[style*="opacity:0"]{opacity:1!important}`;
  document.head.appendChild(s);
}"""

# Write the resolved absolute address of every image, iframe and video on the live DOM
# (lazy-loading attributes, srcset and relative paths no longer matter), and turn large
# CSS backgrounds into a data-cs-bg attribute. minPx: smallest background kept.
ANNOTATE_MEDIA = r"""(minPx) => {
  const abs = u => { try { return new URL(u, document.baseURI).href; } catch (e) { return null; } };
  const mark = (el, u) => { if (u && !u.startsWith('data:')) el.setAttribute('data-cs-src', abs(u)); };
  for (const im of document.querySelectorAll('img')) {
    mark(im, im.currentSrc || im.getAttribute('src') || im.getAttribute('data-src')
             || im.getAttribute('data-lazy-src') || im.getAttribute('data-original'));
    im.setAttribute('data-cs-w', im.naturalWidth || 0);
    im.setAttribute('data-cs-h', im.naturalHeight || 0);
  }
  for (const f of document.querySelectorAll('iframe'))
    mark(f, f.getAttribute('src') || f.getAttribute('data-src'));
  for (const v of document.querySelectorAll('video'))
    mark(v, v.currentSrc || v.getAttribute('src') || v.querySelector('source')?.getAttribute('src'));
  for (const el of document.querySelectorAll('body *:not(img)')) {
    const m = getComputedStyle(el).backgroundImage.match(/url\(["']?([^"')]+)["']?\)/);
    const r = el.getBoundingClientRect();
    if (m && !m[1].startsWith('data:') && r.width >= minPx && r.height >= minPx)
      el.setAttribute('data-cs-bg', abs(m[1]));
  }
}"""

# Hosts whose iframes are videos (subdomains included).
VIDEO_HOSTS = ("youtube.com", "youtube-nocookie.com", "youtu.be", "vimeo.com", "loom.com",
               "wistia.com", "wistia.net", "vidalytics.com", "dailymotion.com",
               "sproutvideo.com", "vids.io", "tella.tv")
# Embed address -> the address a person would open.
EMBED_TO_WATCH = [
    (re.compile(r"youtube(?:-nocookie)?\.com/embed/([\w-]+)"), "https://www.youtube.com/watch?v={}"),
    (re.compile(r"player\.vimeo\.com/video/(\d+)"), "https://vimeo.com/{}"),
    (re.compile(r"loom\.com/embed/(\w+)"), "https://www.loom.com/share/{}"),
]
EXT_BY_TYPE = {"image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png", "image/webp": ".webp",
               "image/gif": ".gif", "image/svg+xml": ".svg", "image/avif": ".avif"}
IMAGE_EXTS = set(EXT_BY_TYPE.values()) | {".jpeg"}


@dataclass
class Options:
    out: str
    pdf: bool
    md: bool
    images: bool
    min_image_px: int
    accordions: bool
    wait_ms: int
    user_agent: Optional[str]   # None: Playwright's standard headless Chrome user agent


@dataclass
class Page:
    url: str
    slug: str
    title: str = ""
    markdown: Optional[str] = None
    screenshot: Optional[str] = None
    images: list = field(default_factory=list)   # dicts: file, alt, src
    videos: list = field(default_factory=list)   # dicts: kind, url
    warnings: list = field(default_factory=list)


# ---------- which pages ------------------------------------------------------

def fetch(url, user_agent):
    req = urllib.request.Request(url, headers={"User-Agent": user_agent or SITEMAP_USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


def sitemap_urls(url, user_agent=None, depth=0):
    """Page addresses of a sitemap, following sitemap indexes up to two levels down."""
    root = ET.fromstring(fetch(url, user_agent))
    locs = [e.text.strip() for e in root.iter() if e.tag.endswith("loc") and e.text]
    if root.tag.endswith("sitemapindex") and depth < 2:
        return [u for child in locs for u in sitemap_urls(child, user_agent, depth + 1)]
    return locs


def select_urls(urls, include, exclude, limit):
    kept = [u for u in dict.fromkeys(urls)                      # dedupe, keep order
            if (not include or re.search(include, u)) and not (exclude and re.search(exclude, u))]
    return kept[:limit] if limit else kept


def slug_of(url, index):
    p = urlparse(url)
    name = (p.netloc + p.path).strip("/").replace("/", "__") or "home"
    return f"{index:03d}-" + re.sub(r"[^A-Za-z0-9_.-]+", "-", name)[:90]


# ---------- in the browser ---------------------------------------------------

def reveal(page):
    """Scroll down in steps so that every reveal-on-scroll fires, then back to the top."""
    y, height = 0, page.evaluate("document.body.scrollHeight")
    while y < height:
        page.evaluate(f"window.scrollTo(0, {y})")
        page.wait_for_timeout(320)
        y += 500
        height = page.evaluate("document.body.scrollHeight")   # lazy sections grow the page
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    page.wait_for_timeout(1200)
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(800)


def open_accordions(page):
    for selector in ("button[aria-expanded='false']", "[role='button'][aria-expanded='false']", "summary"):
        for el in page.query_selector_all(selector):
            try:
                el.click(timeout=1500)
                page.wait_for_timeout(180)
            except Exception:
                pass   # hidden or detached element: best effort only


# ---------- Markdown, images, videos -----------------------------------------

def watch_url(url):
    for pattern, template in EMBED_TO_WATCH:
        m = pattern.search(url)
        if m:
            return template.format(m.group(1))
    return url


def is_video_host(url):
    host = urlparse(url).netloc.lower()
    return any(host == h or host.endswith("." + h) for h in VIDEO_HOSTS)


def image_filename(url, number, content_type):
    path = urlparse(url).path
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", os.path.splitext(os.path.basename(path))[0]).strip("-")[:40]
    ext = EXT_BY_TYPE.get((content_type or "").split(";")[0].strip().lower())
    if not ext:
        ext = os.path.splitext(path)[1].lower()
        ext = ext if ext in IMAGE_EXTS else ".jpg"
    return f"{number:02d}-{stem or 'image'}{ext}"


def link_paragraph(soup, label, url):
    p = soup.new_tag("p")
    p.string = label
    if url:
        a = soup.new_tag("a", href=url)
        a.string = url
        p.append(a)
    return p


def replace_videos(soup, root):
    """Each video becomes a visible line with its address, where it was. Returns
    (videos found, number of streamed videos whose address is only in the network traffic)."""
    videos, streamed = [], 0
    for frame in root.find_all("iframe"):
        url = frame.get("data-cs-src")
        if url and is_video_host(url):
            url = watch_url(url)
            videos.append({"kind": "embed", "url": url})
            frame.replace_with(link_paragraph(soup, "VIDEO (embed): ", url))
        else:
            frame.decompose()
    for video in root.find_all("video"):
        url = video.get("data-cs-src")
        if url and not url.startswith("blob:"):
            videos.append({"kind": "file", "url": url})
            video.replace_with(link_paragraph(soup, "VIDEO (file): ", url))
        else:
            streamed += 1
            video.replace_with(link_paragraph(soup, "VIDEO (stream): see videos.md", None))
    return videos, streamed


def save_images(soup, root, page, ctx, opts, stats):
    """Download the images of the page into images/<slug>/ and point the <img> tags at them,
    so that each image stays where it appears in the text."""
    for source in root.select("picture source"):
        source.decompose()
    for el in root.select("[data-cs-bg]"):            # CSS background -> a real <img>
        el.insert(0, soup.new_tag("img", attrs={"data-cs-src": el["data-cs-bg"], "alt": "(background)"}))

    folder = os.path.join(opts.out, "images", page.slug)
    done = {}                                          # url -> local path | "small" | None (failed)
    for img in root.find_all("img"):
        url = img.get("data-cs-src")
        w, h = int(img.get("data-cs-w") or 0), int(img.get("data-cs-h") or 0)
        if not url:
            img.decompose()
            continue
        if w and h and max(w, h) < opts.min_image_px:
            stats["small"] += 1
            img.decompose()
            continue
        if url not in done:
            done[url] = download_image(url, folder, page, img.get("alt", "").strip(), ctx, stats)
        local = done[url]
        if local == "small":
            img.decompose()
            continue
        img.attrs = {"src": local or url, "alt": img.get("alt", "")}   # failed: keep the remote address


def download_image(url, folder, page, alt, ctx, stats):
    try:
        resp = ctx.request.get(url, timeout=30000)
        body = resp.body() if resp.ok else b""
    except Exception:
        body = b""
    if not body:
        stats["failed"] += 1
        return None
    if len(body) < MIN_IMAGE_BYTES:
        stats["small"] += 1
        return "small"
    name = image_filename(url, len(page.images) + 1, resp.headers.get("content-type"))
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name), "wb") as f:
        f.write(body)
    local = f"images/{page.slug}/{name}"
    page.images.append({"file": local, "alt": alt, "src": url})
    stats["saved"] += 1
    return local


def to_markdown(html, page, ctx, opts, stats, streams):
    soup = BeautifulSoup(html, "html.parser")
    for header in soup.find_all("header"):          # the site header is the one holding the menu
        if header.find("nav"):
            header.decompose()
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
        tag.decompose()
    root = soup.find("main") or soup.body or soup

    page.videos, streamed = replace_videos(soup, root)
    page.videos += [{"kind": "stream", "url": s} for s in dict.fromkeys(streams)]
    if streamed and not streams:
        page.videos.append({"kind": "stream", "url": "(streamed video, address not detected)"})
    if opts.images:
        save_images(soup, root, page, ctx, opts, stats)
    else:
        for img in root.find_all("img"):
            img.decompose()

    md = re.sub(r"\n{3,}", "\n\n", markdownify(str(root), heading_style="ATX")).strip()
    lines = md.split("\n")                          # drop repeated lines (marquees, banners)
    return "\n".join(ln for i, ln in enumerate(lines) if i == 0 or not ln.strip() or ln != lines[i - 1])


def capture_page(ctx, page, opts, stats, tmpdir):
    tab = ctx.new_page()
    streams = []
    tab.on("request", lambda req: streams.append(req.url) if ".m3u8" in req.url.split("?")[0] else None)
    try:
        # domcontentloaded, not networkidle: a streaming video keeps the network busy forever
        tab.goto(page.url, wait_until="domcontentloaded", timeout=60000)
        tab.wait_for_timeout(opts.wait_ms)
        tab.evaluate(FORCE_VISIBLE)
        reveal(tab)
        if opts.accordions:
            open_accordions(tab)
            tab.wait_for_timeout(800)
        page.title = tab.title()
        if opts.md:
            tab.evaluate(ANNOTATE_MEDIA, opts.min_image_px)
            page.markdown = to_markdown(tab.content(), page, ctx, opts, stats, streams)
            if len(page.markdown) < MIN_TEXT_CHARS:
                page.warnings.append(f"only {len(page.markdown)} characters of text")
        if opts.pdf:
            page.screenshot = os.path.join(tmpdir, page.slug + ".png")
            tab.screenshot(path=page.screenshot, full_page=True)
            if ImageStat.Stat(Image.open(page.screenshot).convert("L")).stddev[0] < 3:
                page.warnings.append("capture looks blank")
    except Exception as e:
        page.warnings.append(f"failed: {e}")
    finally:
        tab.close()


# ---------- outputs ----------------------------------------------------------

def write_pdf(pages, path):
    """One continuous screenshot per page, cut into A4 slices."""
    pdf = canvas.Canvas(path, pagesize=A4)
    width, height = A4
    count = 0
    for page in pages:
        if not page.screenshot:
            continue
        shot = Image.open(page.screenshot).convert("RGB")
        slice_h = int(shot.width * height / width)
        for top in range(0, shot.height, slice_h):
            chunk = shot.crop((0, top, shot.width, min(top + slice_h, shot.height)))
            drawn_h = height * chunk.height / slice_h
            pdf.drawImage(ImageReader(chunk), 0, height - drawn_h, width=width, height=drawn_h)
            pdf.showPage()
            count += 1
    pdf.save()
    return count


def write_markdown(pages, out):
    os.makedirs(os.path.join(out, "pages"), exist_ok=True)
    today = datetime.date.today().isoformat()
    pages = [p for p in pages if p.markdown is not None]
    for p in pages:
        front = f"---\nurl: {p.url}\ntitle: {json.dumps(p.title, ensure_ascii=False)}\ncaptured: {today}\n---\n\n"
        with open(os.path.join(out, "pages", p.slug + ".md"), "w", encoding="utf-8") as f:
            f.write(front + p.markdown.replace("](images/", "](../images/") + "\n")   # pages/ is one level down
    with open(os.path.join(out, "site.md"), "w", encoding="utf-8") as f:
        f.write("\n\n---\n\n".join(f"# {p.title or p.url}\n\nSource: {p.url}\n\n{p.markdown}\n" for p in pages))

    videos = [(p.url, v["kind"], v["url"]) for p in pages for v in p.videos]
    if videos:
        with open(os.path.join(out, "videos.md"), "w", encoding="utf-8") as f:
            f.write("# Videos found\n\n| Page | Type | Video |\n|---|---|---|\n")
            f.writelines(f"| {page} | {kind} | {url} |\n" for page, kind, url in videos)
    images = [(p.slug, p.url, i["file"], i["alt"], i["src"]) for p in pages for i in p.images]
    if images:
        with open(os.path.join(out, "images.csv"), "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows([("page", "page_url", "file", "alt", "source_url"), *images])
    return len(videos)


# ---------- command line -----------------------------------------------------

def parse_args():
    ap = argparse.ArgumentParser(
        description="Capture web pages, or a site through its sitemap, as PDF and Markdown, "
                    "with video links and, on request, the images of each page. Never asks anything.",
        epilog="Exit code: 0 all pages OK, 1 at least one page flagged, 2 nothing to capture.")
    ap.add_argument("urls", nargs="*", metavar="URL", help="page addresses")
    ap.add_argument("--sitemap", metavar="URL", help="sitemap.xml or sitemap index: capture its pages")
    ap.add_argument("-o", "--out", metavar="DIR", default="capture-out",
                    help="output directory (default capture-out)")
    ap.add_argument("--format", choices=["pdf", "md", "both"], default="both",
                    help="pdf: visual copy, md: text for LLMs, both (default)")
    ap.add_argument("--include", metavar="REGEX", help="keep only the addresses that match")
    ap.add_argument("--exclude", metavar="REGEX", help="drop the addresses that match")
    ap.add_argument("--limit", metavar="N", type=int, help="capture at most N pages")
    ap.add_argument("--list", action="store_true",
                    help="only print the addresses that would be captured, then stop")
    ap.add_argument("--images", action="store_true",
                    help="also save the images of each page, linked where they appear in the Markdown")
    ap.add_argument("--min-image-px", metavar="PX", type=int, default=100,
                    help="with --images: skip images smaller than PX on both sides (default 100)")
    ap.add_argument("--no-accordions", action="store_true",
                    help="do not click collapsed blocks (use it when a site opens a modal instead)")
    ap.add_argument("--wait", metavar="MS", type=int, default=2500,
                    help="milliseconds to wait after loading (default 2500)")
    ap.add_argument("--user-agent", metavar="TEXT",
                    help="how the tool introduces itself to sites (default: standard headless Chrome)")
    return ap.parse_args()


def stop(message):
    print(message, file=sys.stderr)
    sys.exit(2)


def main():
    args = parse_args()
    urls = list(args.urls)
    if args.sitemap:
        try:
            urls += sitemap_urls(args.sitemap, args.user_agent)
        except Exception as e:
            stop(f"Cannot read the sitemap {args.sitemap}: {e}")
    urls = select_urls(urls, args.include, args.exclude, args.limit)
    if not urls:
        stop("No page to capture: give addresses or --sitemap.")
    if args.list:
        print("\n".join(urls) + f"\n\n{len(urls)} pages")
        return

    opts = Options(out=args.out, pdf=args.format != "md", md=args.format != "pdf",
                   images=args.images, min_image_px=args.min_image_px,
                   accordions=not args.no_accordions, wait_ms=args.wait, user_agent=args.user_agent)
    os.makedirs(opts.out, exist_ok=True)
    pages = [Page(url, slug_of(url, i)) for i, url in enumerate(urls, 1)]
    stats = Counter()

    with tempfile.TemporaryDirectory() as tmpdir, sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport=VIEWPORT, device_scale_factor=SCALE, user_agent=opts.user_agent)
        for i, page in enumerate(pages, 1):
            capture_page(ctx, page, opts, stats, tmpdir)
            if any(w.startswith("failed") for w in page.warnings):
                status = "FAILED"
            elif opts.md:
                status = f"{len(page.images)} images, {len(page.videos)} videos"
            else:
                status = "captured"
            print(f"[{i}/{len(pages)}] {page.url} -> {status}")
        browser.close()
        if opts.pdf:
            print(f"\n{opts.out}/site.pdf: {write_pdf(pages, os.path.join(opts.out, 'site.pdf'))} pages")

    if opts.md:
        n_videos = write_markdown(pages, opts.out)
        print(f"{opts.out}/site.md and {opts.out}/pages/: one Markdown file per page")
        if opts.images:
            print(f"Images: {stats['saved']} saved in {opts.out}/images/, "
                  f"{stats['small']} skipped as too small, {stats['failed']} failed")
        print(f"Videos: {n_videos}" + (f", listed in {opts.out}/videos.md" if n_videos else ""))

    flagged = [p for p in pages if p.warnings]
    print(f"\nCheck: {len(pages) - len(flagged)}/{len(pages)} pages OK")
    for p in flagged:
        print(f"  WARNING {p.url}: {', '.join(p.warnings)}")
    if stats["failed"]:
        print(f"  WARNING {stats['failed']} images could not be downloaded: the Markdown keeps their address.")
    if flagged:
        print("  -> open these pages in the PDF or the Markdown before relying on them.")
        sys.exit(1)


if __name__ == "__main__":
    main()
