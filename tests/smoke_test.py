"""Smoke test: serve tests/site locally, capture it through its sitemap index, check the output."""
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PORT = 8765  # must match the URLs in tests/site/sitemap*.xml

EXPECTED = [
    "only appears when you scroll",   # revealed by IntersectionObserver
    "Second reveal",
    "hidden inside this collapsed block",  # <details>
    "only visible after clicking",    # aria-expanded button
]


def main():
    server = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(PORT), "--bind", "127.0.0.1",
         "--directory", os.path.join(HERE, "site")],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        with tempfile.TemporaryDirectory() as out:
            r = subprocess.run(
                [sys.executable, os.path.join(ROOT, "capture_site.py"),
                 "--sitemap", f"http://127.0.0.1:{PORT}/sitemap.xml",
                 "--exclude", "blog", "--images", "-o", out],
                capture_output=True, text=True)
            print(r.stdout)
            assert r.returncode == 0, r.stderr
            md = open(os.path.join(out, "site.md"), encoding="utf-8").read()
            missing = [t for t in EXPECTED if t not in md]
            assert not missing, f"missing from Markdown: {missing}"
            assert "A blog post" not in md, "--exclude did not work"

            # images: saved per page, linked where they appear, tiny ones skipped
            g = [d for d in os.listdir(os.path.join(out, "images")) if "gallery" in d]
            assert g, "no image folder for the gallery page"
            files = sorted(os.listdir(os.path.join(out, "images", g[0])))
            assert len(files) == 3, f"expected 3 images (hero, team, css background), got {files}"
            assert not any("icon" in f for f in files), "tiny icon was not skipped"
            hero = md.index("![Hero alt text](images/")
            between = md.index("Text between the hero and the team photo")
            team = md.index("![Team photo](images/")
            assert hero < between < team, "images are not at their place in the text"
            assert "![Lazy hero again](images/" in md
            assert "![(background)](images/" in md
            gallery_md = next(f for f in os.listdir(os.path.join(out, "pages")) if "gallery" in f)
            page_md = open(os.path.join(out, "pages", gallery_md), encoding="utf-8").read()
            assert "](../images/" in page_md, "per-page Markdown must point one level up"
            assert "footer text" not in md and "Menu" not in md
            assert "SITE LOGO TEXT" not in md, "the site header was not removed"
            assert 'title: "Gallery: l\'atelier \\"test\\""' in page_md, "title not safely quoted"

            # videos: embed, file, streams
            vids = open(os.path.join(out, "videos.md"), encoding="utf-8").read()
            for needle in ["youtube.com/watch?v=abc123XYZ_-", "clip.mp4", "master.m3u8"]:
                assert needle in vids, f"video not listed: {needle}"
            assert "VIDEO (embed): " in md
            assert os.path.getsize(os.path.join(out, "images.csv")) > 50
            assert os.path.getsize(os.path.join(out, "site.pdf")) > 5000, "PDF too small"
            assert "Check: 3/3 pages OK" in r.stdout

        # exit codes: a flagged page gives 1, nothing to capture gives 2
        with tempfile.TemporaryDirectory() as out:
            r = subprocess.run([sys.executable, os.path.join(ROOT, "capture_site.py"),
                                f"http://127.0.0.1:{PORT}/missing.html", "--format", "md",
                                "--user-agent", "smoke-test", "-o", out],
                               capture_output=True, text=True)
            assert r.returncode == 1 and "WARNING" in r.stdout, f"empty page not flagged: {r.returncode}"
        r = subprocess.run([sys.executable, os.path.join(ROOT, "capture_site.py")],
                           capture_output=True, text=True)
        assert r.returncode == 2, f"no argument should exit 2, got {r.returncode}"
        print("OK")
    finally:
        server.terminate()


if __name__ == "__main__":
    main()
