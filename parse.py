
import json
import re
import hashlib
from pathlib import Path
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parent
DOWNLOADS = ROOT / 'downloads'
DATA = ROOT / 'data'

HK = timezone(timedelta(hours=8))

PROJECTS = {
    'KaiYeung': '啟陽苑',
    'WuiHei': '匯熙苑',
    'YingFai': '影輝苑',
    'LongFung': '朗風苑',
    'YuFung': '裕豐苑'
}

EXPECTED_BLOCKS = {
    'KaiYeung': 2,
    'WuiHei': 2,
    'YingFai': 2,
    'LongFung': 4,
    'YuFung': 4
}


def read_text(path):
    return path.read_text(
        encoding='utf-8-sig',
        errors='replace'
    )


def extract_units(text, status):
    pattern = (
        rf'以下為{status}單位\s*[:：]'
        r'(.*?)'
        r'(?=以下為(?:未售|已選|已售)單位'
        r'|The following'
        r'|Last Modified Date'
        r'|Sale of Home Ownership Scheme'
        r'|\Z)'
    )

    section = re.search(
        pattern,
        text,
        re.S | re.I
    )

    if not section:
        return []

    matches = re.findall(
        r'(\d+)\s*樓\s*單位\s*(\d+)',
        section.group(1)
    )

    return [
        {
            'floor': str(f),
            'unit': str(u).zfill(2)
        }
        for f, u in sorted({
            (int(f), int(u))
            for f, u in matches
        })
    ]


def unit_keys(units):
    return {
        (u['floor'], u['unit'])
        for u in units
    }


def parse_status(path):
    text = read_text(path)

    count = re.search(
        r'剩餘單位數目\s*[:：]\s*([\d,]+)',
        text
    )

    updated = re.search(
        r'最後更新日期\s*[:：]\s*([^\n]+)',
        text
    )

    block = re.search(
        r'-([a-z])-text\.txt$',
        path.name,
        re.I
    )

    if not count or not block:
        raise ValueError(
            f'Cannot parse {path.name}'
        )

    remaining = int(
        count.group(1).replace(',', '')
    )

    available = extract_units(text, '未售')
    selected = extract_units(text, '已選')
    sold = extract_units(text, '已售')

    a, b, c = map(
        unit_keys,
        (available, selected, sold)
    )

    overlap = (a & b) | (a & c) | (b & c)

    verified = (
        len(available) == remaining
        and not overlap
    )

    return {
        'block': block.group(1).upper(),
        'updated': (
            updated.group(1).strip()
            if updated else None
        ),
        'remaining': remaining,
        'units': available,
        'available_count': len(available),
        'selected_count': len(selected),
        'sold_count': len(sold),
        'selected_units': selected,
        'sold_units': sold,
        'count_difference': (
            len(available) - remaining
        ),
        'overlap_count': len(overlap),
        'verified': verified,
        'source': str(path.relative_to(ROOT))
    }


def parse_transaction_updated(path):
    text = read_text(path)

    pattern = (
        r'(?:Date\s*&\s*Time\s*of\s*Update'
        r'|更新日期及時間)'
        r'\s*[:：]\s*'
        r'(\d{1,2})'
        r'(?::(\d{2}))?'
        r'\s*([AP]M)'
        r'\s*[,，]\s*'
        r'(\d{2}-\d{2}-\d{4})'
    )

    matches = re.findall(
        pattern,
        text,
        re.I
    )

    dates = set()

    for hour, minute, period, day in matches:
        try:
            dt = datetime.strptime(
                f'{hour}:{minute or "00"}'
                f'{period.upper()}, {day}',
                '%I:%M%p, %d-%m-%Y'
            )

            dates.add(
                dt.replace(
                    tzinfo=HK
                ).isoformat(
                    timespec='minutes'
                )
            )

        except ValueError:
            continue

    if len(dates) != 1:
        return None

    return dates.pop()


def parse_transactions(path):
    text = read_text(path)

    pattern = re.compile(
        r'(?m)^\s*(\d+)\s+'
        r'(\d{2}-\d{2}-\d{4})\s+'
        r'(?:(\d{2}-\d{2}-\d{4}|-)\s+)?'
        r'([A-Z])\s*座\s+'
        r'BLOCK\s+\4\s+'
        r'(\d+)\s+(\d+)\s+'
        r'([\d,]+\.\d{2})',
        re.I
    )

    records = {}

    for m in pattern.finditer(text):
        serial, date, cancel, block, floor, unit, price = m.groups()

        row = {
            'serial': int(serial),
            'date': date,
            'cancelled': (
                cancel
                if cancel not in (None, '-')
                else None
            ),
            'block': block.upper(),
            'floor': floor,
            'unit': unit.zfill(2),
            'price': float(
                price.replace(',', '')
            )
        }

        if (
            serial in records
            and records[serial] != row
        ):
            raise ValueError(
                f'{path.name}: conflicting serial {serial}'
            )

        records[serial] = row

    return sorted(
        records.values(),
        key=lambda x: x['serial']
    )


def verified_path(key, pdf):
    path = (
        ROOT / pdf['text_path']
    ).resolve()

    if (
        path.parent != (DOWNLOADS / key).resolve()
        or path.suffix != '.txt'
    ):
        raise ValueError(
            'Unexpected source path: ' + str(path)
        )

    digest = hashlib.sha256(
        path.read_bytes()
    ).hexdigest()

    if digest != pdf.get('text_sha256'):
        raise ValueError(
            'Text hash mismatch: ' + path.name
        )

    return path


def transaction_identity(r):
    return (
        r['serial'],
        r['date'],
        r['block'],
        str(r['floor']),
        str(r['unit']).zfill(2),
        float(r['price'])
    )


def main():
    DATA.mkdir(exist_ok=True)

    index = json.loads(
        (DATA / 'index.json').read_text(
            encoding='utf-8'
        )
    )

    if index.get('success') is not True:
        raise RuntimeError(
            'Download stage not verified'
        )

    manifest = {
        p['key']: p
        for p in index['projects']
    }

    if (
        set(manifest) != set(PROJECTS)
        or len(index['projects']) != len(PROJECTS)
    ):
        raise RuntimeError(
            'Incomplete project manifest'
        )

    target = DATA / 'dashboard.json'

    previous = (
        json.loads(
            target.read_text(encoding='utf-8')
        )
        if target.exists()
        else {}
    )

    old_projects = {
        p['id']: p
        for p in previous.get('projects', [])
    }

    signature = sorted(
        (
            p['key'],
            f['url'],
            f['kind'],
            f['sha256'],
            f.get('text_sha256')
        )
        for p in index['projects']
        for f in p['pdfs']
    )

    source_hash = hashlib.sha256(
        json.dumps(
            signature,
            ensure_ascii=False
        ).encode('utf-8')
    ).hexdigest()

    output = {
        'generated_at': datetime.now(HK).isoformat(),
        'validation_version': 1,
        'source_manifest_sha256': source_hash,
        'projects': []
    }

    for key, name in PROJECTS.items():

        blocks = []
        transactions = []
        warnings = []
        transaction_times = []

        if manifest[key].get('success') is not True:
            raise RuntimeError(
                f'{name}: failed download'
            )

        for pdf in manifest[key]['pdfs']:

            if pdf['kind'] not in (
                'status_text',
                'transactions'
            ):
                continue

            path = verified_path(key, pdf)

            if pdf['kind'] == 'status_text':

                b = parse_status(path)
                blocks.append(b)

                print(
                    name,
                    'Block:', b['block'],
                    'Official:', b['remaining'],
                    'Available:', b['available_count'],
                    'Verified:', b['verified']
                )

                if not b['verified']:
                    raise RuntimeError(
                        f'{name} {path.name}: '
                        f'official={b["remaining"]}, '
                        f'parsed={b["available_count"]}, '
                        f'overlap={b["overlap_count"]}'
                    )

            else:

                if not re.fullmatch(
                    r'transactions-.*\.txt',
                    path.name,
                    re.I
                ):
                    raise RuntimeError(
                        'Unexpected transaction filename: '
                        + path.name
                    )

                transactions.extend(
                    parse_transactions(path)
                )

                transaction_times.append(
                    parse_transaction_updated(path)
                )

        expected = {
            chr(65 + i)
            for i in range(EXPECTED_BLOCKS[key])
        }

        if (
            len(blocks) != len(expected)
            or {b['block'] for b in blocks} != expected
        ):
            raise RuntimeError(
                f'{name}: missing or duplicate blocks'
            )

        blocks.sort(
            key=lambda b: b['block']
        )

        if not transactions:
            raise RuntimeError(
                f'{name}: no transaction rows parsed; '
                'review source PDF before publishing'
            )

        unique = {
            json.dumps(r, sort_keys=True): r
            for r in transactions
        }

        transactions = sorted(
            unique.values(),
            key=lambda r: (
                r['serial'],
                r['date'],
                r['block'],
                r['floor'],
                r['unit']
            )
        )

        old_rows = old_projects.get(
            key, {}
        ).get(
            'transactions', []
        )

        old_ids = {
            transaction_identity(r)
            for r in old_rows
        }

        new_ids = {
            transaction_identity(r)
            for r in transactions
        }

        if old_ids - new_ids:
            raise RuntimeError(
                f'{name}: '
                f'{len(old_ids - new_ids)} '
                'previous transaction identities missing '
                'or changed; review official correction/parse '
                'before publishing'
            )

        remaining = sum(
            b['remaining']
            for b in blocks
        )

        tx_updated = None

        if (
            transaction_times
            and None not in transaction_times
            and len(set(transaction_times)) == 1
        ):
            tx_updated = transaction_times[0]

        if tx_updated is None:
            warnings.append(
                '未能確認成交紀錄冊官方更新日期'
            )

        output['projects'].append({
            'id': key,
            'name': name,
            'remaining': remaining,
            'verified': True,
            'blocks': blocks,
            'transactions': transactions,
            'transaction_count': len(transactions),
            'transactions_verified': False,
            'transactions_updated': tx_updated,
            'warnings': warnings
        })

        print(
            name,
            'Remaining:', remaining,
            'Transactions parsed:', len(transactions)
        )

        print(
            name,
            'Official transaction update:',
            tx_updated or 'UNKNOWN'
        )

        for b in blocks:
            print(
                name,
                'Block:', b['block'],
                'Official sales status update:',
                b['updated']
            )

    def content(d):
        return {
            k: v
            for k, v in d.items()
            if k != 'generated_at'
        }

    if content(previous) == content(output):
        print(
            'Dashboard unchanged; '
            'preserve previous generated_at'
        )
        return

    temp = target.with_suffix('.tmp')

    temp.write_text(
        json.dumps(
            output,
            ensure_ascii=False,
            indent=2
        ),
        encoding='utf-8'
    )

    temp.replace(target)

    print(
        'Dashboard data saved:',
        target
    )


if __name__ == '__main__':
    main()
