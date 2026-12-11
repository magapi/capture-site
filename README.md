# capture-site

Capture web pages, or a whole site through its sitemap, as a **PDF for humans** and **Markdown for LLMs**. Video links are listed, and on request (`--images`) the images are saved page by page and linked where they appear in the text. It also works on sites whose content only appears when you scroll.

## The problem

`chrome --headless --print-to-pdf` silently fails on modern sites (Framer, GSAP, anything using IntersectionObserver reveals). Content stays at `opacity: 0` until it scrolls into view, so the PDF only contains the navigation bar repeated on every page. The file has many pages and weighs several MB, so it looks fine. Nothing tells you it is empty.

`capture-site` scrolls each page for real, forces reveal animations, opens collapsed blocks (FAQ, accordions), and then checks its own output.

## Install

```bash
pip install -r requirements.txt
playwright install chromium
```

Python 3.9+.

## Usage

```bash
# a few pages
python3 capture_site.py https://example.com https://example.com/pricing -o out

# a whole site, from its sitemap (sitemap indexes are followed)
python3 capture_site.py --sitemap https://example.com/sitemap.xml -o out

# choose the scope first, then capture
python3 capture_site.py --sitemap https://example.com/sitemap.xml --exclude '/blog/' --list
python3 capture_site.py --sitemap https://example.com/sitemap.xml --exclude '/blog/' --limit 40 -o out

# only Markdown (fast, small)
python3 capture_site.py --sitemap https://example.com/sitemap.xml --format md -o out

# with the images of each page
python3 capture_site.py https://example.com --images -o out
```

| Option | Meaning |
|---|---|
| `--sitemap URL` | take page URLs from a sitemap or sitemap index |
| `--include REGEX` / `--exclude REGEX` | keep / drop URLs matching the regex |
| `--limit N` | stop after N pages |
| `--list` | print the URLs that would be captured, capture nothing |
| `--format pdf\|md\|both` | default `both` |
| `--images` | also save the images of each page (off by default: a long page can hold 10 MB of images) |
| `--min-image-px N` | with `--images`: skip images smaller than N px on both sides (icons, tracking pixels), default 100 |
| `--no-accordions` | do not click collapsed blocks (some sites open a modal instead) |
| `--wait MS` | wait after load, default 2500 |
| `--user-agent TEXT` | how the tool introduces itself to sites, default the standard headless Chrome user agent |
| `-o DIR` | output directory |

## Output

```
out/
  site.pdf            visual copy, A4, one continuous capture per page
  site.md             all pages in one Markdown file
  pages/
    001-example.com__index.md     one file per page: url / title / date in the front matter
  videos.md           every video found, with its page
  images/             with --images: the images of each page, numbered in reading order
    001-example.com__index/
      01-hero.jpg
      02-team.png
  images.csv          with --images: page, page URL, local file, alt text, source URL
```

With `--images`, images are linked in the Markdown at the exact place where they appear, with their alt text:

```markdown
## Our team

![Site crew at work](images/001-example.com__index/02-team.png)
```

So an image is always attached to its page by its folder, by its position in the text, and by `images.csv`. Videos appear in the text as `VIDEO (embed): <url>` and are all gathered in `videos.md`. Detected: YouTube, Vimeo, Loom, Wistia, Vidalytics and other embeds, `<video>` files, and streamed videos (the `.m3u8` address is read from the network traffic). Video files are not downloaded, only their address.

Use the **Markdown** for anything an AI or a search tool has to read. The PDF is made of screenshots: it is the faithful visual copy, but its text is not selectable or searchable, and it can be heavy (about 17 MB for a long home page).

## For AI agents and scripts

- The tool never asks a question: every choice is an option, so it runs unattended.
- On a sitemap, run `--list` first, decide the scope with `--include`, `--exclude` and `--limit`, then capture.
- Read `site.md` (or `pages/*.md`): it is the text. The PDF is screenshots, it has no extractable text.
- Videos are in `videos.md`. With `--images`, `images.csv` maps every image to its page, its alt text and its source.
- Trust the exit code, not the presence of files:

| Exit code | Meaning |
|---|---|
| `0` | every page passed the self-check |
| `1` | at least one page is flagged: read the `WARNING` lines, open those pages |
| `2` | nothing was captured: bad arguments, no address, unreadable sitemap |

## Self-check

At the end the tool prints `Check: N/M pages OK` and warns about every page whose Markdown has less than 200 characters, whose capture is a uniform blank image, or that failed to load. It also reports how many images were saved, skipped as too small, or failed. A warning means: open that page before relying on it, and the exit code is then `1`.

## Limits

- Pages behind a login are not supported.
- In the Markdown, `<nav>`, `<footer>` and any `<header>` that contains a menu are removed to keep the content. If a site puts real content there, use the PDF.
- Images come from `<img>`, `<picture>` and CSS backgrounds of at least 100 x 100 px. Images drawn in `<canvas>` or inline `<svg>` are not captured. Alt text is whatever the site provides: many sites leave it empty.
- Image files that cannot be downloaded keep their remote address in the Markdown.
- It loads with `domcontentloaded` plus a fixed wait, not `networkidle`, because a streaming video keeps the network busy forever. Very slow sites may need a larger `--wait`.

## Responsible use

capture-site only reads pages any visitor can open: it does not log in, bypass paywalls or solve captchas. What you capture still belongs to its authors. You are responsible for respecting each site's terms of use, its `robots.txt`, copyright and data-protection law (GDPR in the EU), especially before republishing anything or capturing a whole site. By default it uses the standard headless Chrome user agent, which sites can recognize as automated. Use `--user-agent` to identify yourself.

## Test

```bash
python3 tests/smoke_test.py
```

It serves a small local site (scroll-reveal sections, an accordion, images, a CSS background, embedded and streamed videos, a sitemap index) and checks that the hidden text ends up in the Markdown, that each image sits between the right paragraphs, and that all the videos are listed.

## License

MIT
