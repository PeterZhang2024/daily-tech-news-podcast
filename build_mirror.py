#!/usr/bin/env python3
"""Build a directory-ready mirror of the 芯跳加速 RSS feed.

The Muse-generated feed is missing structured fields Apple Podcasts and
Spotify require (itunes:author, itunes:owner/email, category, zh-CN language).
This script fetches the source feed, preserves every item exactly (guid,
enclosure, pubDate), injects/fixes the channel metadata, and validates the
result against the fields both platforms check.

Usage:
    python3 build_mirror.py [--source URL | --source-file feed.xml] [--out feed.xml]

Default source is the current 芯跳加速 feed. The output is a static XML
file to host at a stable public URL (e.g. GitHub Pages). Re-run after each
daily episode publishes, then redeploy the file.
"""
import argparse
import sys
import urllib.request
import xml.etree.ElementTree as ET

SOURCE_FEED = (
    "https://muse.ai/podcasts/feed/1282833584924172/"
    "8e584f74-e1f1-49ae-896c-f6dc8e6f25a1"
)

SHOW = {
    "title": "芯跳加速",
    "author": "Jarvis 与 Peter",
    "owner_name": "Chi Zhang",
    "owner_email": "chizhang1981@gmail.com",
    "language": "zh-CN",
    "copyright": "© 2026 Peter",
    "description": (
        "《芯跳加速》每天早上10分钟，Jarvis与Peter带你看懂全球与中国最重要的科技新闻："
        "AI、芯片与算力、机器人、互联网平台和科技公司资本动态。"
        "不做流水账，每期一条主线。"
        "作者：Jarvis 与 Peter。联系邮箱：chizhang1981@gmail.com。"
        "节目为AI辅助制作，主持人声音为合成音色；内容仅供参考，不构成投资建议。"
    ),
    "keywords": "科技新闻,人工智能,AI,芯片,算力,机器人,互联网,科技公司,每日新闻",
    # New filename on cover change: platforms cache artwork by URL
    # (Spotify recommends a fresh URL for new cover art).
    "cover_url": (
        "https://peterzhang2024.github.io/daily-tech-news-podcast/cover-v2.jpg"
    ),
}

ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ET.register_namespace("itunes", ITUNES)
ET.register_namespace("content", "http://purl.org/rss/1.0/modules/content/")
ET.register_namespace("atom", "http://www.w3.org/2005/Atom")


def q(tag):
    return f"{{{ITUNES}}}{tag}"


def set_text(parent, tag, text):
    el = parent.find(tag)
    if el is None:
        el = ET.SubElement(parent, tag)
    el.text = text
    return el


def build(source_xml: bytes) -> bytes:
    root = ET.fromstring(source_xml)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("source feed has no <channel>")

    # Channel identity / language / rights
    set_text(channel, "title", SHOW["title"])
    set_text(channel, "language", SHOW["language"])
    set_text(channel, "copyright", SHOW["copyright"])
    set_text(channel, "description", SHOW["description"])
    set_text(channel, "managingEditor",
             f'{SHOW["owner_email"]} ({SHOW["owner_name"]})')

    # iTunes/Spotify structured fields (the ones currently missing)
    set_text(channel, q("author"), SHOW["author"])
    set_text(channel, q("summary"), SHOW["description"])
    set_text(channel, q("keywords"), SHOW["keywords"])
    set_text(channel, q("explicit"), "false")
    set_text(channel, q("type"), "episodic")

    owner = channel.find(q("owner"))
    if owner is None:
        owner = ET.SubElement(channel, q("owner"))
    set_text(owner, q("name"), SHOW["owner_name"])
    set_text(owner, q("email"), SHOW["owner_email"])

    # Categories: replace any existing with Technology + News > Tech News
    for cat in channel.findall(q("category")):
        channel.remove(cat)
    tech = ET.SubElement(channel, q("category"))
    tech.set("text", "Technology")
    news = ET.SubElement(channel, q("category"))
    news.set("text", "News")
    sub = ET.SubElement(news, q("category"))
    sub.set("text", "Tech News")

    # Channel cover: point both image/url and itunes:image at the
    # current cover file (fresh URL per cover version, avoids cache).
    image = channel.find("image")
    if image is None:
        image = ET.SubElement(channel, "image")
    set_text(image, "url", SHOW["cover_url"])
    set_text(image, "title", SHOW["title"])
    itunes_image = channel.find(q("image"))
    if itunes_image is None:
        itunes_image = ET.SubElement(channel, q("image"))
    itunes_image.set("href", SHOW["cover_url"])

    # Items: preserve guid/enclosure/pubDate; rename old show prefix in titles
    for item in channel.findall("item"):
        t = item.find("title")
        if t is not None and t.text and t.text.startswith("每日科技新闻"):
            t.text = "芯跳加速" + t.text[len("每日科技新闻"):]
        if item.find(q("author")) is None:
            set_text(item, q("author"), SHOW["author"])
        if item.find(q("explicit")) is None:
            set_text(item, q("explicit"), "false")
        if item.find(q("episodeType")) is None:
            set_text(item, q("episodeType"), "full")

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def validate(xml_bytes: bytes) -> list:
    """Return list of missing required fields (empty = ready)."""
    root = ET.fromstring(xml_bytes)
    ch = root.find("channel")
    checks = {
        "title": ch.findtext("title"),
        "language=zh-CN": ch.findtext("language") == "zh-CN",
        "itunes:author": ch.findtext(q("author")),
        "itunes:owner/name": ch.findtext(f"{q('owner')}/{q('name')}"),
        "itunes:owner/email": ch.findtext(f"{q('owner')}/{q('email')}"),
        "itunes:category": ch.find(q("category")) is not None,
        "itunes:explicit": ch.findtext(q("explicit")),
        "description": ch.findtext("description"),
        "image": (ch.find("image/url") is not None
                  or ch.find(q("image")) is not None),
        "items>=1": len(ch.findall("item")) >= 1,
        "item enclosure": all(
            i.find("enclosure") is not None for i in ch.findall("item")),
        "item guid": all(
            i.find("guid") is not None for i in ch.findall("item")),
    }
    return [k for k, v in checks.items() if not v]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=SOURCE_FEED)
    ap.add_argument("--source-file")
    ap.add_argument("--out", default="feed.xml")
    args = ap.parse_args()

    if args.source_file:
        data = open(args.source_file, "rb").read()
    else:
        req = urllib.request.Request(
            args.source, headers={"User-Agent": "podcast-rss-mirror/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()

    out = build(data)
    missing = validate(out)
    with open(args.out, "wb") as f:
        f.write(out)
    print(f"wrote {args.out} ({len(out)} bytes)")
    if missing:
        print("MISSING/FAILED checks:", ", ".join(missing))
        sys.exit(1)
    print("validation: all Apple/Spotify required fields present")


if __name__ == "__main__":
    main()
