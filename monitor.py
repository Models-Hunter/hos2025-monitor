import hashlib
import json
import re
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader
from io import BytesIO

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DOWNLOADS = ROOT / "downloads"

DATA.mkdir(exist_ok=True)
DOWNLOADS.mkdir(exist_ok=True)

CFG = json.loads(
    (ROOT / "config.json").read_text(encoding="utf-8")
)

HK = timezone(timedelta(hours=8))
NOW = datetime.now(HK).isoformat(timespec="seconds")

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 HOS2025-Monitor/2.0"
})

SLUGS = {
    "KaiYeung": "kai-yeung",
    "WuiHei": "wui-hei",
    "YingFai": "ying-fai",
    "LongFung": "long-fung",
    "YuFung": "yu-fung"
}

BASE = (
    "https://hos.housingauthority.gov.hk"
    "/mini-site/hos2025/tc/"
)

def fetch(url):
    last_error = None
    for attempt in range(3):
        try:
            r = SESSION.get(url, timeout=45)
            r.raise_for_status()

            host = urlparse(r.url).hostname or ""
            if not (
                host == "housingauthority.gov.hk"
                or host.endswith(".housingauthority.gov.hk")
            ):
                raise ValueError("Unexpected source domain")

            return r
        except Exception as e:
            last_error = e
            time.sleep(2 ** attempt)

    raise RuntimeError(str(last_error))


def discover(url):
    r = fetch(url)
    soup = BeautifulSoup(r.content, "html.parser")

    links = []
    seen = set()
    special = False

    for node in soup.descendants:

        if isinstance(node, str):
            text = str(node).strip()

            if "銷售情況" in text:
                if "宏福苑" in text or "特設" in text:
                    special = True
                elif "2025" in text:
                    special = False

            continue

        if getattr(node, "name", None) != "a":
            continue

        href = node.get("href", "")
        label = node.get_text(" ", strip=True)
        full = urljoin(r.url, href)

        if not urlparse(full).path.lower().endswith(".pdf"):
            continue

        host = urlparse(full).hostname or ""
        if not (
            host == "housingauthority.gov.hk"
            or host.endswith(".housingauthority.gov.hk")
        ):
            continue

        if "成交紀錄冊" in label:
            kind = "transactions"

        elif "表列形式" in label and not special:
            kind = "status_table"

        elif "純文字" in label and not special:
            kind = "status_text"

        else:
            continue

        if full in seen:
            continue

        seen.add(full)

        links.append({
            "url": full,
            "label": label,
            "kind": kind
        })

    return links


def download_pdf(project, item, old_hashes):
    url = item["url"]
    response = fetch(url)
    blob = response.content

    if not blob.startswith(b"%PDF-"):
        raise ValueError("Response is not a valid PDF")

    digest = hashlib.sha256(blob).hexdigest()

    filename = Path(urlparse(url).path).name
    filename = re.sub(
        r"[^A-Za-z0-9._-]", "_", filename
    )

    folder = DOWNLOADS / project["key"]
    folder.mkdir(exist_ok=True)

    target = folder / filename

    archive = folder / "history"
    archive.mkdir(exist_ok=True)

    version = archive / (
        digest + "_" + filename
    )

    if not version.exists():
        version.write_bytes(blob)

    target.write_bytes(blob)

    reader = PdfReader(BytesIO(blob))
    pages = []

    for page in reader.pages:
        pages.append(page.extract_text() or "")

    text = "\n".join(pages)

    text_file = target.with_suffix(".txt")
    text_file.write_text(text, encoding="utf-8")

    return {
        "url": url,
        "kind": item["kind"],
        "filename": filename,
        "path": target.relative_to(ROOT).as_posix(),
        "text_path": text_file.relative_to(ROOT).as_posix(),
        "sha256": digest,
        "changed": old_hashes.get(url) != digest,
        "pages": len(reader.pages),
        "bytes": len(blob),
        "text_chars": len(text.strip()),
        "checked_at": NOW
    }


def read_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(
            path.read_text(encoding="utf-8")
        )
    except Exception:
        return default


def write_json(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(
            obj,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )
    temp.replace(path)


def main():
    hashes_file = DATA / "hashes.json"
    old_hashes = read_json(hashes_file, {})
    new_hashes = dict(old_hashes)

    result = {
        "updated_at": NOW,
        "projects": [],
        "total_pdfs": 0,
        "changed_pdfs": 0,
        "errors": []
    }

    for project in CFG["projects"]:

        key = project["key"]
        url = BASE + SLUGS[key] + ".html"

        record = {
            "name": project["name"],
            "key": key,
            "source": url,
            "pdfs": [],
            "errors": [],
            "remaining_units": None,
            "unit_status_verified": False
        }

        print("\nPROJECT:", project["name"])

        try:
            links = discover(url)

            if not links:
                raise RuntimeError("No official PDF links found")

            for item in links:
                try:
                    pdf = download_pdf(
                        project, item, old_hashes
                    )

                    record["pdfs"].append(pdf)
                    new_hashes[pdf["url"]] = pdf["sha256"]

                    result["total_pdfs"] += 1

                    if pdf["changed"]:
                        result["changed_pdfs"] += 1

                    print(
                        "OK:",
                        pdf["filename"],
                        pdf["bytes"],
                        "bytes"
                    )

                except Exception as e:
                    record["errors"].append(
                        item["url"] + ": " + str(e)
                    )

                time.sleep(0.5)

            kinds = {
                p["kind"] for p in record["pdfs"]
            }

            if "transactions" not in kinds:
                record["errors"].append(
                    "Missing transaction register"
                )

            if "status_table" not in kinds:
                record["errors"].append(
                    "Missing sales status tables"
                )

            if "status_text" not in kinds:
                record["errors"].append(
                    "Missing sales status text PDFs"
                )

        except Exception as e:
            record["errors"].append(str(e))

        record["success"] = not record["errors"]

        for error in record["errors"]:
            result["errors"].append(
                project["name"] + ": " + error
            )

        result["projects"].append(record)

    result["success"] = (
        result["total_pdfs"] > 0
        and not result["errors"]
    )

    write_json(DATA / "index.json", result)
    write_json(hashes_file, new_hashes)

    print("\nTOTAL PDFs:", result["total_pdfs"])
    print("CHANGED PDFs:", result["changed_pdfs"])

    for error in result["errors"]:
        print("ERROR:", error)

    if not result["success"]:
        raise SystemExit(1)

    print("PDF download stage completed")


if __name__ == "__main__":
    main()
