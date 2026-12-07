#!/usr/bin/env python3
"""Fetch official HOS 2025 PDFs, archive versions, extract searchable PDF text."""
import hashlib, json, re, sys, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
DATA = ROOT / "data"
DOWNLOADS = ROOT / "downloads"
DATA.mkdir(exist_ok=True)
DOWNLOADS.mkdir(exist_ok=True)
HEADERS = {"User-Agent": "HOS2025-ReadOnly-Monitor/1.0 (personal research; contact: none)"}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

def sha256(blob):
    return hashlib.sha256(blob).hexdigest()

def safe_name(s):
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", s)
    return s[:140] or "document.pdf"

def find_pdf_links(project):
    """Discover PDF links from each official project landing page."""
    r = SESSION.get(project["url"], timeout=40)
    r.raise_for_status()
    soup = BeautifulSoup(r.content, "html.parser")
    found = {}
    for a in soup.select("a[href]"):
        href = urljoin(r.url, a.get("href", "").strip())
        label = " ".join(a.get_text(" ", strip=True).split())
        if ".pdf" in urlparse(href).path.lower() or ".pdf" in href.lower():
            if "housingauthority.gov.hk" not in urlparse(href).netloc.lower():
                continue
            key = href.split("#")[0]
            found[key] = {"url": key, "label": label or Path(urlparse(key).path).name}
    return list(found.values())

def pdf_text(blob):
    try:
        reader = PdfReader(__import__("io").BytesIO(blob))
        pages = []
        for i, page in enumerate(reader.pages):
            pages.append(page.extract_text() or "")
        return "\n".join(pages), len(reader.pages)
    except Exception as e:
        return "", 0

def classify(label, url, text):
    s = (label + " " + url + " " + text[:2500]).lower()
    if any(x in s for x in ["成交紀錄", "register of transactions", "transaction"]):
        return "成交紀錄"
    if any(x in s for x in ["銷售情況", "status of sale", "sale status"]):
        return "銷售情況"
    return "其他PDF"

def extract_units(text):
    """Conservative row-level extraction; unknown layouts remain unclassified."""
    rows = []
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if not line:
            continue
        # Common flat identifier forms: Block A / A座 + floor + flat.
        m = re.search(r"(?:(?:第)?([A-D])座|Block\s*([A-D]))\s*([0-9]{1,2})\s*樓?\s*([0-9]{1,3})", line, re.I)
        if m:
            block = (m.group(1) or m.group(2)).upper()
            floor, flat = m.group(3), m.group(4)
            rows.append({"block":block, "floor":floor, "flat":flat, "source_line":line[:240]})
    return rows

def main():
    now = datetime.now(timezone.utc).astimezone()
    index_path = DATA / "index.json"
    old = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {"documents": [], "runs": []}
    previous = {d["url"]: d for d in old.get("documents", [])}
    docs, changes, errors = [], [], []
    for p in CFG["projects"]:
        try:
            links = find_pdf_links(p)
            if not links:
                errors.append(f'{p["name"]}: 頁面未找到 PDF 連結，需人工檢查網站結構')
            for item in links:
                try:
                    resp = SESSION.get(item["url"], timeout=60)
                    resp.raise_for_status()
                    blob = resp.content
                    if not blob.startswith(b"%PDF"):
                        continue
                    digest = sha256(blob)
                    prior = previous.get(item["url"])
                    changed = not prior or prior.get("sha256") != digest
                    if changed:
                        stamp = now.strftime("%Y%m%d_%H%M%S")
                        fn = safe_name(f'{p["key"]}_{stamp}_{Path(urlparse(item["url"]).path).name}')
                        if not fn.lower().endswith(".pdf"):
                            fn += ".pdf"
                        (DOWNLOADS / fn).write_bytes(blob)
                        changes.append({"project":p["name"], "label":item["label"], "file":fn, "url":item["url"]})
                    txt, pages = pdf_text(blob)
                    kind = classify(item["label"], item["url"], txt)
                    units = extract_units(txt) if kind == "銷售情況" else []
                    docs.append({
                        "project":p["name"], "project_key":p["key"], "label":item["label"],
                        "url":item["url"], "sha256":digest, "kind":kind, "pages":pages,
                        "text":txt[:120000], "units":units,
                        "last_seen":now.isoformat(),
                        "last_changed": now.isoformat() if changed else (prior or {}).get("last_changed"),
                        "latest_file": (changes[-1]["file"] if changed and changes else (prior or {}).get("latest_file"))
                    })
                    time.sleep(0.4)
                except Exception as e:
                    errors.append(f'{p["name"]} / {item["url"]}: {e}')
        except Exception as e:
            errors.append(f'{p["name"]}: {e}')
    # Preserve prior metadata if a page was temporarily unavailable.
    seen_urls = {d["url"] for d in docs}
    for url, d in previous.items():
        if url not in seen_urls:
            docs.append(d)
    docs.sort(key=lambda x:(x["project"], x["kind"], x["label"]))
    run = {
        "checked_at":now.isoformat(), "checked_at_hk":now.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Hong_Kong")).isoformat(),
        "changed_count":len(changes), "errors":errors, "changes":changes
    }
    runs = ([run] + old.get("runs", []))[:CFG.get("history_limit",180)]
    payload = {"documents":docs, "runs":runs, "latest_run":run,
               "method_note":"PDF連結由房委會官方屋苑頁面自動發現；PDF文字抽取屬保守解析，未能識別的格式不會被推算成單位狀態。"}
    tmp = index_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(index_path)
    print(json.dumps(run, ensure_ascii=False, indent=2))
    if errors:
        print("WARNINGS:", *errors, sep="\n", file=sys.stderr)

if __name__ == "__main__":
    main()
