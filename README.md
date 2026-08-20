# 📰 Newspaper Generator (दैनिक समाचार)

Generates a complete **8-page Hindi broadsheet newspaper as a single PDF** — real news from Google News RSS, image fetching, Jinja2 HTML templates rendered via WeasyPrint.

## ✨ Features

- 📄 **8-page broadsheet PDF** — masthead, breaking-news banner, editorial, national/international/sports/tech pages, crossword + horoscope, classifieds
- 📰 **Live news** — pulls Hindi headlines from Google News RSS (categorized: national, politics, sports, tech, business, health, education, entertainment)
- 🖼️ **Auto images** — fetches images from Wikimedia Commons with a keyword-based search, with stock fallbacks
- 📢 **Ad layout engine** — fictional placeholder ads (fully configurable), color-matched to the paper's design
- 🈂️ **Hindi-first typography** — local Devanagari fonts (Noto Sans Devanagari), smart text cleaning & punctuation polishing
- 🔌 **Extensible** — Jinja2 templates, manual-article JSON support, per-article source attribution
- 📦 **Offline mode** — `--offline` generates a full paper from fallback content with no network
- 🖨️ **PDF via WeasyPrint** — one page at a time, merged with `pdfunite` for reliability

## 🚀 Usage

```bash
# install dependencies (Arch)
sudo pacman -S python-pillow python-jinja python-weasyprint poppler   # poppler = pdfunite
pip install feedparser

# generate today's paper
python hindi_newspaper_generator.py

# options
python hindi_newspaper_generator.py --output my_paper.pdf   # custom output path
python hindi_newspaper_generator.py --offline               # no network needed
python hindi_newspaper_generator.py --html-only             # HTML pages only, no PDF
python hindi_newspaper_generator.py --add-article           # add a manual article
```

## 🗞️ What's inside

```
├── hindi_newspaper_generator.py   # main script (v4: HTML+CSS → PDF)
├── templates/
│   ├── newspaper.html           # Jinja2 page templates (8 pages)
│   └── base.css                 # shared print stylesheet
├── assets/                # sports images etc.
└── fonts/                       # Noto Sans Devanagari (local, for WeasyPrint)
```

## ⚙️ How it works

1. **News pipeline** — Google News RSS (Hindi) queried per category → headlines cleaned (`polish_hindi_text`), source attribution stripped
2. **Layout** — Jinja2 renders each page from the article data; images placed with graceful fallbacks
3. **PDF** — WeasyPrint renders each page HTML → PDF, then `pdfunite` merges into the final newspaper

## 📝 Customizing

- **Ads** — edit `DEFAULT_ADS` in the script (name, tagline, phone, accent color, image query)
- **Newspaper name / contact** — edit `NEWSPAPER_NAME`, `EMAIL`, `CONTACT_LINE` constants
- **Templates** — `templates/` are plain Jinja2; restyle freely

## ⚠️ Notes

- Google News RSS may throttle under heavy use — cached articles are stored in `news_cache/`
- `--offline` uses built-in fallback articles (no network)
- Fonts are downloaded once on first run from Google Fonts