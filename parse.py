import json
import re
import hashlib
from collections import Counter, defaultdict
from pathlib import Path
from datetime import datetime, timezone, timedelta
from decimal import Decimal

ROOT = Path(__file__).resolve().parent
DOWNLOADS = ROOT / 'downloads'
DATA = ROOT / 'data'
HK = timezone(timedelta(hours=8))
PROJECTS = {
    'KaiYeung': '啟陽苑', 'WuiHei': '匯熙苑', 'YingFai': '影輝苑',
    'LongFung': '朗風苑', 'YuFung': '裕豐苑'
}
EXPECTED_BLOCKS = {'KaiYeung': 2, 'WuiHei': 2, 'YingFai': 2, 'LongFung': 4, 'YuFung': 4}


def read_text(path):
    return path.read_text(encoding='utf-8-sig', errors='replace')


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
    section = re.search(pattern, text, re.S | re.I)
    if not section:
        return []
    matches = re.findall(r'(\d+)\s*樓\s*單位\s*(\d+)', section.group(1))
    return [{'floor': str(f), 'unit': str(u).zfill(2)}
            for f, u in sorted({(int(f), int(u)) for f, u in matches})]


def unit_keys(units):
    return {(u['floor'], u['unit']) for u in units}


def parse_status(path):
    text = read_text(path)
    count = re.search(r'剩餘單位數目\s*[:：]\s*([\d,]+)', text)
    updated = re.search(r'最後更新日期\s*[:：]\s*([^\n]+)', text)
    block = re.search(r'-([a-z])-text\.txt$', path.name, re.I)
    if not count or not block:
        raise ValueError(f'Cannot parse {path.name}')
    remaining = int(count.group(1).replace(',', ''))
    available = extract_units(text, '未售')
    selected = extract_units(text, '已選')
    sold = extract_units(text, '已售')
    a, b, c = map(unit_keys, (available, selected, sold))
    overlap = (a & b) | (a & c) | (b & c)
    return {
        'block': block.group(1).upper(),
        'updated': updated.group(1).strip() if updated else None,
        'remaining': remaining, 'units': available,
        'available_count': len(available), 'selected_count': len(selected),
        'sold_count': len(sold), 'selected_units': selected, 'sold_units': sold,
        'count_difference': len(available) - remaining,
        'overlap_count': len(overlap),
        'verified': len(available) == remaining and not overlap,
        'source': str(path.relative_to(ROOT))
    }


def parse_transaction_updated(path):
    text = read_text(path)
    pattern = (
        r'(?:Date\s*&\s*Time\s*of\s*Update|更新日期及時間)'
        r'\s*[:：]\s*(\d{1,2})(?::(\d{2}))?\s*([AP]M)'
        r'\s*[,，]\s*(\d{2}-\d{2}-\d{4})'
    )
    dates = set()
    for hour, minute, period, day in re.findall(pattern, text, re.I):
        try:
            dt = datetime.strptime(f'{hour}:{minute or "00"}{period.upper()}, {day}', '%I:%M%p, %d-%m-%Y')
            dates.add(dt.replace(tzinfo=HK).isoformat(timespec='minutes'))
        except ValueError:
            continue
    return dates.pop() if len(dates) == 1 else None


def parse_transactions(path):
    text = read_text(path)
    pattern = re.compile(
        r'(?m)^\s*(\d+)\s+'
        r'(\d{2}-\d{2}-\d{4})\s+'
        r'(?:(\d{2}-\d{2}-\d{4}|-)\s+)?'
        r'([A-Z])\s*座\s+'
        r'BLOCK\s+\4\s+'
        r'(\d+)\s+(\d+)\s+'
        r'([\d,]+\.\d{2})', re.I
    )
    records = {}
    for m in pattern.finditer(text):
        serial, date, cancel, block, floor, unit, price = m.groups()
        row = {
            'serial': int(serial), 'date': date,
            'cancelled': cancel if cancel not in (None, '-') else None,
            'block': block.upper(), 'floor': floor,
            'unit': unit.zfill(2), 'price': float(price.replace(',', ''))
        }
        if serial in records and records[serial] != row:
            raise ValueError(f'{path.name}: conflicting serial {serial}')
        records[serial] = row
    return sorted(records.values(), key=lambda x: x['serial'])


def verified_path(key, pdf):
    path = (ROOT / pdf['text_path']).resolve()
    if path.parent != (DOWNLOADS / key).resolve() or path.suffix != '.txt':
        raise ValueError('Unexpected source path: ' + str(path))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != pdf.get('text_sha256'):
        raise ValueError('Text hash mismatch: ' + path.name)
    return path


def business_identity(r):
    # Serial is a register row number, not a flat or agreement identifier.
    # Keep exact agreement date, block, floor, flat and amount (decimal).
    return (r['date'], r['block'], str(r['floor']),
            str(r['unit']).zfill(2), Decimal(str(r['price'])))


def transaction_identity(r):
    return (r['serial'], *business_identity(r))


def cancellation(r):
    return r.get('cancelled') or None


def emit_row(label, row):
    print(label, json.dumps(row, ensure_ascii=False, sort_keys=True), flush=True)


def verify_transaction_history(name, old_rows, new_rows):
    """Permit serial-only renumbering; preserve all old business rows and cancellations.
    A newly populated cancellation date is permitted. Missing or changed dates,
    prices, flats, row multiplicities, and existing cancellation dates fail closed.
    This is a continuity check, not a substitute for the independent PDF audit.
    """
    old_groups = defaultdict(list)
    new_groups = defaultdict(list)
    for row in old_rows:
        old_groups[business_identity(row)].append(row)
    for row in new_rows:
        new_groups[business_identity(row)].append(row)

    old_ids = Counter(transaction_identity(r) for r in old_rows)
    new_ids = Counter(transaction_identity(r) for r in new_rows)
    missing_serial = old_ids - new_ids
    issues = []
    for key, old in old_groups.items():
        new = new_groups.get(key, [])
        if len(new) < len(old):
            issues.append((key, 'missing business rows', len(old) - len(new)))
        old_cancel = Counter(cancellation(r) for r in old if cancellation(r))
        new_cancel = Counter(cancellation(r) for r in new if cancellation(r))
        if old_cancel - new_cancel:
            issues.append((key, 'existing cancellation date missing/changed', dict(old_cancel - new_cancel)))
        # If identical agreement fields occur more than once, pairing a changed
        # serial or cancellation to a specific agreement may be ambiguous.
        if len(old) > 1 or len(new) > 1:
            exact_old = Counter((r['serial'], cancellation(r)) for r in old)
            exact_new = Counter((r['serial'], cancellation(r)) for r in new)
            if exact_old - exact_new:
                issues.append((key, 'ambiguous duplicate agreement identity', None))
        # A prior cancellation must also remain unchanged on an unchanged serial
        # when a group is not being renumbered.
        if len(old) == 1 and len(new) == 1:
            if cancellation(old[0]) and cancellation(old[0]) != cancellation(new[0]):
                issues.append((key, 'cancellation regression', None))

    if missing_serial or issues:
        print(f'{name}: previous exact identities missing/changed: {sum(missing_serial.values())}', flush=True)
        print(f'{name}: old rows={len(old_rows)}; new rows={len(new_rows)}; substantive issues={len(issues)}', flush=True)
        new_by_serial = defaultdict(list)
        new_by_flat = defaultdict(list)
        for row in new_rows:
            new_by_serial[row['serial']].append(row)
            new_by_flat[(row['block'], str(row['floor']), str(row['unit']).zfill(2))].append(row)
        for old in old_rows:
            if transaction_identity(old) not in missing_serial:
                continue
            emit_row('OLD', old)
            for row in new_groups.get(business_identity(old), []):
                emit_row('NEW SAME AGREEMENT FIELDS', row)
            if not new_groups.get(business_identity(old)):
                for row in new_by_serial.get(old['serial'], []):
                    emit_row('NEW SAME SERIAL', row)
                for row in new_by_flat.get((old['block'], str(old['floor']), str(old['unit']).zfill(2)), []):
                    emit_row('NEW SAME FLAT', row)
        for key, reason, detail in issues:
            print(f'BLOCKING DIFFERENCE: {reason}; identity={key}; detail={detail}', flush=True)
            for row in old_groups[key]:
                emit_row('BLOCKED OLD', row)
            for row in new_groups.get(key, []):
                emit_row('BLOCKED NEW', row)

    if issues:
        raise RuntimeError(f'{name}: substantive or ambiguous transaction history differences; review official PDF and parser before publishing')
    if missing_serial:
        print(f'{name}: serial-only identity changes accepted by continuity check; all previous agreement fields and cancellation dates retained. Independent audit still required.', flush=True)
    return sum(missing_serial.values())


# Explicit, source-reviewed correction: Wui Hei Court register, 2026-12-11 19:00 HKT.
# The supplied 73-page PDF contains serials 1..857; A/2/06 is absent.
# PDF SHA256: 091037ecac966e1000ec4446bc51682aabd357b1273647b6826db346bdcdccc8
# Only the exact reviewed normalized snapshot is eligible. Do not generalize
# this exception to other removed rows, dates, projects or source versions.
REVIEWED_WUIHEI_ROWS_SHA256 = 'cfb71cf4b0f7fade3a1b1e1b9076e9566cd503ae7caae4350516896bac17f8a5'
REVIEWED_WUIHEI_REMOVAL = {
    'serial': 841, 'date': '11-12-2026', 'cancelled': None,
    'block': 'A', 'floor': '2', 'unit': '06', 'price': 1856900.0
}


# Explicit, source-reviewed correction in Yu Fung Court's official
# register dated 2026-12-16 15:00 HKT. The previous 14 Dec register
# listed D/2/03 at HK$2,082,400 with agreement date 14 Dec (serial 1585).
# The 16 Dec register lists the same flat and price with date 15 Dec
# (serial 1649), no cancellation date; previous agreement row is absent.
# No reason is stated. This is not proof of cancellation or a second sale.
# Only this exact old/new business identity is eligible, after the reviewed
# source date, with a unique row for this flat in both snapshots.
# Future serial renumbering is harmless; all other changes still fail closed.
REVIEWED_YUFUNG_DATE_OLD = {
    'serial': 1585, 'date': '14-12-2026', 'cancelled': None,
    'block': 'D', 'floor': '2', 'unit': '03', 'price': 2082400.0
}
REVIEWED_YUFUNG_DATE_NEW = {
    'serial': 1649, 'date': '15-12-2026', 'cancelled': None,
    'block': 'D', 'floor': '2', 'unit': '03', 'price': 2082400.0
}
REVIEWED_YUFUNG_DATE_MIN = '2026-12-16T15:00+08:00'
REVIEWED_YUFUNG_DATE_WARNING = (
    '官方成交冊修訂：裕豐苑 D座2樓03室（港幣2,082,400元）'
    '原買賣協議日期2026-12-14，2026-12-16 15:00版改列為2026-12-15；'
    '原因未載明，非已證實撤銷或額外新增另一宗成交。'
)


# Second review, 2026-12-19: exact D/5/13 change in the official register
# printed 2026-12-18 17:00 HKT, PDF SHA256:
# 07606ee6689bbcafe39c7146529e412a5d539fffff2a7290f482a0e8b04a1446
# Retain strict history continuity for every other row.
REVIEWED_YUFUNG_D513_OLD = {
    'serial': 1714, 'date': '16-12-2026', 'cancelled': None,
    'block': 'D', 'floor': '5', 'unit': '13', 'price': 1796100.0
}
REVIEWED_YUFUNG_D513_NEW = {
    'serial': 1854, 'date': '17-12-2026', 'cancelled': None,
    'block': 'D', 'floor': '5', 'unit': '13', 'price': 1796100.0
}
REVIEWED_YUFUNG_D513_MIN = '2026-12-18T17:00+08:00'
REVIEWED_YUFUNG_D513_WARNING = (
    '官方成交冊修訂：裕豐苑 D座5樓13室（港幣1,796,100元）'
    '原買賣協議日期2026-12-16，2026-12-18 17:00版改列為2026-12-17；'
    '原因未載明，非已證實撤銷或額外新增另一宗成交。'
)


def apply_reviewed_yufung_date_correction(old_rows, new_rows, updated):
    try:
        current = datetime.fromisoformat(updated)
        if current.tzinfo is None:
            return old_rows, None
    except (TypeError, ValueError):
        return old_rows, None

    # Each exception must be manually reviewed against the original PDF.
    # Serial renumbering in a later register is harmless; the old row is exact.
    reviewed = (
        (REVIEWED_YUFUNG_DATE_OLD, REVIEWED_YUFUNG_DATE_NEW,
         REVIEWED_YUFUNG_DATE_MIN, REVIEWED_YUFUNG_DATE_WARNING),
        (REVIEWED_YUFUNG_D513_OLD, REVIEWED_YUFUNG_D513_NEW,
         REVIEWED_YUFUNG_D513_MIN, REVIEWED_YUFUNG_D513_WARNING),
    )
    kept = list(old_rows)
    warnings = []
    def flat(row):
        return (row['block'], str(row['floor']), str(row['unit']).zfill(2))

    for old_expected, new_expected, minimum, warning in reviewed:
        if current < datetime.fromisoformat(minimum):
            continue
        target_flat = flat(old_expected)
        old_flat = [r for r in kept if flat(r) == target_flat]
        new_flat = [r for r in new_rows if flat(r) == target_flat]
        if len(old_flat) != 1 or len(new_flat) != 1:
            continue
        old, new = old_flat[0], new_flat[0]
        if (old != old_expected
                or business_identity(new) != business_identity(new_expected)
                or cancellation(new) is not None):
            continue
        emit_row('REVIEWED OFFICIAL REGISTER DATE CHANGE - OLD', old)
        emit_row('REVIEWED OFFICIAL REGISTER DATE CHANGE - NEW', new)
        print('Reviewed register timestamp:', updated, flush=True)
        kept = [r for r in kept if r is not old]
        warnings.append(warning)
    return kept, '；'.join(warnings) if warnings else None


def apply_reviewed_correction(project, old_rows, new_rows, updated):
    if project == 'YuFung':
        return apply_reviewed_yufung_date_correction(old_rows, new_rows, updated)
    if project != 'WuiHei' or updated != '2026-12-11T19:00+08:00':
        return old_rows, None
    old_match = [r for r in old_rows if business_identity(r) == business_identity(REVIEWED_WUIHEI_REMOVAL)]
    if len(old_match) != 1 or old_match[0] != REVIEWED_WUIHEI_REMOVAL:
        return old_rows, None
    if len(new_rows) != 857 or [r['serial'] for r in new_rows] != list(range(1, 858)):
        return old_rows, None
    if any((r['block'], str(r['floor']), str(r['unit']).zfill(2)) == ('A', '2', '06') for r in new_rows):
        return old_rows, None
    digest = hashlib.sha256(json.dumps(new_rows, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')).hexdigest()
    if digest != REVIEWED_WUIHEI_ROWS_SHA256:
        return old_rows, None
    emit_row('REVIEWED OFFICIAL REGISTER REMOVAL (not a cancellation)', old_match[0])
    print('Reviewed register timestamp:', updated, 'normalized rows SHA256:', digest, flush=True)
    return ([r for r in old_rows if r is not old_match[0]],
            '官方成交冊修訂：2026-12-11 19:00 版本未再列出匯熙苑 A座2樓06室原成交（原編號841）；原因未載明，非已證實撤銷。')


def main():
    DATA.mkdir(exist_ok=True)
    index = json.loads((DATA / 'index.json').read_text(encoding='utf-8'))
    if index.get('success') is not True:
        raise RuntimeError('Download stage not verified')
    manifest = {p['key']: p for p in index['projects']}
    if set(manifest) != set(PROJECTS) or len(index['projects']) != len(PROJECTS):
        raise RuntimeError('Incomplete project manifest')
    target = DATA / 'dashboard.json'
    previous = json.loads(target.read_text(encoding='utf-8')) if target.exists() else {}
    old_projects = {p['id']: p for p in previous.get('projects', [])}
    signature = sorted((p['key'], f['url'], f['kind'], f['sha256'], f.get('text_sha256'))
                       for p in index['projects'] for f in p['pdfs'])
    source_hash = hashlib.sha256(json.dumps(signature, ensure_ascii=False).encode('utf-8')).hexdigest()
    output = {'generated_at': datetime.now(HK).isoformat(), 'validation_version': 1,
              'source_manifest_sha256': source_hash, 'projects': []}
    for key, name in PROJECTS.items():
        blocks, transactions, warnings, transaction_times = [], [], [], []
        if manifest[key].get('success') is not True:
            raise RuntimeError(f'{name}: failed download')
        for pdf in manifest[key]['pdfs']:
            if pdf['kind'] not in ('status_text', 'transactions'):
                continue
            path = verified_path(key, pdf)
            if pdf['kind'] == 'status_text':
                b = parse_status(path)
                blocks.append(b)
                print(name, 'Block:', b['block'], 'Official:', b['remaining'],
                      'Available:', b['available_count'], 'Verified:', b['verified'])
                if not b['verified']:
                    raise RuntimeError(f'{name} {path.name}: official={b["remaining"]}, parsed={b["available_count"]}, overlap={b["overlap_count"]}')
            else:
                if not re.fullmatch(r'transactions-.*\.txt', path.name, re.I):
                    raise RuntimeError('Unexpected transaction filename: ' + path.name)
                transactions.extend(parse_transactions(path))
                transaction_times.append(parse_transaction_updated(path))
        expected = {chr(65 + i) for i in range(EXPECTED_BLOCKS[key])}
        if len(blocks) != len(expected) or {b['block'] for b in blocks} != expected:
            raise RuntimeError(f'{name}: missing or duplicate blocks')
        blocks.sort(key=lambda b: b['block'])
        if not transactions:
            raise RuntimeError(f'{name}: no transaction rows parsed; review source PDF before publishing')
        unique = {json.dumps(r, sort_keys=True): r for r in transactions}
        transactions = sorted(unique.values(), key=lambda r: (r['serial'], r['date'], r['block'], r['floor'], r['unit']))
        old_rows = old_projects.get(key, {}).get('transactions', [])
        remaining = sum(b['remaining'] for b in blocks)
        tx_updated = None
        if transaction_times and None not in transaction_times and len(set(transaction_times)) == 1:
            tx_updated = transaction_times[0]
        continuity_rows, correction_warning = apply_reviewed_correction(key, old_rows, transactions, tx_updated)
        verify_transaction_history(name, continuity_rows, transactions)
        if correction_warning:
            warnings.append(correction_warning)
        if tx_updated is None:
            warnings.append('未能確認成交紀錄冊官方更新日期')
        output['projects'].append({
            'id': key, 'name': name, 'remaining': remaining, 'verified': True,
            'blocks': blocks, 'transactions': transactions, 'transaction_count': len(transactions),
            'transactions_verified': False, 'transactions_updated': tx_updated, 'warnings': warnings
        })
        print(name, 'Remaining:', remaining, 'Transactions parsed:', len(transactions))
        print(name, 'Official transaction update:', tx_updated or 'UNKNOWN')
        for b in blocks:
            print(name, 'Block:', b['block'], 'Official sales status update:', b['updated'])
    def content(d):
        return {k: v for k, v in d.items() if k != 'generated_at'}
    if content(previous) == content(output):
        print('Dashboard unchanged; preserve previous generated_at')
        return
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(target)
    print('Dashboard data saved:', target)


if __name__ == '__main__':
    main()
