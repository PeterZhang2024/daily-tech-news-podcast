#!/usr/bin/env python3
# Mirror sync fallback: a push touching this file triggers the update workflow.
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
import email.utils
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

# Primary source is the renamed 芯跳加速 feed (from 2026-12-16); the old
# 每日科技新闻 feed is merged in so earlier episodes are never lost.
SOURCE_FEEDS = [
    "https://muse.ai/podcasts/feed/1282833584924172/"
    "8ea8ec9a-2732-4302-87f0-4be98c2b0804",
    "https://muse.ai/podcasts/feed/1282833584924172/"
    "8e584f74-e1f1-49ae-896c-f6dc8e6f25a1",
    # Original 个人播客 feed holds the 2026-12-13/14 episodes.
    "https://muse.ai/podcasts/feed/1282833584924172/"
    "8f092118-5c7c-43d1-97b6-e01cf2750e9b",
]
SOURCE_FEED = SOURCE_FEEDS[0]
PAGES_BASE = "https://peterzhang2024.github.io/daily-tech-news-podcast"
# Loudness normalization (Peter's decision 2026-12-16): episodes published
# on/after this date are normalized (two-pass loudnorm, ~-16 LUFS,
# true peak <= -1 dBTP, 44.1kHz CBR 128kbps), hosted in this repo under
# audio/<guid>.mp3, and the mirror enclosure points at the normalized file.
NORMALIZE_SINCE = datetime(2026, 12, 16, tzinfo=timezone.utc)
MANIFEST = "normalized.json"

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
    set_text(channel, "link", f"{PAGES_BASE}/")
    atom_link = channel.find("{http://www.w3.org/2005/Atom}link")
    if atom_link is None:
        atom_link = ET.SubElement(channel, "{http://www.w3.org/2005/Atom}link")
    atom_link.set("href", f"{PAGES_BASE}/feed.xml")
    atom_link.set("rel", "self")
    atom_link.set("type", "application/rss+xml")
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
    set_text(image, "link", f"{PAGES_BASE}/")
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
        if item.find("link") is None:
            set_text(item, "link", f"{PAGES_BASE}/")
        guid = (item.findtext("guid") or "").strip()
        enc = item.find("enclosure")
        local = os.path.join("audio", f"{guid}.mp3") if guid else ""
        if enc is not None and local and os.path.isfile(local):
            enc.set("url", f"{PAGES_BASE}/audio/{guid}.mp3")
            enc.set("length", str(os.path.getsize(local)))
            enc.set("type", "audio/mpeg")

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "podcast-rss-mirror/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def merge_sources(xml_list):
    """Channel from first feed; items merged, deduped by guid, newest first."""
    root = ET.fromstring(xml_list[0])
    channel = root.find("channel")
    seen, items = set(), []
    for data in xml_list:
        ch = ET.fromstring(data).find("channel")
        for item in ch.findall("item"):
            guid = (item.findtext("guid") or "").strip()
            if guid and guid in seen:
                continue
            seen.add(guid)
            items.append(item)
    def pub(item):
        try:
            return email.utils.parsedate_to_datetime(item.findtext("pubDate"))
        except Exception:
            return datetime.min.replace(tzinfo=timezone.utc)
    items.sort(key=pub, reverse=True)
    for item in channel.findall("item"):
        channel.remove(item)
    for item in items:
        channel.append(item)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def measure_loudness(path):
    out = subprocess.run(
        ["ffmpeg", "-i", path, "-af", "loudnorm=print_format=json",
         "-f", "null", "-"], capture_output=True, text=True)
    m = re.search(r"\{[^}]*\"input_i\"[^}]*\}", out.stderr, re.S)
    if not m:
        raise RuntimeError(f"loudnorm measure failed for {path}")
    return json.loads(m.group(0))


def normalize_episode(item, manifest):
    guid = (item.findtext("guid") or "").strip()
    enc = item.find("enclosure")
    if not guid or enc is None:
        return
    try:
        pub = email.utils.parsedate_to_datetime(item.findtext("pubDate"))
    except Exception:
        return
    if pub < NORMALIZE_SINCE:
        return
    dest = os.path.join("audio", f"{guid}.mp3")
    # VibeVoice 7B audio may arrive as base64 chunks (push_files is UTF-8 only)
    chunk_dir = os.path.join("audio_chunks", guid)
    if not os.path.isfile(dest) and os.path.isdir(chunk_dir):
        import base64 as _b64
        parts = sorted(os.listdir(chunk_dir))
        os.makedirs("audio", exist_ok=True)
        with open(dest, "wb") as f:
            for p in parts:
                f.write(_b64.b64decode(open(os.path.join(chunk_dir, p)).read()))
        print(f"reassembled {dest} from {len(parts)} chunks")
    if os.path.isfile(dest) and guid in manifest:
        return
    os.makedirs("audio", exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        raw = os.path.join(td, "raw.mp3")
        with open(raw, "wb") as f:
            f.write(fetch(enc.get("url")))
        m = measure_loudness(raw)
        filt = ("loudnorm=I=-16:TP=-1.0:LRA=11"
                f":measured_I={m['input_i']}:measured_TP={m['input_tp']}"
                f":measured_LRA={m['input_lra']}"
                f":measured_thresh={m['input_thresh']}"
                f":offset={m['target_offset']}:linear=true")
        tmp = os.path.join(td, "out.mp3")
        subprocess.run(
            ["ffmpeg", "-y", "-i", raw, "-af", filt, "-ar", "44100",
             "-codec:a", "libmp3lame", "-b:a", "128k", tmp],
            check=True, capture_output=True, text=True)
        v = measure_loudness(tmp)
        i, tp = float(v["input_i"]), float(v["input_tp"])
        if not (-18.5 <= i <= -14.5) or tp > -0.9:
            raise RuntimeError(
                f"normalized {guid} out of spec: {i} LUFS, TP {tp}")
        os.replace(tmp, dest)
    manifest[guid] = {
        "file": dest, "bytes": os.path.getsize(dest),
        "integrated_lufs": i, "true_peak_dbtp": tp,
        "source_url": enc.get("url"),
    }
    print(f"normalized {guid}: {i} LUFS, TP {tp} dBTP, "
          f"{manifest[guid]['bytes']} bytes")


def normalize_all(merged_xml):
    manifest = {}
    if os.path.isfile(MANIFEST):
        manifest = json.load(open(MANIFEST))
    root = ET.fromstring(merged_xml)
    for item in root.find("channel").findall("item"):
        normalize_episode(item, manifest)
    with open(MANIFEST, "w") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2, sort_keys=True)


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
    ap.add_argument("--source", default=None,
                    help="single source override (default: merge SOURCE_FEEDS)")
    ap.add_argument("--source-file")
    ap.add_argument("--normalize", action="store_true",
                    help="loudness-normalize new episodes into audio/")
    ap.add_argument("--out", default="feed.xml")
    args = ap.parse_args()

    if args.source_file:
        data = open(args.source_file, "rb").read()
    elif args.source:
        data = fetch(args.source)
    else:
        data = merge_sources([fetch(u) for u in SOURCE_FEEDS])
    if args.normalize:
        normalize_all(data)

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
# Mirror sync fallback trigger 2026-12-27 (10:10 check: feed still on 2026-12-26 episode).
# Mirror sync fallback trigger 2026-12-28 (10:10 check: feed still on 2026-12-27 episode; 7B chunks+normalized pushed first).

# Mirror sync trigger 2026-12-29 (7B chunks+normalized pushed; feed sync requested).
# trigger mirror sync for 2026-12-30 episode
