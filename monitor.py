
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse
from io import BytesIO

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
DOWNLOADS = ROOT / 'downloads'

DATA.mkdir(exist_ok=True)
DOWNLOADS.mkdir(exist_ok=True)

CFG = json.loads(
    (ROOT / 'config.json').read_text(encoding='utf-8')
)

HK = timezone(timedelta(hours=8))
NOW = datetime.now(HK).isoformat(timespec='seconds')

SESSION = requests.Session()

SESSION.headers.update({
    'User-Agent': 'Mozilla/5.0 HOS2025-Monitor/3.0',
    'Cache-Control': 'no-cache, no-store, max-age=0',
    'Pragma': 'no-cache',
    'Expires': '0'
})

SLUGS = {
    'KaiYeung': 'kai-yeung',
    'WuiHei': 'wui-hei',
    'YingFai': 'ying-fai',
    'LongFung': 'long-fung',
    'YuFung': 'yu-fung'
}

BASE = 'https://hos.housingauthority.gov.hk/mini-site/hos2025/tc/'

EXPECTED = {
    'KaiYeung': 2,
    'WuiHei': 2,
    'YingFai': 2,
    'LongFung': 4,
    'YuFung': 4
}

EXPECTED_NORMAL = {
    'KaiYeung': 1090,
    'WuiHei': 820,
    'YingFai': 1408,
    'LongFung': 1730,
    'YuFung': 1878
}


def official(url):
    host = urlparse(url).hostname or ''
    return (
        urlparse(url).scheme == 'https'
        and (
            host == 'housingauthority.gov.hk'
            or host.endswith('.housingauthority.gov.hk')
        )
    )


def fetch(url):
    if not official(url):
        raise ValueError('Unexpected source domain')

    last_error = None

    for attempt in range(3):
        try:
            response = SESSION.get(
                url,
                timeout=45,
                headers={
                    'Cache-Control': 'no-cache, no-store, max-age=0',
                    'Pragma': 'no-cache',
                    'Expires': '0'
                }
            )

            response.raise_for_status()

            if not official(response.url):
                raise ValueError('Unexpected source domain')

            print(
                'FETCH:',
                response.url,
                '| HTTP:', response.status_code,
                '| Last-Modified:',
                response.headers.get('Last-Modified', 'unknown'),
                '| Age:',
                response.headers.get('Age', 'unknown')
            )

            return response

        except Exception as exc:
            last_error = exc

            if attempt < 2:
                time.sleep(2 ** attempt)

    raise RuntimeError(str(last_error))


def discover(url):
    slug = Path(urlparse(url).path).stem

    key = next(
        (k for k, v in SLUGS.items() if v == slug),
        None
    )

    if key is None:
        raise ValueError('Unknown project page: ' + url)

    host = 'https://www.housingauthority.gov.hk'
    status_base = host + '/mini-site/hos2025/common/pdf/status/'
    tx_base = host + '/hos/common/pdf/transactions/'

    expected = {}

    tx_name = 'transactions-' + key.lower() + '.pdf'

    expected[tx_name] = (
        'transactions',
        tx_base + tx_name
    )

    for i in range(EXPECTED[key]):
        prefix = 'status-' + slug + '-' + chr(97 + i)

        for suffix, kind in (
            ('.pdf', 'status_table'),
            ('-text.pdf', 'status_text')
        ):
            name = prefix + suffix
            expected[name] = (kind, status_base + name)

    found = {}

    try:
        response = fetch(url + '?query=skipcookies')

        soup = BeautifulSoup(
            response.content,
            'html.parser'
        )

        for a in soup.find_all('a', href=True):
            full = urljoin(response.url, a['href'])
            name = Path(urlparse(full).path).name.lower()

            if (
                official(full)
                and name in expected
                and urlparse(full).path.lower()
                == urlparse(expected[name][1]).path.lower()
            ):
                found[name] = full

            elif official(full) and name in expected:
                print('IGNORE NON-HOS2025 PATH:', full)

        print(
            'DISCOVERY:',
            key,
            len(found),
            '/',
            len(expected),
            'matched official links'
        )

    except Exception as exc:
        print('DISCOVERY WARNING:', key, repr(exc))

    links = []

    for name, (kind, direct) in expected.items():
        full = found.get(name, direct)

        if name not in found:
            print('DIRECT OFFICIAL PDF:', full)

        links.append({
            'url': full,
            'label': name,
            'kind': kind
        })

    return links


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def atomic_write(path, blob):
    temp = path.with_name(path.name + '.tmp')
    temp.write_bytes(blob)
    temp.replace(path)


def read_json(path, default):
    try:
        return json.loads(
            path.read_text(encoding='utf-8')
        )
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    atomic_write(
        path,
        json.dumps(
            obj,
            ensure_ascii=False,
            indent=2
        ).encode('utf-8')
    )


def valid_hash(path, digest):
    return (
        bool(digest)
        and path.is_file()
        and sha(path.read_bytes()) == digest
    )


def download_pdf(project, item, old_hashes, old_meta):
    url = item['url']
    response = fetch(url)

    if urlparse(response.url).path.lower() != urlparse(url).path.lower():
        raise ValueError(
            'Unexpected PDF redirect: ' + response.url
        )

    if (
        item['kind'] in ('status_text', 'status_table')
        and not urlparse(response.url).path.lower().startswith(
            '/mini-site/hos2025/common/pdf/status/'
        )
    ):
        raise ValueError(
            'Wrong sales scheme: ' + response.url
        )

    blob = response.content

    if not blob.startswith(b'%PDF-'):
        raise ValueError(
            'Response is not a valid PDF; final URL='
            + response.url
            + '; content-type='
            + str(response.headers.get('Content-Type', 'unknown'))
        )

    digest = sha(blob)

    filename = re.sub(
        r'[^A-Za-z0-9._-]',
        '_',
        Path(urlparse(url).path).name
    )

    folder = DOWNLOADS / project['key']
    folder.mkdir(exist_ok=True)

    target = folder / filename
    text_file = target.with_suffix('.txt')

    archive = folder / 'history'
    archive.mkdir(exist_ok=True)

    version = archive / (digest + '_' + filename)

    old = old_meta.get(url, {})
    unchanged = old_hashes.get(url) == digest

    cached = (
        unchanged
        and old.get('sha256') == digest
        and valid_hash(target, digest)
        and valid_hash(text_file, old.get('text_sha256'))
        and isinstance(old.get('pages'), int)
        and old['pages'] > 0
    )

    if cached:
        text_bytes = text_file.read_bytes()
        pages = old['pages']
        chars = len(text_bytes.decode('utf-8').strip())

    else:
        reader = PdfReader(BytesIO(blob))
        pages = len(reader.pages)

        if not pages:
            raise ValueError('Empty PDF')

        text = '\n'.join(
            page.extract_text() or ''
            for page in reader.pages
        )

        chars = len(text.strip())

        if (
            item['kind'] in ('transactions', 'status_text')
            and not chars
        ):
            raise ValueError(
                'Required PDF contains no extractable text'
            )

        text_bytes = text.encode('utf-8')

        atomic_write(target, blob)
        atomic_write(text_file, text_bytes)

    if not valid_hash(version, digest):
        atomic_write(version, blob)

    return {
        'url': url,
        'kind': item['kind'],
        'filename': filename,
        'path': target.relative_to(ROOT).as_posix(),
        'text_path': text_file.relative_to(ROOT).as_posix(),
        'sha256': digest,
        'text_sha256': sha(text_bytes),
        'changed': not unchanged,
        'pages': pages,
        'bytes': len(blob),
        'text_chars': chars,
        'checked_at': NOW,
        'last_modified': response.headers.get('Last-Modified'),
        'etag': response.headers.get('ETag'),
        'cache_age': response.headers.get('Age')
    }, not cached


def verify_normal_inventory(result):
    from parse import parse_status

    price = read_json(DATA / 'price_master.json', {})

    if price.get('unit_fields') != [
        'price_hkd',
        'official_rate_hkd_sqft',
        'area_sqft',
        'pdf_page'
    ]:
        raise RuntimeError(
            'Missing/invalid normal HOS2025 price master'
        )

    for project in result['projects']:
        key = project['key']

        expected = set(
            price.get('projects', {})
            .get(key, {})
            .get('units', {})
        )

        if len(expected) != EXPECTED_NORMAL[key]:
            raise RuntimeError(
                f'{key}: invalid ordinary price inventory '
                f'{len(expected)} / {EXPECTED_NORMAL[key]}'
            )

        observed = set()

        for f in project['pdfs']:
            if f['kind'] != 'status_text':
                continue

            if not urlparse(f['url']).path.lower().startswith(
                '/mini-site/hos2025/common/pdf/status/'
            ):
                raise RuntimeError(
                    'Wrong sales scheme: ' + f['url']
                )

            block = parse_status(ROOT / f['text_path'])

            if not block['verified']:
                raise RuntimeError(
                    f'{key} {block["block"]}: '
                    'remaining count or status overlap invalid'
                )

            for field in (
                'units',
                'selected_units',
                'sold_units'
            ):
                for u in block[field]:
                    token = (
                        f'{block["block"]}/'
                        f'{int(u["floor"])}/'
                        f'{int(u["unit"]):02d}'
                    )

                    if token in observed:
                        raise RuntimeError(
                            f'{key}: duplicate status {token}'
                        )

                    observed.add(token)

        missing = expected - observed
        unexpected = observed - expected

        print(
            f'NORMAL INVENTORY {key}: '
            f'{len(observed)} / {len(expected)}; '
            f'missing={len(missing)}, '
            f'unexpected={len(unexpected)}'
        )

        if missing or unexpected:
            raise RuntimeError(
                f'{key}: ordinary HOS inventory mismatch; '
                f'missing={len(missing)}, '
                f'unexpected={len(unexpected)}. '
                'Review official status/price list before publishing.'
            )


def manifest_signature(index):
    return sorted(
        (
            p['key'],
            f['url'],
            f['kind'],
            f['sha256'],
            f.get('text_sha256')
        )
        for p in index.get('projects', [])
        for f in p.get('pdfs', [])
    )


def manifest_hash(index):
    return sha(
        json.dumps(
            manifest_signature(index),
            ensure_ascii=False
        ).encode('utf-8')
    )


def output_flag(flag):
    if os.environ.get('GITHUB_OUTPUT'):
        with open(
            os.environ['GITHUB_OUTPUT'],
            'a',
            encoding='utf-8'
        ) as f:
            f.write(
                'needs_parse=' + str(flag).lower() + '\n'
            )


def summary(message):
    print(message)

    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(
            os.environ['GITHUB_STEP_SUMMARY'],
            'a',
            encoding='utf-8'
        ) as f:
            f.write(message + '\n\n')


def main():
    hashes_file = DATA / 'hashes.json'
    index_file = DATA / 'index.json'

    old_hashes = read_json(hashes_file, {})
    old_index = read_json(index_file, {})

    old_meta = {
        f['url']: f
        for p in old_index.get('projects', [])
        for f in p.get('pdfs', [])
    }

    new_hashes = dict(old_hashes)

    result = {
        'updated_at': NOW,
        'projects': [],
        'total_pdfs': 0,
        'changed_pdfs': 0,
        'transactions_changed': 0,
        'sales_status_changed': 0,
        'errors': []
    }

    repairs = False

    if (
        {p['key'] for p in CFG['projects']} != set(EXPECTED)
        or len(CFG['projects']) != 5
    ):
        raise RuntimeError(
            'Expected exactly five configured projects'
        )

    for project in CFG['projects']:
        key = project['key']
        url = BASE + SLUGS[key] + '.html'

        record = {
            'name': project['name'],
            'key': key,
            'source': url,
            'pdfs': [],
            'errors': [],
            'remaining_units': None,
            'unit_status_verified': False,
            'transactions_changed': 0,
            'sales_status_changed': 0
        }

        print('\nPROJECT:', project['name'])

        try:
            links = discover(url)

            if not links:
                raise RuntimeError(
                    'No official PDF links found'
                )

            names = [
                Path(urlparse(i['url']).path).name
                for i in links
            ]

            if len(set(names)) != len(names):
                raise RuntimeError(
                    'Duplicate PDF filenames'
                )

            for item in links:
                try:
                    pdf, rebuilt = download_pdf(
                        project,
                        item,
                        old_hashes,
                        old_meta
                    )

                    repairs = repairs or rebuilt

                    record['pdfs'].append(pdf)

                    new_hashes[pdf['url']] = pdf['sha256']

                    result['total_pdfs'] += 1
                    result['changed_pdfs'] += int(
                        pdf['changed']
                    )

                    if pdf['changed']:
                        if pdf['kind'] == 'transactions':
                            result['transactions_changed'] += 1
                            record['transactions_changed'] += 1

                        elif pdf['kind'] in (
                            'status_text',
                            'status_table'
                        ):
                            result['sales_status_changed'] += 1
                            record['sales_status_changed'] += 1

                    print(
                        'OK:',
                        pdf['filename'],
                        'new' if pdf['changed'] else 'unchanged'
                    )

                except Exception as exc:
                    record['errors'].append(
                        item['url'] + ': ' + str(exc)
                    )

                time.sleep(0.5)

            kinds = {
                p['kind']
                for p in record['pdfs']
            }

            for kind in (
                'transactions',
                'status_table',
                'status_text'
            ):
                if kind not in kinds:
                    record['errors'].append(
                        'Missing ' + kind
                    )

            expected = {
                chr(65 + i)
                for i in range(EXPECTED[key])
            }

            actual = []

            for p in record['pdfs']:
                if p['kind'] == 'status_text':
                    match = re.search(
                        r'-([a-z])-text\.pdf$',
                        p['filename'],
                        re.I
                    )

                    if match:
                        actual.append(
                            match.group(1).upper()
                        )

            if (
                set(actual) != expected
                or len(actual) != len(expected)
                or sum(
                    p['kind'] == 'status_text'
                    for p in record['pdfs']
                ) != len(expected)
            ):
                record['errors'].append(
                    'Missing or unexpected sales status text blocks'
                )

            table_blocks = []

            for p in record['pdfs']:
                if p['kind'] == 'status_table':
                    match = re.search(
                        r'-([a-z])\.pdf$',
                        p['filename'],
                        re.I
                    )

                    if match:
                        table_blocks.append(
                            match.group(1).upper()
                        )

            if (
                set(table_blocks) != expected
                or len(table_blocks) != len(expected)
                or sum(
                    p['kind'] == 'status_table'
                    for p in record['pdfs']
                ) != len(expected)
            ):
                record['errors'].append(
                    'Missing or unexpected sales status table blocks'
                )

        except Exception as exc:
            record['errors'].append(str(exc))

        record['success'] = not record['errors']

        result['errors'].extend(
            project['name'] + ': ' + error
            for error in record['errors']
        )

        result['projects'].append(record)

    result['success'] = (
        bool(result['total_pdfs'])
        and not result['errors']
    )

    if not result['success']:
        for error in result['errors']:
            print('ERROR:', error)

        summary(
            '同步失敗：官方PDF未能完整下載或驗證；'
            '保留上一個已核對版本。'
        )

        raise SystemExit(1)

    verify_normal_inventory(result)

    dashboard = read_json(
        DATA / 'dashboard.json',
        {}
    )

    complete = (
        dashboard.get('validation_version') == 1
        and len(dashboard.get('projects', [])) == 5
        and {
            p.get('id')
            for p in dashboard['projects']
        } == set(EXPECTED)
        and all(
            p.get('verified') is True
            for p in dashboard['projects']
        )
        and dashboard.get('source_manifest_sha256')
        == manifest_hash(result)
    )

    transactions_changed = (
        result['transactions_changed'] > 0
    )

    sales_status_changed = (
        result['sales_status_changed'] > 0
    )

    force_parse = (
        os.environ.get(
            'FORCE_PARSE', ''
        ).lower() == 'true'
    )

    needs_parse = (
        transactions_changed
        or sales_status_changed
        or repairs
        or not old_index.get('success')
        or manifest_signature(old_index)
        != manifest_signature(result)
        or not complete
        or force_parse
    )

    summary(
        f'官方PDF檢查時間：{NOW}\n'
        f'成功檢查：{result["total_pdfs"]}份PDF\n'
        f'成交紀錄更新：{result["transactions_changed"]}份\n'
        f'銷售情況更新：{result["sales_status_changed"]}份'
    )

    if needs_parse:
        if (
            repairs
            or not old_index.get('success')
            or manifest_signature(old_index)
            != manifest_signature(result)
            or new_hashes != old_hashes
        ):
            write_json(index_file, result)
            write_json(hashes_file, new_hashes)

        if transactions_changed and sales_status_changed:
            summary(
                '成交紀錄及銷售情況均有更新：'
                '重新解析及核對。'
            )

        elif transactions_changed:
            summary(
                '成交紀錄有更新：'
                '同步新版成交資料，保留現有銷售情況。'
            )

        elif sales_status_changed:
            summary(
                '銷售情況有更新：'
                '同步新版銷控資料，保留現有成交紀錄。'
            )

        else:
            summary(
                '執行強制解析或修復數據，'
                '仍須通過完整性核對。'
            )

    else:
        summary(
            '成交紀錄及銷售情況均沒有新版本；'
            '沿用上一個有效數據版本。'
        )

    output_flag(needs_parse)


if __name__ == '__main__':
    main()
