#!/usr/bin/env python3
"""
Hindi newspaper generator — v4.0 (HTML+CSS→PDF)

Creates an 8-page broadsheet PDF using HTML/CSS templates + WeasyPrint.
Major architectural change from v3 (reportlab):
  • Jinja2 HTML templates for layout
  • CSS Grid/Flexbox for newspaper columns
  • WeasyPrint for high-fidelity HTML→PDF conversion
  • Same data pipeline: RSS feeds, image fetching, manual articles, ads
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import os
import random
import re
import textwrap
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from PIL import Image as PILImage

try:
    import feedparser
except ImportError:
    feedparser = None

import jinja2
import weasyprint

# ─── Paths ───────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).resolve().parent
FONT_DIR = BASE_DIR / "fonts"

def download_google_fonts_local() -> None:
    """Download fonts from Google Fonts URLs used by the page templates
    to a local directory so WeasyPrint doesn't need network access."""
    # Google Fonts CSS URLs found in templates
    css_urls = [
        "https://fonts.googleapis.com/css2?family=Martel:wght@400;700;900&family=Noto+Serif+Devanagari:wght@400;700;900&display=swap",
        "https://fonts.googleapis.com/css2?family=Mukta:wght@300;400;500;600;700;800&display=swap",
        "https://fonts.googleapis.com/css2?family=Mukta:wght@400;500;600;700;800&display=swap",
        "https://fonts.googleapis.com/css2?family=Mukta:wght@400;600;700&display=swap",
        "https://fonts.googleapis.com/css2?family=Mukta:wght@400;600;700;800&family=Yantramanav:wght@400;500;700;900&display=swap",
        "https://fonts.googleapis.com/css2?family=Mukta:wght@400;600;700;800&family=Yatra+One&display=swap",
    ]
    FONT_DIR.mkdir(parents=True, exist_ok=True)
    user_agent = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"
    session = requests.Session()
    session.headers.update({"User-Agent": user_agent})
    # Download each CSS and collect all @font-face rules
    all_font_faces: list[str] = []
    downloaded = set()
    for css_url in css_urls:
        try:
            resp = session.get(css_url, timeout=15)
            resp.raise_for_status()
            css_text = resp.text
            # Extract @font-face blocks (handling multi-line)
            for m in re.finditer(r"@font-face\s*\{", css_text):
                start = m.start()
                depth = 1
                i = m.end()
                while i < len(css_text) and depth > 0:
                    if css_text[i] == "{":
                        depth += 1
                    elif css_text[i] == "}":
                        depth -= 1
                    i += 1
                ff = css_text[start:i]
                # Find the font file URL
                src_match = re.search(r"url\(([^)]+)\)", ff)
                if src_match:
                    font_url = src_match.group(1).strip("'\"")
                    if font_url not in downloaded:
                        downloaded.add(font_url)
                        # Download the font file
                        try:
                            font_resp = session.get(font_url, timeout=30)
                            font_resp.raise_for_status()
                            # Determine filename from URL
                            fname = font_url.split("/")[-1].split("?")[0]
                            local_path = FONT_DIR / fname
                            local_path.write_bytes(font_resp.content)
                        except Exception as e:
                            print(f"⚠ Font download failed: {font_url}: {e}")
                all_font_faces.append(ff)
        except Exception as e:
            print(f"⚠ Google Fonts CSS download failed: {css_url}: {e}")
    # Save combined @font-face CSS
    if all_font_faces:
        css_content = "\n".join(all_font_faces)
        # Rewrite URLs to local paths: url(https://...) -> url(fonts/filename)
        def relocalize_url(m: re.Match) -> str:
            url = m.group(1).strip("'\"")
            fname = url.split("/")[-1].split("?")[0]
            local = FONT_DIR / fname
            if local.exists():
                return f"url('{local}')"
            return m.group(0)
        css_content = re.sub(r"url\(([^)]+)\)", relocalize_url, css_content)
        (FONT_DIR / "fonts.css").write_text(css_content, encoding="utf-8")
        print(f"✅ Downloaded {len(downloaded)} font files to {FONT_DIR}")
    else:
        # Fallback: write empty file
        (FONT_DIR / "fonts.css").write_text("", encoding="utf-8")
CACHE_DIR = BASE_DIR / "news_cache"
ASSET_DIR = BASE_DIR / "assets"
STOCK_DIR = ASSET_DIR / "stock"
MANUAL_FILE = BASE_DIR / "manual_articles.json"
ADS_FILE = BASE_DIR / "ads.json"
FOUNDER_PORTRAIT = ASSET_DIR / "founder_portrait.png"
TEMPLATE_DIR = BASE_DIR / "templates"

# ─── Newspaper identity ─────────────────────────────────────────────────────

NEWSPAPER_NAME = "दैनिक समाचार"
NEWSPAPER_TAG = "हिन्दी साप्ताहिक"
RNI_LINE = ""
CONTACT_PHONE = ""
CONTACT_LINE = "समाचार व विज्ञापन के लिए संपर्क करें"
EMAIL = ""
PRICE = "₹5.00"
EDITION = "नई दिल्ली"
EDITOR_NAME = ""
EDITOR_TITLE = "मुख्य संपादक"
YEAR_NUM = 14
ISSUE_NUM = 25

# ─── Globals ─────────────────────────────────────────────────────────────────

ALLOW_IMAGE_FETCH = True
MAX_IMAGE_QUERIES = 4
IMAGE_QUERY_CACHE: dict[str, tuple[str | None, str]] = {}
AD_IMAGE_CACHE: dict[str, str | None] = {}

SAFE_COMMONS_LICENSES = {
    "cc0", "public domain", "pd", "pd-old", "pd-user",
    "pd-self", "public-domain",
}

# ─── Hindi text helpers ──────────────────────────────────────────────────────

HINDI_REPLACEMENTS = {
    "सुवास्थ्य": "स्वास्थ्य",
    "आत्मनिरभर": "आत्मनिर्भर",
    "आत्मनिभर": "आत्मनिर्भर",
    "फार्मास्युटीकल": "फार्मास्यूटिकल",
    "फार्मासुटिकल": "फार्मास्यूटिकल",
    "वृद्घि": "वृद्धि",
    "ऊधर": "उधर",
    "यूएस-ईरान": "अमेरिका-ईरान",
    "तेलीग्राम": "टेलीग्राम",
    "असूथायी": "अस्थायी",
    "एग्जाम": "परीक्षा",
    "RE-NEET": "री-नीट",
    "LPG": "एलपीजी",
    " जरुरी ": " ज़रूरी ",
    "जरूरी": "ज़रूरी",
    "पहुंच": "पहुँच",
    "ढांचे": "ढाँचे",
    "आंखों": "आँखों",
    "संपादक": "सम्पादक",
    "नयी": "नई",
    "रोज़ाना": "रोजाना",
    "ई मेल": "ईमेल",
    "Email": "ईमेल",
}


# ─── Data classes ────────────────────────────────────────────────────────────

@dataclass
class Article:
    title: str
    body: str
    genre: str
    source: str = "समाचार डेस्क"
    image_path: str | None = None
    image_url: str | None = None
    image_query: str | None = None
    manual: bool = False
    credit: str = ""
    priority: int = 0  # higher = more important


# ─── Image search keywords ───────────────────────────────────────────────────

GENRE_IMAGE_QUERIES = {
    "राष्ट्रीय": ["New Delhi India", "Delhi street scene", "India government building"],
    "सरकार": ["Indian Parliament session", "Government of India", "India public meeting"],
    "तकनीक": ["technology India", "Digital India", "startup office India"],
    "खेल": ["cricket India", "Indian sports stadium", "athletics India"],
    "व्यापार": ["Bombay Stock Exchange", "Indian market", "Indian economy"],
    "विश्व": ["United Nations meeting", "world leaders summit", "international conference"],
}

TOPIC_IMAGE_QUERIES = [
    (("ट्रैफिक", "जाम", "यातायात", "सड़क"), ["Delhi traffic jam", "New Delhi traffic"]),
    (("एलपीजी", "पेट्रोल", "डीजल", "तेल", "गैस"), ["petrol pump India", "oil refinery India"]),
    (("नीट", "परीक्षा", "छात्र", "स्कूल", "कॉलेज"), ["students exam India", "Indian students"]),
    (("हमला", "सेना", "सैन्य", "मौत", "सुरक्षा"), ["Indian army", "military India"]),
    (("जलभराव", "बारिश", "बाढ़", "नाला"), ["Delhi waterlogging", "India monsoon"]),
    (("अवैध निर्माण", "निर्माण", "बुलडोजर"), ["Delhi construction", "building construction"]),
    (("संसद", "विधेयक", "सरकार", "मंत्रालय"), ["Parliament of India", "India government"]),
    (("स्वच्छ", "सफाई", "कचरा"), ["clean Delhi campaign", "sanitation India"]),
    (("एआई", "कृत्रिम बुद्धिमत्ता", "तकनीक", "डिजिटल"), ["artificial intelligence", "Digital India"]),
    (("शेयर", "बाजार", "अर्थव्यवस्था", "रुपया", "महंगाई"), ["Indian stock market", "BSE"]),
    (("क्रिकेट", "खेल", "मैच", "खिलाड़ी"), ["Indian cricket", "cricket India"]),
    (("ओलंपिक", "एथलेटिक्स"), ["athletics India", "Olympic sports"]),
    (("जलवायु", "मौसम", "पर्यावरण"), ["climate change", "environment India"]),
    (("संयुक्त राष्ट्र", "विश्व", "अंतरराष्ट्रीय"), ["United Nations", "world summit"]),
    (("पार्किंग", "अवैध"), ["Delhi parking", "parking India"]),
    (("अस्पताल", "स्वास्थ्य", "चिकित्सा"), ["hospital India", "healthcare India"]),
]


# ─── RSS feed sources ────────────────────────────────────────────────────────

HINDI_FEEDS = {
    "राष्ट्रीय": [
        "https://news.google.com/rss/search?q=%E0%A4%AD%E0%A4%BE%E0%A4%B0%E0%A4%A4&hl=hi&gl=IN&ceid=IN:hi",
    ],
    "सरकार": [
        "https://news.google.com/rss/search?q=%E0%A4%B8%E0%A4%B0%E0%A4%95%E0%A4%BE%E0%A4%B0&hl=hi&gl=IN&ceid=IN:hi",
    ],
    "तकनीक": [
        "https://news.google.com/rss/search?q=%E0%A4%AD%E0%A4%BE%E0%A4%B0%E0%A4%A4+%E0%A4%A4%E0%A4%95%E0%A4%A8%E0%A5%80%E0%A4%95+AI&hl=hi&gl=IN&ceid=IN:hi",
    ],
    "खेल": [
        "https://news.google.com/rss/search?q=%E0%A4%96%E0%A5%87%E0%A4%B2&hl=hi&gl=IN&ceid=IN:hi",
    ],
    "व्यापार": [
        "https://news.google.com/rss/search?q=%E0%A4%B5%E0%A5%8D%E0%A4%AF%E0%A4%BE%E0%A4%AA%E0%A4%BE%E0%A4%B0&hl=hi&gl=IN&ceid=IN:hi",
    ],
    "विश्व": [
        "https://news.google.com/rss/search?q=%E0%A4%B5%E0%A4%BF%E0%A4%B6%E0%A5%8D%E0%A4%B5&hl=hi&gl=IN&ceid=IN:hi",
    ],
}


# ─── Default ads ─────────────────────────────────────────────────────────────

DEFAULT_ADS = [
    {"name": "साइकिल स्टोर", "line": "ई-बाइक, गियर साइकिल, बच्चों की साइकिल", "phone": "98765 43210", "color": "#c62828", "query": "bicycle shop"},
    {"name": "सिटी हॉस्पिटल", "line": "24x7 इमरजेंसी, अनुभवी डॉक्टर, कैशलेस सुविधा", "phone": "011-5555 0101", "color": "#0d47a1", "query": "hospital building"},
    {"name": "टेलीकॉम हब", "line": "मोबाइल, रिचार्ज, DTH, सिम कार्ड", "phone": "98765 43211", "color": "#d50000", "query": "mobile phone store"},
    {"name": "शुभ प्रॉपर्टीज", "line": "खरीद, बिक्री और किराये की विश्वसनीय सेवा", "phone": "98765 43212", "color": "#2e7d32", "query": "real estate office"},
    {"name": "कोचिंग सेंटर", "line": "कक्षा 6 से 12 तक सभी विषय", "phone": "98765 43213", "color": "#ef6c00", "query": "classroom students India"},
    {"name": "मिठाई भंडार", "line": "शुद्ध मिठाई, नमकीन और पार्टी ऑर्डर", "phone": "98765 43214", "color": "#ad1457", "query": "Indian sweets"},
    {"name": "ऑप्टिकल स्टोर", "line": "चश्मे, लेंस और आँखों की जाँच", "phone": "98765 43215", "color": "#00695c", "query": "eyeglasses shop"},
    {"name": "साई मोटर्स", "line": "टू-व्हीलर सर्विस और इंश्योरेंस", "phone": "98765 43216", "color": "#37474f", "query": "motorcycle repair"},
]


# ═══════════════════════════════════════════════════════════════════════════════
#  UTILITY FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def ensure_dirs() -> None:
    FONT_DIR.mkdir(exist_ok=True)
    CACHE_DIR.mkdir(exist_ok=True)
    ASSET_DIR.mkdir(exist_ok=True)
    STOCK_DIR.mkdir(exist_ok=True)
    TEMPLATE_DIR.mkdir(exist_ok=True)


def clean_text(value: str) -> str:
    value = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    value = re.sub(r"\s+", " ", value).strip()
    return value


def polish_hindi_text(value: str) -> str:
    value = clean_text(value)
    value = re.sub(r"\s+([।,!?;:])", r"\1", value)
    value = re.sub(r"([।!?])(?=[^\s])", r"\1 ", value)
    for wrong, right in HINDI_REPLACEMENTS.items():
        value = value.replace(wrong, right)
    return clean_text(value)


def clean_rss_title(title: str, source: str = "") -> str:
    title = polish_hindi_text(title)
    if source:
        title = re.sub(rf"\s*[-–—]\s*{re.escape(source)}\s*$", "", title, flags=re.I)
    title = re.sub(
        r"\s*[-–—]\s*(Google News|News18 हिंदी|Aaj Tak|आज तक|NDTV India|"
        r"ABP न्यूज़|Hindustan|Jagran|Live Hindustan|Navbharat Times|"
        r"The Wire - Hindi|ndtv\.in|Zee News|ज़ी न्यूज़|BBC Hindi|"
        r"Dainik Jagran|दैनिक जागरण|अमर उजाला)\s*$",
        "", title, flags=re.I,
    )
    return polish_hindi_text(title)


def has_hindi_text(value: str) -> bool:
    return len(re.findall(r"[\u0900-\u097F]", value or "")) >= 6


def cached_url(url: str, suffix: str) -> Path:
    return CACHE_DIR / f"{hashlib.sha1(url.encode()).hexdigest()[:18]}{suffix}"


def urlopen_text(url: str, timeout: int = 8) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "HindiNewsBot/2.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


def download_binary(url: str, suffix: str = ".jpg", timeout: int = 10) -> str | None:
    path = cached_url(url, suffix)
    if path.exists() and path.stat().st_size > 2000:
        return str(path)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "HindiNewsBot/2.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        if len(data) < 2000:
            return None
        path.write_bytes(data)
        with PILImage.open(path) as img:
            w, h = img.size
            if w < 200 or h < 150:
                path.unlink(missing_ok=True)
                return None
            img.convert("RGB").save(path, "JPEG", quality=88)
        return str(path)
    except Exception:
        path.unlink(missing_ok=True)
        return None


# ═══════════════════════════════════════════════════════════════════════════════
#  IMAGE FETCHING — Multi-source
# ═══════════════════════════════════════════════════════════════════════════════

def extract_rss_image(entry) -> str | None:
    """Extract image URL from an RSS feed entry (media:content, enclosure, etc.)."""
    media = getattr(entry, "media_content", None)
    if media:
        for m in media:
            url = m.get("url", "")
            if url and re.search(r"\.(jpe?g|png|webp)", url, re.I):
                return url
    thumb = getattr(entry, "media_thumbnail", None)
    if thumb:
        for t in thumb:
            url = t.get("url", "")
            if url:
                return url
    enclosures = getattr(entry, "enclosures", [])
    for enc in enclosures:
        url = enc.get("href", enc.get("url", ""))
        etype = enc.get("type", "")
        if url and ("image" in etype or re.search(r"\.(jpe?g|png|webp)", url, re.I)):
            return url
    summary = entry.get("summary", "") or entry.get("description", "")
    match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', summary)
    if match:
        url = match.group(1)
        if url.startswith("http") and re.search(r"\.(jpe?g|png|webp)", url, re.I):
            return url
    return None


def commons_image(query: str, avoid: set[str] | None = None) -> tuple[str | None, str]:
    """Search Wikimedia Commons for a CC0/PD image."""
    if not query or not ALLOW_IMAGE_FETCH:
        return None, ""
    avoid = avoid or set()
    if query in IMAGE_QUERY_CACHE and IMAGE_QUERY_CACHE[query][0] not in avoid:
        return IMAGE_QUERY_CACHE[query]
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": "6",
        "gsrlimit": "15",
        "prop": "imageinfo",
        "iiprop": "url|extmetadata",
        "format": "json",
        "origin": "*",
    }
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)
    try:
        data = json.loads(urlopen_text(url))
        pages = list(data.get("query", {}).get("pages", {}).values())
        random.shuffle(pages)
        for page in pages:
            info = (page.get("imageinfo") or [{}])[0]
            image_url = info.get("url", "")
            if not re.search(r"\.(jpe?g|png)$", image_url, re.I):
                continue
            meta = info.get("extmetadata", {})
            lic = clean_text(meta.get("LicenseShortName", {}).get("value", ""))
            lic_key = lic.lower().replace("_", "-").strip()
            if not any(ok in lic_key for ok in SAFE_COMMONS_LICENSES):
                continue
            artist = clean_text(meta.get("Artist", {}).get("value", ""))
            credit = lic
            if artist:
                credit = f"{lic}, {artist[:45]}"
            local = download_binary(image_url, ".jpg")
            if local and local not in avoid:
                if not avoid:
                    IMAGE_QUERY_CACHE[query] = (local, credit)
                return local, credit
    except Exception:
        pass
    IMAGE_QUERY_CACHE[query] = (None, "")
    return None, ""



def topic_image_queries(text: str) -> list[str]:
    haystack = polish_hindi_text(text)
    queries: list[str] = []
    for keywords, mapped in TOPIC_IMAGE_QUERIES:
        if any(kw in haystack for kw in keywords):
            queries.extend(mapped)
    return queries


def article_image_queries(article: Article) -> list[str]:
    queries = []
    queries.extend(topic_image_queries(f"{article.title} {article.body}"))
    if article.image_query:
        queries.append(article.image_query)
    queries.extend(GENRE_IMAGE_QUERIES.get(article.genre, GENRE_IMAGE_QUERIES["राष्ट्रीय"]))
    return list(dict.fromkeys(q for q in queries if q))


# ═══════════════════════════════════════════════════════════════════════════════
#  ARTICLE BODY GENERATION
# ═══════════════════════════════════════════════════════════════════════════════

def clean_html(raw_html: str) -> str:
    """Basic HTML tag cleaner."""
    import re
    cleanr = re.compile('<.*?>')
    return re.sub(cleanr, '', raw_html)

def hindi_summary(title: str, description: str, genre: str) -> str:
    """Clean the RSS description to use as body text without artificial repeating."""
    desc = polish_hindi_text(clean_html(description))
    if not desc or len(desc) < 10:
        desc = polish_hindi_text(title)
    return desc


def truncate_body(text: str, max_words: int = 120) -> str:
    """Truncate article body to max_words at sentence boundary.
    
    This prevents articles from overflowing their page allocation.
    Cuts at the last complete sentence within the word limit.
    """
    words = text.split()
    if len(words) <= max_words:
        return text
    # Take max_words, then find last sentence-ending punctuation
    truncated = " ".join(words[:max_words])
    # Try to cut at last sentence boundary (। or | or . or ! or ?)
    for sep in ['।', '|', '.', '!', '?']:
        last_idx = truncated.rfind(sep)
        if last_idx > len(truncated) * 0.4:  # Don't cut too short
            return truncated[:last_idx + 1].strip()
    return truncated.strip() + '...'


# ═══════════════════════════════════════════════════════════════════════════════
#  NEWS FETCHING
# ═══════════════════════════════════════════════════════════════════════════════

def is_duplicate_article(title: str, seen_titles: set[str]) -> bool:
    """Check if article title is a duplicate or near-duplicate."""
    if title in seen_titles:
        return True
    # Check for substring matches (50%+ overlap)
    title_words = set(title.split())
    for seen in seen_titles:
        seen_words = set(seen.split())
        if len(title_words) > 3 and len(seen_words) > 3:
            overlap = len(title_words & seen_words)
            if overlap >= min(len(title_words), len(seen_words)) * 0.5:
                return True
    return False


def fetch_rss_articles(max_per_genre: int = 12) -> list[Article]:
    """Fetch articles from Hindi RSS feeds with image extraction."""
    if feedparser is None:
        print("⚠ feedparser not installed, skipping RSS.")
        return []
    articles: list[Article] = []
    seen: set[str] = set()
    for genre, feeds in HINDI_FEEDS.items():
        genre_count = 0
        for feed_url in feeds:
            if genre_count >= max_per_genre:
                break
            try:
                parsed = feedparser.parse(feed_url)
            except Exception:
                continue
            for entry in parsed.entries[:10]:
                if genre_count >= max_per_genre:
                    break
                source = clean_text(getattr(entry, "source", {}).get("title", "")) or "समाचार स्रोत"
                title = clean_rss_title(entry.get("title", ""), source)
                if not title or not has_hindi_text(title):
                    continue
                if is_duplicate_article(title, seen):
                    continue
                seen.add(title)
                image_url = extract_rss_image(entry)
                desc = entry.get("summary", entry.get("description", ""))
                body = hindi_summary(title, desc, genre)
                # Truncate body to prevent page overflow
                body = truncate_body(body, max_words=180)
                article = Article(
                    title=title,
                    body=body,
                    genre=genre,
                    source=source,
                    image_url=image_url,
                )
                articles.append(article)
                genre_count += 1
    return articles


def load_manual_articles() -> list[Article]:
    if not MANUAL_FILE.exists():
        return []
    try:
        raw = json.loads(MANUAL_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    articles = []
    for item in raw:
        img = item.get("image_path")
        img_path = str(Path(img).expanduser()) if img else ""
        articles.append(
            Article(
                title=polish_hindi_text(item.get("title", "").strip()),
                body=polish_hindi_text(item.get("body", "").strip()),
                genre=item.get("genre", "राष्ट्रीय").strip() or "राष्ट्रीय",
                source=item.get("source", "विशेष संवाददाता").strip() or "विशेष संवाददाता",
                image_path=img_path if img_path and Path(img_path).exists() else None,
                manual=True,
                priority=10,
            )
        )
    return [a for a in articles if a.title and a.body]


def add_manual_article() -> bool:
    """Interactive CLI to add a manual article."""
    print("\n📰 नई व्यक्तिगत खबर जोड़ें। खाली शीर्षक देने पर प्रक्रिया बंद होगी।")
    title = input("शीर्षक: ").strip()
    if not title:
        print("कोई लेख नहीं जोड़ा गया।")
        return False
    genre = input("श्रेणी (राष्ट्रीय/सरकार/तकनीक/खेल/व्यापार/विश्व): ").strip() or "राष्ट्रीय"
    source = input("बाइलाइन/स्रोत: ").strip() or "विशेष संवाददाता"
    image_path = input("लेख की image path (optional): ").strip()
    if image_path and not Path(image_path).expanduser().exists():
        print("⚠ Image path नहीं मिला, लेख बिना manual image के सेव होगा।")
        image_path = ""
    print("लेख का मुख्य पाठ paste करें। खत्म करने के लिए अकेली line END लिखें:")
    lines = []
    while True:
        line = input()
        if line.strip().upper() == "END":
            break
        lines.append(line)
    body = "\n".join(lines).strip()
    if not body:
        print("Body खाली है, लेख नहीं जोड़ा गया।")
        return False
    existing = []
    if MANUAL_FILE.exists():
        try:
            existing = json.loads(MANUAL_FILE.read_text(encoding="utf-8"))
        except Exception:
            existing = []
    existing.append({
        "title": polish_hindi_text(title),
        "genre": genre,
        "source": source,
        "image_path": str(Path(image_path).expanduser()) if image_path else "",
        "body": polish_hindi_text(body),
    })
    MANUAL_FILE.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✅ लेख सेव हो गया: {MANUAL_FILE}")
    return True


def prompt_for_manual_article() -> None:
    answer = input("\nक्या आप इस संस्करण में अपना article add करना चाहते हैं? [y/N]: ").strip().lower()
    if answer not in {"y", "yes", "haan", "ha", "हाँ"}:
        return
    while True:
        add_manual_article()
        again = input("एक और article add करना है? [y/N]: ").strip().lower()
        if again not in {"y", "yes", "haan", "ha", "हाँ"}:
            break


def load_ads() -> list[dict]:
    if ADS_FILE.exists():
        try:
            ads = json.loads(ADS_FILE.read_text(encoding="utf-8"))
            if isinstance(ads, list) and ads:
                return ads
        except Exception:
            pass
    ADS_FILE.write_text(json.dumps(DEFAULT_ADS, ensure_ascii=False, indent=2), encoding="utf-8")
    return DEFAULT_ADS


def prepare_ads(offline: bool = False) -> list[dict]:
    ads = load_ads()
    if offline:
        return ads
    used: set[str] = set()
    for ad in ads:
        ip = ad.get("image_path")
        if ip and Path(str(ip)).exists():
            used.add(str(ip))
            continue
        queries = [str(ad.get("query") or ""), str(ad.get("name") or ""), "Indian shop"]
        for q in [x for x in queries if x]:
            img, _ = commons_image(q, used)
            if img and img not in used:
                ad["image_path"] = img
                used.add(img)
                break
    return ads


def prepare_articles(offline: bool = False) -> list[Article]:
    """Collect all articles: manual (priority) + RSS live + fallback."""
    articles = load_manual_articles()
    if not offline:
        print("📡 Latest Hindi news RSS feeds से खबरें लाई जा रही हैं...")
        live = fetch_rss_articles()
        print(f"   {len(live)} live RSS items मिले।")
        articles.extend(live)

    # Sort by priority (manual articles first)
    articles.sort(key=lambda a: -a.priority)
    
    # Truncate ALL article bodies to prevent page overflow
    for article in articles:
        article.body = truncate_body(article.body, max_words=180)
    
    if offline:
        return articles
    
    # Fetch images — ONLY for lead articles (first 2) and sport articles
    # Inner page articles look better text-only (like the reference PDF)
    image_count = 0
    used_images: set[str] = set()
    max_images = 6  # Limit total images to avoid clutter
    for i, article in enumerate(articles):
        if image_count >= max_images:
            break
        if article.image_path:
            used_images.add(article.image_path)
            continue
        # Only fetch images for first few articles + sports
        if i > 3 and article.genre != "खेल":
            continue
        # Try RSS image URL first
        if article.image_url:
            local = download_binary(article.image_url, ".jpg")
            if local:
                article.image_path = local
                article.credit = "News Source"
                used_images.add(local)
                image_count += 1
                continue
        # Try Wikimedia Commons for lead/sport articles only
        if i < 2 or article.genre == "खेल":
            for q in article_image_queries(article)[:2]:
                img, credit = commons_image(q, used_images)
                if img:
                    article.image_path = img
                    article.credit = credit
                    used_images.add(img)
                    image_count += 1
                    break

    print(f"   {image_count} images fetched/linked.")
    return articles


# ═══════════════════════════════════════════════════════════════════════════════
#  HTML/CSS RENDERING (NEW IN v4)
# ═══════════════════════════════════════════════════════════════════════════════

def assign_articles_to_pages(articles: list[Article]) -> dict[int, list[Article]]:
    """Distribute articles across pages 1-8 based on genre.
    
    Uses WORD BUDGET per page to prevent overflow.
    Page 1: ~500 words (has masthead + images taking space)
    Pages 2,3: ~700 words (4-column layout, dense text)
    Pages 4,5: ADS ONLY (no articles)
    Pages 6,7: ~700 words
    Page 8: ~500 words (has sport centerpiece taking space)
    """
    pages: dict[int, list[Article]] = {i: [] for i in range(1, 9)}
    page_words: dict[int, int] = {i: 0 for i in range(1, 9)}

    # Genre to page mapping
    genre_page = {
        "राष्ट्रीय": [1, 2],
        "सरकार": [2, 3],
        "तकनीक": [6, 7],
        "व्यापार": [6, 7],
        "विश्व": [7, 3],
        "खेल": [8, 7],
    }

    # Word budgets per page (total body text words)
    # Generous budgets — overflow:hidden in CSS will clip excess
    word_budgets = {1: 900, 2: 1200, 3: 1200, 6: 1200, 7: 1200, 8: 800}
    # Max articles per page
    max_articles = {1: 5, 2: 7, 3: 7, 6: 7, 7: 7, 8: 5}

    for article in articles:
        art_words = len(article.body.split())
        target_pages = genre_page.get(article.genre, [2, 3])
        placed = False
        for pg in target_pages:
            budget = word_budgets.get(pg, 700)
            max_art = max_articles.get(pg, 5)
            if len(pages[pg]) < max_art and page_words[pg] + art_words <= budget:
                pages[pg].append(article)
                page_words[pg] += art_words
                placed = True
                break
        if not placed:
            # Overflow: find any page with room
            for pg in [3, 2, 7, 6, 1, 8]:
                budget = word_budgets.get(pg, 700)
                max_art = max_articles.get(pg, 5)
                if len(pages[pg]) < max_art and page_words[pg] + art_words <= budget:
                    pages[pg].append(article)
                    page_words[pg] += art_words
                    break

    # Second pass: fill sparse pages with unplaced articles
    placed_titles = set()
    for pg in pages:
        for art in pages[pg]:
            placed_titles.add(art.title)
    
    unplaced = [a for a in articles if a.title not in placed_titles]
    
    # Fill pages that have less than 400 words — ignore normal article limits
    for pg in [6, 8, 3, 7, 2, 1]:
        if page_words[pg] < 400:
            for article in unplaced[:]:
                art_words = len(article.body.split())
                budget = word_budgets.get(pg, 1200)
                # Allow up to 15 articles on sparse pages
                if len(pages[pg]) < 15 and page_words[pg] + art_words <= budget:
                    pages[pg].append(article)
                    page_words[pg] += art_words
                    unplaced.remove(article)

    # Log distribution
    for pg in [1, 2, 3, 6, 7, 8]:
        print(f"   Page {pg}: {len(pages[pg])} articles, ~{page_words[pg]} words")

    return pages


def get_hindi_date_parts() -> dict:
    """Generate Hindi date strings for today."""
    now = dt.datetime.now()
    hindi_months = {
        1: "जनवरी", 2: "फरवरी", 3: "मार्च", 4: "अप्रैल",
        5: "मई", 6: "जून", 7: "जुलाई", 8: "अगस्त",
        9: "सितंबर", 10: "अक्टूबर", 11: "नवंबर", 12: "दिसंबर",
    }
    hindi_days = {
        0: "सोमवार", 1: "मंगलवार", 2: "बुधवार",
        3: "गुरुवार", 4: "शुक्रवार", 5: "शनिवार", 6: "रविवार",
    }
    day_name = hindi_days[now.weekday()]
    month_name = hindi_months[now.month]
    return {
        "date_hindi": f"{day_name}, {now.day} {month_name} {now.year}",
        "date_header": f"{day_name}, {now.day} {month_name}, {now.year}",
        "date_info_line": f"वर्ष : {YEAR_NUM}, अंक : {ISSUE_NUM}, {day_name}, {now.day} {month_name} से {now.day + 6} {month_name}, {now.year}",
    }


def tailwind_css_for_classes(class_names: set[str]) -> str:
    """Generate CSS rules for Tailwind utility classes found in the HTML.
    This replaces the Tailwind CDN script that WeasyPrint can't execute."""
    rules: list[str] = []

    # Layout
    rules.append(".flex { display: flex; min-height: 0; }")
    rules.append(".flex-col { flex-direction: column; }")
    rules.append(".flex-wrap { flex-wrap: wrap; }")
    rules.append(".items-center { align-items: center; }")
    rules.append(".items-end { align-items: flex-end; }")
    rules.append(".items-start { align-items: flex-start; }")
    rules.append(".items-stretch { align-items: stretch; }")
    rules.append(".justify-between { justify-content: space-between; }")
    rules.append(".justify-center { justify-content: center; }")
    rules.append(".justify-end { justify-content: flex-end; }")
    rules.append(".justify-items-start { justify-items: start; }")
    rules.append(".inline { display: inline; }")
    rules.append(".inline-block { display: inline-block; }")
    rules.append(".inline-flex { display: inline-flex; }")
    rules.append(".block { display: block; }")
    rules.append(".hidden { display: none; }")
    rules.append(".overflow-hidden { overflow: hidden; }")
    rules.append(".overflow-x-hidden { overflow-x: hidden; }")
    rules.append(".relative { position: relative; }")
    rules.append(".absolute { position: absolute; }")
    rules.append(".fixed { position: fixed; }")
    rules.append(".inset-0 { top: 0; right: 0; bottom: 0; left: 0; }")
    rules.append(".z-0 { z-index: 0; }")
    rules.append(".z-10 { z-index: 10; }")
    rules.append(".mx-auto { margin-left: auto; margin-right: auto; }")
    rules.append(".border-collapse { border-collapse: collapse; }")
    rules.append(".object-cover { object-fit: cover; }")
    rules.append(".list-none { list-style: none; }")
    rules.append(".list-disc { list-style-type: disc; padding-left: 1.25rem; }")
    rules.append(".whitespace-nowrap { white-space: nowrap; }")
    rules.append(".float-left { float: left; }")
    rules.append(".float-right { float: right; }")

    # Grid
    rules.append(".grid { display: grid; }")
    for i in [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]:
        rules.append(f".grid-cols-{i} {{ grid-template-columns: repeat({i}, minmax(0, 1fr)); }}")
        rules.append(f".grid-rows-{i} {{ grid-template-rows: repeat({i}, minmax(0, 1fr)); }}")
        rules.append(f".col-span-{i} {{ grid-column: span {i} / span {i}; }}")
        rules.append(f".row-span-{i} {{ grid-row: span {i} / span {i}; }}")
    for i in range(1, 13):
        rules.append(f".gap-{i} {{ gap: {i * 0.25}rem; }}")

    # Flex
    rules.append(".flex-grow { flex-grow: 1; }")
    rules.append(".flex-shrink { flex-shrink: 1; }")
    rules.append(".flex-1 { flex: 1 1 0%; }")

    # Width / Height
    rules.append(".w-full { width: 100%; }")
    rules.append(".w-screen { width: 100vw; }")
    rules.append(".h-full { height: 100%; }")
    rules.append(".h-auto { height: auto; }")
    rules.append(".h-24 { height: 6rem; }")
    rules.append(".h-28 { height: 7rem; }")
    rules.append(".h-40 { height: 10rem; }")
    rules.append(".h-48 { height: 12rem; }")
    for frac, pct in [("1/2", "50%"), ("1/3", "33.333%"), ("2/3", "66.666%"),
                       ("1/4", "25%"), ("3/4", "75%"),
                       ("1/5", "20%"), ("2/5", "40%"), ("3/5", "60%"), ("4/5", "80%")]:
        rules.append(f".w-{frac.replace('/', '-')} {{ width: {pct}; }}")
    # Arbitrary width/height like w-[120px], h-[200px]
    rules.extend([
        ".w-\\[1200px\\] { width: 1200px; }",
        ".max-w-\\[1200px\\] { max-width: 1200px; }",
        ".max-w-\\[837px\\] { max-width: 837px; }",
        ".max-w-\\[833px\\] { max-width: 833px; }",
        ".max-w-\\[1000px\\] { max-width: 1000px; }",
        ".max-w-\\[280px\\] { max-width: 280px; }",
        ".max-w-\\[340px\\] { max-width: 340px; }",
        ".min-h-screen { min-height: 100vh; }",
    ])

    # Text alignment
    for align in ["center", "left", "right", "justify"]:
        rules.append(f".text-{align} {{ text-align: {align}; }}")

    # Font weight
    fw = {"thin": 100, "extralight": 200, "light": 300, "normal": 400,
          "medium": 500, "semibold": 600, "bold": 700, "extrabold": 800, "black": 900}
    for name, val in fw.items():
        rules.append(f".font-{name} {{ font-weight: {val}; }}")

    # Font size
    fs = {"xs": "0.75rem", "sm": "0.875rem", "base": "1rem", "lg": "1.125rem",
          "xl": "1.25rem", "2xl": "1.5rem", "3xl": "1.875rem", "4xl": "2.25rem",
          "5xl": "3rem", "6xl": "3.75rem", "7xl": "4.5rem", "8xl": "6rem", "9xl": "8rem"}
    for name, val in fs.items():
        rules.append(f".text-{name} {{ font-size: {val}; }}")

    # Line height
    lh = {"none": "1", "tight": "1.25", "snug": "1.375", "normal": "1.5",
          "relaxed": "1.625", "loose": "2"}
    for name, val in lh.items():
        rules.append(f".leading-{name} {{ line-height: {val}; }}")

    # Letter spacing
    ls = {"tighter": "-0.05em", "tight": "-0.025em", "normal": "0",
          "wide": "0.025em", "wider": "0.05em", "widest": "0.1em"}
    for name, val in ls.items():
        rules.append(f".tracking-{name} {{ letter-spacing: {val}; }}")

    # Padding
    # Include fractional sizes
    for frac_size, frac_val in [(0.5, 0.125)]:
        for side, side_class in [("", ""), ("x", "left"), ("y", "top"), ("t", "top"), ("b", "bottom"), ("l", "left"), ("r", "right")]:
            size = str(frac_size).replace(".", "_")
            val = frac_val
            if side == "":
                rules.append(f".p-{size} {{ padding: {val}rem; }}")
            elif side == "x":
                rules.append(f".px-{size} {{ padding-left: {val}rem; padding-right: {val}rem; }}")
            elif side == "y":
                rules.append(f".py-{size} {{ padding-top: {val}rem; padding-bottom: {val}rem; }}")
            elif side in ("t", "b", "l", "r"):
                prop = {"t": "top", "b": "bottom", "l": "left", "r": "right"}[side]
                rules.append(f".p{side}-{size} {{ padding-{prop}: {val}rem; }}")
    for side, side_class in [("", ""), ("x", "left"), ("y", "top"), ("t", "top"), ("b", "bottom"), ("l", "left"), ("r", "right")]:
        for size in range(0, 18):
            val = size * 0.25
            if side == "":
                rules.append(f".p-{size} {{ padding: {val}rem; }}")
            elif side == "x":
                rules.append(f".px-{size} {{ padding-left: {val}rem; padding-right: {val}rem; }}")
            elif side == "y":
                rules.append(f".py-{size} {{ padding-top: {val}rem; padding-bottom: {val}rem; }}")
            elif side in ("t", "b", "l", "r"):
                prop = {"t": "top", "b": "bottom", "l": "left", "r": "right"}[side]
                rules.append(f".p{side}-{size} {{ padding-{prop}: {val}rem; }}")

    # Margin (similar)
    for side, side_class in [("", ""), ("x", "left"), ("y", "top"), ("t", "top"), ("b", "bottom"), ("l", "left"), ("r", "right")]:
        for size in range(0, 18):
            val = size * 0.25
            if side == "":
                rules.append(f".m-{size} {{ margin: {val}rem; }}")
            elif side == "x":
                rules.append(f".mx-{size} {{ margin-left: {val}rem; margin-right: {val}rem; }}")
            elif side == "y":
                rules.append(f".my-{size} {{ margin-top: {val}rem; margin-bottom: {val}rem; }}")
            elif side in ("t", "b", "l", "r"):
                prop = {"t": "top", "b": "bottom", "l": "left", "r": "right"}[side]
                rules.append(f".m{side}-{size} {{ margin-{prop}: {val}rem; }}")

    # Border
    bc = {"black": "#000", "white": "#fff", "gray-100": "#f3f4f6", "gray-200": "#e5e7eb",
          "gray-300": "#d1d5db", "gray-400": "#9ca3af", "red-700": "#b91c1c", "red-800": "#991b1b",
          "orange-400": "#fb923c", "orange-500": "#f97316",
          "gray-600": "#4b5563"}
    for name, val in bc.items():
        rules.append(f".border-{name} {{ border-color: {val}; }}")
    rules.append(".border { border-style: solid; border-width: 1px; }")
    rules.append(".border-0 { border-width: 0; }")
    rules.append(".border-2 { border-width: 2px; }")
    rules.append(".border-4 { border-width: 4px; }")
    rules.append(".border-\\[6px\\] { border-width: 6px; }")
    for i in [0, 2, 4, 8]:
        rules.append(f".border-b-{i} {{ border-bottom-width: {i}px; }}")
        rules.append(f".border-t-{i} {{ border-top-width: {i}px; }}")
        if i > 0:
            rules.append(f".border-l-{i} {{ border-left-width: {i}px; }}")
            rules.append(f".border-r-{i} {{ border-right-width: {i}px; }}")

    # Background colors
    bgc = {"white": "#fff", "black": "#000", "transparent": "transparent",
           "gray-100": "#f3f4f6", "gray-200": "#e5e7eb", "gray-50": "#f9fafb",
           "red-50": "#fef2f2", "red-700": "#b91c1c", "red-800": "#991b1b",
           "orange-50": "#fff7ed", "orange-200": "#fed7aa",
           "yellow-200": "#fef08a", "yellow-300": "#fde047",
           "green-600": "#16a34a", "green-500": "#22c55e",
           "blue-800": "#1e40af", "blue-900": "#1e3a8a",
           "pink-50": "#fdf2f8",
           "white/80": "rgba(255,255,255,0.8)", "white/90": "rgba(255,255,255,0.9)",
           "\\[#0081c8\\]": "#0081c8", "\\[#009b77\\]": "#009b77",
           "\\[#a01f35\\]": "#a01f35", "\\[#ba1826\\]": "#ba1826",
           "\\[#c8232a\\]": "#c8232a", "\\[#cc0000\\]": "#cc0000",
           "\\[#c42026\\]": "#c42026", "\\[#e91e63\\]": "#e91e63",
           "\\[#e6007e\\]": "#e6007e", "\\[#d21469\\]": "#d21469",
           "\\[#c2185b\\]": "#c2185b", "\\[#d32f2f\\]": "#d32f2f",
           "\\[#d2eaf8\\]": "#d2eaf8", "\\[#eef3a3\\]": "#eef3a3",
           "\\[#ffff00\\]": "#ffff00", "\\[#ffff99\\]": "#ffff99",
           "\\[#f9e6f0\\]": "#f9e6f0", "\\[#CC1E24\\]": "#CC1E24",
           "\\[#a01f35\\]": "#a01f35",
           "brand-blue": "#0000FF", "brand-yellow": "#FFFF00",
           "brand-red": "#FF0000", "brand-burgundy": "#8B0000",
           "brand-pink": "#FF1493"}
    for name, val in bgc.items():
        rules.append(f".bg-{name} {{ background-color: {val}; }}")

    # Text colors
    tc = {"white": "#fff", "black": "#000", "red-600": "#dc2626", "red-700": "#b91c1c",
          "blue-800": "#1e40af", "green-500": "#22c55e", "green-600": "#16a34a",
          "orange-500": "#f97316", "gray-600": "#4b5563", "gray-700": "#374151",
          "gray-800": "#1f2937", "gray-900": "#111827", "gray-500": "#6b7280",
          "\\[#333\\]": "#333", "\\[#e51d20\\]": "#e51d20",
          "\\[#c42026\\]": "#c42026", "\\[#4b1d52\\]": "#4b1d52",
          "\\[#2e1d3d\\]": "#2e1d3d", "\\[#231F20\\]": "#231F20",
          "\\[#0081c8\\]": "#0081c8", "\\[#009b77\\]": "#009b77",
          "\\[#e6007e\\]": "#e6007e", "\\[#d21469\\]": "#d21469"}
    for name, val in tc.items():
        rules.append(f".text-{name} {{ color: {val}; }}")

    # Shadow
    rules.append(".shadow-md { box-shadow: 0 4px 6px -1px rgba(0,0,0,0.1), 0 2px 4px -2px rgba(0,0,0,0.1); }")
    rules.append(".shadow-sm { box-shadow: 0 1px 2px 0 rgba(0,0,0,0.05); }")
    rules.append(".shadow { box-shadow: 0 1px 3px 0 rgba(0,0,0,0.1), 0 1px 2px -1px rgba(0,0,0,0.1); }")

    # Border radius
    br = {"rounded": "0.25rem", "rounded-sm": "0.125rem", "rounded-md": "0.375rem",
          "rounded-lg": "0.5rem", "rounded-xl": "0.75rem", "rounded-2xl": "1rem",
          "rounded-full": "9999px", "rounded-t-lg": "0.5rem 0.5rem 0 0",
          "rounded-b": "0 0 0.25rem 0.25rem"}
    for name, val in br.items():
        rules.append(f".{name} {{ border-radius: {val}; }}")
    rules.append(".rounded-t-none { border-top-left-radius: 0; border-top-right-radius: 0; }")

    # Aspect ratio placeholders
    for ar in ["\\[4\\/3\\]"]:
        rules.append(f".aspect-{ar} {{ aspect-ratio: 4/3; }}")
    for ar in ["\\[3\\/4\\]"]:
        rules.append(f".aspect-{ar} {{ aspect-ratio: 3/4; }}")

    # Space utilities
    rules.append(".space-y-1 > * + * { margin-top: 0.25rem; }")
    rules.append(".space-y-2 > * + * { margin-top: 0.5rem; }")
    rules.append(".space-y-3 > * + * { margin-top: 0.75rem; }")
    rules.append(".space-x-1 > * + * { margin-left: 0.25rem; }")
    rules.append(".space-x-2 > * + * { margin-left: 0.5rem; }")
    rules.append(".space-x-4 > * + * { margin-left: 1rem; }")

    # Gap
    for i in range(0, 9):
        rules.append(f".gap-{i} {{ gap: {i * 0.25}rem; }}")

    # Add missing or special classes found in the pages
    rules.append(".pl-2 { padding-left: 0.5rem; }")
    rules.append(".pl-4 { padding-left: 1rem; }")
    rules.append(".pb-1 { padding-bottom: 0.25rem; }")
    rules.append(".pb-2 { padding-bottom: 0.5rem; }")
    rules.append(".pb-4 { padding-bottom: 1rem; }")
    rules.append(".pt-2 { padding-top: 0.5rem; }")
    rules.append(".pt-3 { padding-top: 0.75rem; }")
    rules.append(".pt-4 { padding-top: 1rem; }")
    rules.append(".pr-2 { padding-right: 0.5rem; }")
    rules.append(".pr-3 { padding-right: 0.75rem; }")
    rules.append(".pr-4 { padding-right: 1rem; }")

    # Special responsive md: prefixes (basic support)
    rules.append("@media (min-width: 768px) {")
    rules.append("  .md\\:flex-row { flex-direction: row; }")
    rules.append("  .md\\:w-1\\/2 { width: 50%; }")
    rules.append("  .md\\:w-1\\/3 { width: 33.333%; }")
    rules.append("  .md\\:w-1\\/4 { width: 25%; }")
    rules.append("  .md\\:w-2\\/3 { width: 66.666%; }")
    rules.append("  .md\\:w-3\\/4 { width: 75%; }")
    rules.append("  .md\\:w-2\\/4 { width: 50%; }")
    rules.append("  .md\\:w-1\\/5 { width: 20%; }")
    rules.append("  .md\\:col-span-1 { grid-column: span 1; }")
    rules.append("  .md\\:col-span-2 { grid-column: span 2; }")
    rules.append("  .md\\:col-span-4 { grid-column: span 4; }")
    rules.append("  .md\\:col-span-5 { grid-column: span 5; }")
    rules.append("  .md\\:col-span-8 { grid-column: span 8; }")
    rules.append("  .md\\:col-span-12 { grid-column: span 12; }")
    rules.append("  .md\\:grid-cols-2 { grid-template-columns: repeat(2, 1fr); }")
    rules.append("  .md\\:grid-cols-3 { grid-template-columns: repeat(3, 1fr); }")
    rules.append("  .md\\:grid-cols-4 { grid-template-columns: repeat(4, 1fr); }")
    rules.append("  .md\\:grid-cols-12 { grid-template-columns: repeat(12, 1fr); }")
    rules.append("  .md\\:grid-cols-6 { grid-template-columns: repeat(6, 1fr); }")
    rules.append("  .md\\:flex-row { flex-direction: row; }")
    rules.append("  .md\\:flex-col { flex-direction: column; }")
    rules.append("  .md\\:hidden { display: none; }")
    rules.append("  .md\\:block { display: block; }")
    rules.append("  .md\\:text-5xl { font-size: 3rem; }")
    rules.append("  .md\\:text-3xl { font-size: 1.875rem; }")
    rules.append("  .md\\:text-9xl { font-size: 8rem; }")
    rules.append("  .md\\:text-sm { font-size: .875rem; }")
    rules.append("  .md\\:text-\\[2\\.75rem\\] { font-size: 2.75rem; }")
    rules.append("  .md\\:text-\\[3\\.5rem\\] { font-size: 3.5rem; }")
    rules.append("  .md\\:p-4 { padding: 1rem; }")
    rules.append("}")

    return "\n".join(rules)


def render_newspaper_html(articles: list[Article], ads: list[dict]) -> list[str]:
    """Render full 8-page newspaper HTML using Jinja2 template + base.css.
    Returns a single-element list containing the complete multi-page document."""

    news_pages = assign_articles_to_pages(articles)

    all_ads = list(ads)
    while len(all_ads) < 12:
        all_ads.extend(ads)
    all_ads = all_ads[:12]

    dates = get_hindi_date_parts()

    sport_theme = "none"
    combined_text = " ".join([a.title + " " + a.body for a in news_pages.get(8, [])]).lower()
    if any(w in combined_text for w in ["football", "fifa", "फ़ुटबॉल", "फुटबॉल", "मेसी", "रोनाल्डो", "मैन सिटी", "आर्सेनल", "लिवरपूल", "बार्सिलोना"]):
        sport_theme = "football"
    elif any(w in combined_text for w in ["cricket", "क्रिकेट", "विराट", "धोनी", "रोहित", "आईपीएल", "टेस्ट", "मुंबई इंडियंस", "चेन्नई", "बल्लेबाज"]):
        sport_theme = "cricket"
    elif any(w in combined_text for w in ["tennis", "टेनिस", "विंबलडन", "सेरेना", "फ़ेडरर", "जोकोविक", "नडाल"]):
        sport_theme = "tennis"
    elif any(w in combined_text for w in ["javelin", "नीरज", "भाला", "जेवलिन", "एथलेटिक्स", "चोपड़ा"]):
        sport_theme = "javelin"

    if sport_theme == "none" and news_pages.get(8, []):
        sport_theme = "cricket"

    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=False,
    )
    template = env.get_template("newspaper.html")

    full_html = template.render(
        newspaper_name=NEWSPAPER_NAME,
        tag_line=NEWSPAPER_TAG,
        rni_line=RNI_LINE,
        editor_title=EDITOR_TITLE,
        editor_name=EDITOR_NAME,
        founder_portrait=str(FOUNDER_PORTRAIT) if FOUNDER_PORTRAIT.exists() else "",
        date_hindi=dates["date_hindi"],
        date_header=dates["date_header"],
        date_info_line=dates["date_info_line"],
        email=EMAIL,
        edition=EDITION,
        price=PRICE,
        contact_line=CONTACT_LINE,
        contact_phone=CONTACT_PHONE,
        css_path=str(TEMPLATE_DIR / "base.css"),
        p1_articles=news_pages.get(1, []),
        news_pages=news_pages,
        ads=all_ads[:4],
        all_ads=all_ads,
        sport_theme=sport_theme,
        sport_trivia=[
            "भारत ने 2024 पेरिस ओलंपिक में 6 पदक जीते — सबसे ज्यादा एथलेटिक्स में।",
            "नीरज चोपड़ा ने जैवलिन थ्रो में 89.45 मीटर के साथ स्वर्ण पदक जीता।",
        ],
        match_title="आईपीएल 2026: मुंबई इंडियंस बनाम चेन्नई सुपर किंग्स",
        match_score="MI: 186/4 (20 ओवर)",
        match_detail="CSK को जीत के लिए 45 गेंदों में 87 रन चाहिए",
        sport_quote_text="खेल हमें सिखाता है कि हार और जीत दोनों में संयम रखना चाहिए।",
        sport_quote_person="सचिन तेंडुलकर",
    )

    return [full_html]


def generate_pdf(page_htmls: list[str], output_path: str) -> None:
    """Render each page HTML separately as one PDF page, then merge with pdfunite."""
    from tempfile import NamedTemporaryFile, mkdtemp
    import subprocess

    tmpdir = Path(mkdtemp(prefix="news_pages_"))
    page_files: list[Path] = []

    print(f"🖨️  Rendering {len(page_htmls)} pages → {output_path}")

    for i, html_content in enumerate(page_htmls):
        page_path = tmpdir / f"page_{i+1:02d}.pdf"
        try:
            doc = weasyprint.HTML(string=html_content)
            doc.write_pdf(str(page_path))
            page_files.append(page_path)
            kb = page_path.stat().st_size / 1024
            print(f"  Page {i+1}: {kb:.0f} KB")
        except Exception as e:
            print(f"  ⚠ Page {i+1} failed: {e}")

    if not page_files:
        print("❌ No pages rendered!")
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
        return

    # Merge all page PDFs
    if len(page_files) == 1:
        import shutil
        shutil.move(str(page_files[0]), output_path)
    else:
        result = subprocess.run(
            ["pdfunite", *[str(p) for p in page_files], output_path],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            print(f"⚠ pdfunite failed: {result.stderr}")
            # Fallback: just use first page
            page_files[0].rename(output_path)

    size_mb = Path(output_path).stat().st_size / (1024 * 1024)
    print(f"✅ PDF generated: {output_path} ({size_mb:.1f} MB)")

    import shutil
    shutil.rmtree(tmpdir, ignore_errors=True)


# ═══════════════════════════════════════════════════════════════════════════════
#  CLI
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="Hindi newspaper generator (v4.0 - HTML+CSS)")
    parser.add_argument("--output", "-o", default=None, help="Output PDF path")
    parser.add_argument("--offline", action="store_true", help="Use fallback articles only (no network)")
    parser.add_argument("--no-prompt", action="store_true", help="Skip manual article prompt")
    parser.add_argument("--add-article", action="store_true", help="Add a manual article and exit")
    parser.add_argument("--html-only", action="store_true", help="Output HTML only (no PDF)")
    args = parser.parse_args()

    ensure_dirs()

    if args.add_article:
        add_manual_article()
        return

    if not args.no_prompt:
        prompt_for_manual_article()

    # Default output path
    if not args.output:
        today = dt.datetime.now().strftime("%Y-%m-%d")
        args.output = str(BASE_DIR / f"Newspaper_{today}.pdf")

    print("=" * 60)
    print(f"  समाचार — v4.0 (HTML+CSS→PDF)")
    print(f"  Output: {args.output}")
    print(f"  Mode: {'OFFLINE' if args.offline else 'LIVE (RSS + Images)'}")
    print("=" * 60)

    # Prepare content
    articles = prepare_articles(offline=args.offline)
    ads = prepare_ads(offline=args.offline)
    print(f"📰 Total articles: {len(articles)}")
    print(f"📢 Total ads: {len(ads)}")

    # Render HTML
    page_htmls = render_newspaper_html(articles, ads)

    if args.html_only:
        html_path = args.output.replace(".pdf", ".html")
        # Save all pages concatenated for debugging
        combined = "\n".join(
            f"<!-- PAGE {i+1} -->{h}" for i, h in enumerate(page_htmls)
        )
        Path(html_path).write_text(combined, encoding="utf-8")
        print(f"✅ HTML saved: {html_path}")
        return

    # Save intermediate HTML for debugging
    debug_html = Path(args.output).with_suffix(".html")
    combined = "\n".join(
        f"<!-- PAGE {i+1} -->{h}" for i, h in enumerate(page_htmls)
    )
    debug_html.write_text(combined, encoding="utf-8")
    print(f"📄 Debug HTML saved: {debug_html}")

    # Generate PDF (one page at a time, merged)
    generate_pdf(page_htmls, args.output)


if __name__ == "__main__":
    main()
