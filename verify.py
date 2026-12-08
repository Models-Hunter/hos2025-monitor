"""Independent PDF-to-dashboard audit; never modifies sales or transaction data."""
import hashlib
import json
import re
import os
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse
import pdfplumber
import requests
from io import BytesIO

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
PROJECTS = ('KaiYeung','WuiHei','YingFai','LongFung','YuFung')
AUDITOR_BUILD = '2.4.3-ascii-20261208-3'
DATE = re.compile(r'\d{2}-\d{2}-\d{4}')
AMOUNT = re.compile(r'(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}')

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def day(value):
    if not isinstance(value,str) or not DATE.fullmatch(value):
        raise ValueError('invalid date')
    return datetime.strptime(value,'%d-%m-%Y').date()

def canonical(row):
    date = day(row['date'])
    cancel = row['cancelled']
    if cancel is not None and day(cancel) < date:
        raise ValueError('cancellation precedes agreement')
    serial = int(row['serial']); floor = int(row['floor']); unit = int(row['unit'])
    block = str(row['block']).upper()
    price = Decimal(str(row['price']))
    if serial<=0 or floor<0 or unit<=0 or not re.fullmatch('[A-Z]',block) or not price.is_finite() or price<=0 or price!=price.quantize(Decimal('.01')):
        raise ValueError('invalid transaction fields')
    return (serial,row['date'],cancel,block,floor,unit,format(price,'.2f'))

def normalize_pdf_text(value):
    text = unicodedata.normalize('NFKC', str(value if value is not None else ''))
    # PDF text may carry invisible directional/format marks or variation selectors.
    text = ''.join(ch for ch in text if unicodedata.category(ch) != 'Cf'
                   and not (0xFE00 <= ord(ch) <= 0xFE0F or 0xE0100 <= ord(ch) <= 0xE01EF))
    return text.translate(str.maketrans({'\u7232':'\u70ba','\u4e3a':'\u70ba','\u5355':'\u55ae','\u9009':'\u9078','\u697c':'\u6a13','\u4f59':'\u9918','\u6570':'\u6578','\u65f6':'\u6642','\u540e':'\u5f8c'}))

def clean(value):
    return ' '.join(normalize_pdf_text(value).split())

def block_code(value):
    label = re.sub(r'\s+', '', normalize_pdf_text(value)).upper()
    # Read the English and Chinese block labels separately, avoiding a backreference.
    bilingual = re.fullmatch(r'([A-D])(?:[\u3400-\u9fff])?[/\uff0f]?BLOCK([A-D])', label)
    if bilingual:
        if bilingual.group(1) != bilingual.group(2):
            raise ValueError('conflicting bilingual block labels: '+label)
        return bilingual.group(2)
    english = re.fullmatch(r'BLOCK([A-D])', label)
    if english: return english.group(1)
    chinese = re.fullmatch(r'([A-D])[\u5ea7\u5750]', label)
    if chinese: return chinese.group(1)
    raise ValueError('unrecognised block cell: '+repr(label)+' codepoints='+','.join(f'U+{ord(c):04X}' for c in label))

def parse_cells(cells):
    # A, B, C, D (block/floor/unit), E, F, G. Only A-E are compared.
    serial, date, cancel, label, floor, unit, price = map(clean, cells[:7])
    block = block_code(label)
    if cancel in ('','-','\u2013','\u2014'): cancel=None
    if not serial.isdigit() or not floor.isdigit() or not unit.isdigit() or not AMOUNT.fullmatch(price):
        raise ValueError('invalid numeric cell')
    return canonical(dict(serial=serial,date=date,cancelled=cancel,block=block,floor=floor,unit=unit,price=price.replace(',','')))

def parse_line(line):
    line=clean(line)
    m=re.match(r'^(\d+)\s+(\d{2}-\d{2}-\d{4})\s+(?:(\d{2}-\d{2}-\d{4}|[-\u2013\u2014])\s+)?(?:([A-D])\s*[\u3400-\u9fff]\s*)?BLOCK\s*([A-D])\s+(\d+)\s+(\d+)\s+((?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})(?=\s|$)',line,re.I)
    if not m: raise ValueError('unrecognised transaction line')
    serial,date,cancel,zh,block,floor,unit,price=m.groups()
    if zh and zh.upper()!=block.upper(): raise ValueError('inconsistent block')
    return parse_cells([serial,date,cancel,'BLOCK '+block,floor,unit,price])

def scan_pdf(path):
    rows=[]; issues=[]; candidates=0
    with pdfplumber.open(path) as pdf:
        if not pdf.pages: raise ValueError('empty PDF')
        for n,page in enumerate(pdf.pages,1):
            text=page.extract_text(x_tolerance=2,y_tolerance=3) or ''
            table_rows=[]
            for table in page.extract_tables():
                for cells in table:
                    if cells and clean(cells[0]).isdigit(): table_rows.append(cells)
            if table_rows:
                for cells in table_rows:
                    candidates+=1
                    try:
                        if len(cells)<7: raise ValueError('fewer than seven table columns')
                        rows.append((parse_cells(cells),n))
                    except Exception as exc: issues.append({'page':n,'reason':str(exc),'cells':cells})
                continue
            if not text.strip(): issues.append({'page':n,'reason':'no extractable text'})
            # Fallback for pages without detectable grid: assemble bilingual lines.
            groups=[]; current=None
            for line in text.splitlines():
                line=clean(line)
                if re.match(r'^\d+\s+\d{2}-\d{2}-\d{4}',line):
                    if current is not None: groups.append(current)
                    current=line
                elif current is not None: current+=' '+line
            if current is not None: groups.append(current)
            if not groups and re.search(r'\bBLOCK\s*[A-D]\b',text,re.I):
                issues.append({'page':n,'reason':'block labels but no identifiable transaction rows','sample':text[:350]})
            for line in groups:
                candidates+=1
                try: rows.append((parse_line(line),n))
                except Exception as exc: issues.append({'page':n,'reason':str(exc),'line':line[:350]})
        pages=len(pdf.pages)
    return rows,issues,candidates,pages

def row_dict(r):
    return dict(zip(('serial','date','cancelled','block','floor','unit','price'),r))

def compare(key,p,manifest,price_project):
    report={'id':key,'status':'not_verified','dashboard_count':len(p.get('transactions',[])), 'matched_count':0,'issues':[]}
    try:
        expected=f'transactions-{key.lower()}.pdf'
        refs=[f for f in manifest['pdfs'] if f['kind']=='transactions']
        if len(refs)!=1: raise ValueError('expected exactly one transaction register')
        f=refs[0]; url=urlparse(f['url']); path=(ROOT/f['path']).resolve()
        if url.scheme!='https' or not (url.hostname=='housingauthority.gov.hk' or (url.hostname or '').endswith('.housingauthority.gov.hk')) or url.path.lower()!=f'/hos/common/pdf/transactions/{expected}': raise ValueError('unexpected official register URL')
        if path.parent!=(ROOT/'downloads'/key).resolve() or path.name.lower()!=expected or sha(path)!=f['sha256']: raise ValueError('PDF path/hash mismatch')
        rows,issues,candidates,pages=scan_pdf(path)
        a=Counter(r for r,n in rows); b=Counter(); page_map=defaultdict(list)
        for r,n in rows: page_map[r].append(n)
        for row in p['transactions']:
            try: b[canonical(row)]+=1
            except Exception as exc: issues.append({'reason':'invalid dashboard row: '+str(exc),'serial':row.get('serial')})
        missing=a-b; extra=b-a; matched=sum((a&b).values())
        duplicate_serials=[s for s,c in Counter(r[0] for r,n in rows).items() if c>1]
        serials={r[0] for r,n in rows}; gaps=[]
        if serials and max(serials)<=100000: gaps=sorted(set(range(1,max(serials)+1))-serials)
        elif serials: issues.append({'reason':'serial range too large to check'})
        if duplicate_serials: issues.append({'reason':'duplicate PDF serials','serials':duplicate_serials})
        if gaps: issues.append({'reason':'serial gaps (review original register)','serials':gaps})
        if p.get('transaction_count')!=len(p['transactions']): issues.append({'reason':'dashboard declared count mismatch'})
        if not rows: issues.append({'reason':'no independently parsed rows'})
        if pages!=f.get('pages'): issues.append({'reason':'page count mismatch'})
        units=price_project.get('units',{}) if price_project else {}
        scope_valid=bool(units) and len(units)==price_project.get('count')
        scope=[(r,f'{r[3]}/{r[4]}/{r[5]:02d}') for r,n in rows]
        ordinary=sum(k in units for r,k in scope) if scope_valid else None
        report.update(pdf_count=len(rows),candidate_count=candidates,pages=pages,matched_count=matched,
                      active_count=sum(r[2] is None for r,n in rows),cancelled_count=sum(r[2] is not None for r,n in rows),
                      normal_price_list_count=ordinary,outside_normal_price_list_count=len(rows)-ordinary if ordinary is not None else None,
                      price_differences=[{**row_dict(r),'list_price':units[k][0]} for r,k in scope if scope_valid and k in units and Decimal(r[6])!=Decimal(str(units[k][0]))],
                      missing_from_dashboard=[{**row_dict(r),'count':c,'pages':page_map[r]} for r,c in missing.items()],
                      extra_in_dashboard=[{**row_dict(r),'count':c} for r,c in extra.items()],issues=issues,pdf_sha256=f['sha256'])
        report['status']='matched' if rows and not issues and not missing and not extra and len(rows)==candidates==len(p['transactions']) else 'difference'
    except Exception as exc:
        report['issues'].append({'reason':str(exc)})
    return report


EXPECTED_COUNTS = {'KaiYeung':1090,'WuiHei':820,'YingFai':1408,'LongFung':1730,'YuFung':1878}
SLUGS = {'KaiYeung':'kai-yeung','WuiHei':'wui-hei','YingFai':'ying-fai','LongFung':'long-fung','YuFung':'yu-fung'}
BLOCKS = {'KaiYeung':2,'WuiHei':2,'YingFai':2,'LongFung':4,'YuFung':4}

def extract_status_sections(text, block):
    text = normalize_pdf_text(text)
    # The official text may merge headings with preceding/following lines. Recognise
    # the state label itself, rather than requiring the exact phrase "\u4ee5\u4e0b\u70ba".
    heads = list(re.finditer(r'(\u672a\s*\u552e|\u5df2\s*\u9078|\u5df2\s*\u552e)\s*\u55ae\s*\u4f4d\s*:', text))
    found = {state: Counter() for state in ('\u672a\u552e','\u5df2\u9078','\u5df2\u552e')}
    if not heads:
        raise ValueError('no independent status sections; sample='+repr(text[:500])+
                         '; codepoints='+','.join(f'U+{ord(c):04X}' for c in text[:250]))
    for i, h in enumerate(heads):
        state = re.sub(r'\s+', '', h.group(1))
        section = text[h.end():heads[i+1].start() if i+1<len(heads) else len(text)]
        for m in re.finditer(r'(\d+)\s*\u6a13\s*\u55ae\s*\u4f4d\s*(\d+)', section):
            found[state][f'{block}/{int(m[1])}/{int(m[2]):02d}'] += 1
    return found


def status_timestamp(text):
    # Match the actual timestamp only, not the estate name/address on the same line.
    m = re.search(r'(\d{4})\s*\u5e74\s*(\d{1,2})\s*\u6708\s*(\d{1,2})\s*\u65e5\s*(\d{1,2})\s*\u6642\s*(\d{1,2})\s*\u5206', normalize_pdf_text(text))
    if not m: return None
    return datetime(*map(int,m.groups())).isoformat(timespec='minutes')


def status_audit(key, project, manifest, price_project, master_project):
    result={'status':'not_verified','matched_units':0,'inventory_count':0,'price_area_matched':0,'issues':[]}
    issues=result['issues']; inventory=set()
    try:
        units=price_project['units']; expected=set(units)
        # Independently compare the two existing master datasets, not a fresh floor-plan audit.
        for k,values in units.items():
            block,floor,unit=k.split('/'); d=master_project.get('blocks',{}).get(block,{}).get('units',{}).get(unit,{})
            areas={int(r['area_sqft']) for r in d.get('area_ranges',[]) if int(r['floor_min'])<=int(floor)<=int(r['floor_max'])}
            if areas=={values[2]} and values[0]>0 and values[1]>0: result['price_area_matched']+=1
        result['master_crosscheck_status']='matched' if result['price_area_matched']==len(expected) else 'difference'
    except Exception as exc:
        result['master_crosscheck_status']='not_verified'
        result['master_crosscheck_error']=str(exc)
    try:
        units=price_project['units']; expected=set(units)
        if len(expected)!=EXPECTED_COUNTS[key]: raise ValueError('ordinary price inventory count mismatch')
        blocks=project['blocks']; expected_blocks={chr(65+i) for i in range(BLOCKS[key])}
        if len(blocks)!=len(expected_blocks) or {b['block'] for b in blocks}!=expected_blocks: raise ValueError('dashboard block set mismatch')
        refs=[f for f in manifest['pdfs'] if f['kind']=='status_text']
        if len(refs)!=len(blocks): raise ValueError('status PDF count mismatch')
        for b in blocks:
            block=b['block']; filename=f'status-{SLUGS[key]}-{block.lower()}-text.pdf'
            matches=[f for f in refs if f['filename'].lower()==filename]
            if len(matches)!=1: raise ValueError('missing or duplicate '+filename)
            f=matches[0]; u=urlparse(f['url']); path=(ROOT/f['path']).resolve()
            if u.scheme!='https' or not (u.hostname=='housingauthority.gov.hk' or (u.hostname or '').endswith('.housingauthority.gov.hk')) or u.path.lower()!=f'/mini-site/hos2025/common/pdf/status/{filename}': raise ValueError('wrong status source '+filename)
            if path.parent!=(ROOT/'downloads'/key).resolve() or path.name.lower()!=filename or sha(path)!=f['sha256']: raise ValueError('status PDF path/hash mismatch '+filename)
            with pdfplumber.open(path) as doc:
                pages=[x.extract_text(x_tolerance=2,y_tolerance=3) or '' for x in doc.pages]
            if len(pages)!=f.get('pages') or not all(x.strip() for x in pages): raise ValueError('status page extraction incomplete '+filename)
            text=normalize_pdf_text('\n'.join(pages))
            found=extract_status_sections(text,block)
            count_values={int(x.replace(',','')) for x in re.findall(r'\u5269\s*\u9918\s*\u55ae\s*\u4f4d\s*\u6578\s*\u76ee\s*:\s*([\d,]+)',text)}
            if count_values!={b['remaining']}: issues.append({'block':block,'reason':'official remaining count mismatch','pdf_counts':sorted(count_values),'dashboard':b['remaining']})
            pdf_stamp=status_timestamp(text)
            dashboard_stamp=status_timestamp(b.get('updated') or '')
            if pdf_stamp is None or dashboard_stamp is None or pdf_stamp!=dashboard_stamp:
                issues.append({'block':block,'reason':'official update date not matched','pdf':pdf_stamp,'dashboard':dashboard_stamp,'dashboard_raw':b.get('updated')})
            for state,field,count_field in [('\u672a\u552e','units','available_count'),('\u5df2\u9078','selected_units','selected_count'),('\u5df2\u552e','sold_units','sold_count')]:
                pdf=found[state]; db=Counter(f'{block}/{int(x["floor"])}/{int(x["unit"]):02d}' for x in b[field]); missing=pdf-db; extra=db-pdf
                if missing or extra or any(v!=1 for v in pdf.values()) or b.get(count_field)!=sum(db.values()): issues.append({'block':block,'state':state,'reason':'unit status mismatch','missing':list(missing.elements()),'extra':list(extra.elements())})
                result['matched_units']+=sum((pdf&db).values())
                if inventory.intersection(pdf): issues.append({'block':block,'reason':'duplicate unit across states'})
                inventory.update(pdf)
        result['inventory_count']=len(inventory)
        if inventory!=expected: issues.append({'reason':'normal inventory mismatch','missing':sorted(expected-inventory),'extra':sorted(inventory-expected)})
        if project.get('remaining')!=sum(b['remaining'] for b in blocks): issues.append({'reason':'project remaining total mismatch'})
        result['status']='matched' if not issues and result['matched_units']==len(expected) else 'difference'
    except Exception as exc: issues.append({'reason':str(exc)})
    return result

PRICE_ROW = re.compile(r'^\s*(\d+)\s+(\d+)\s+\d+(?:\.\d+)?\s+\(([\d,]+)\)\s+([\d,]+)\s+[\d,]+\s+\(([\d,]+)\)(?:\s|$)')
def price_pdf_audit(key, project, blob=None):
    out={'status':'not_verified','matched_units':0,'expected_units':EXPECTED_COUNTS[key],'issues':[]}
    try:
        url=project['source']; expected=f'/mini-site/hos2025/common/pdf/price-list-{key.lower()}.pdf'
        def valid(url):
            u=urlparse(url); return u.scheme=='https' and (u.hostname=='housingauthority.gov.hk' or (u.hostname or '').endswith('.housingauthority.gov.hk')) and u.path.lower()==expected
        if not valid(url): raise ValueError('unexpected price source')
        if blob is None:
            r=requests.get(url,timeout=(15,60),headers={'User-Agent':'Mozilla/5.0 HOS2025-Monitor/2.4.3'}); r.raise_for_status()
            if not valid(r.url): raise ValueError('unexpected price redirect')
            blob=r.content
        if not blob.startswith(b'%PDF-'): raise ValueError('not a PDF')
        out['pdf_sha256']=hashlib.sha256(blob).hexdigest()
        units=project['units']; by_page=defaultdict(Counter); page_blocks=defaultdict(set)
        if len(units)!=EXPECTED_COUNTS[key]: raise ValueError('price master count mismatch')
        for k,r in units.items():
            block,floor,unit=k.split('/'); by_page[int(r[3])][(int(floor),int(unit),int(r[0]),int(r[1]),int(r[2]))]+=1; page_blocks[int(r[3])].add(block)
        with pdfplumber.open(BytesIO(blob)) as pdf:
            for n,page in enumerate(pdf.pages,1):
                lines=(page.extract_text() or '').splitlines(); actual=Counter()
                for line in lines:
                    m=PRICE_ROW.match(line)
                    if m:
                        f,u,a,p,r=(int(x.replace(',','')) for x in m.groups()); actual[(f,u,p,r,a)]+=1
                want=by_page.get(n,Counter())
                if not actual and not want: continue
                blocks={line.strip() for line in lines if re.fullmatch('[A-D]',line.strip())}
                if blocks!=page_blocks.get(n,set()): out['issues'].append({'page':n,'reason':'block label mismatch','pdf':sorted(blocks),'master':sorted(page_blocks.get(n,set()))})
                if actual!=want: out['issues'].append({'page':n,'reason':'price row mismatch','pdf_only':list((actual-want).elements()),'master_only':list((want-actual).elements())})
                out['matched_units']+=sum((actual&want).values())
            if max(by_page,default=0)>len(pdf.pages): out['issues'].append({'reason':'master page outside PDF'})
        out['status']='matched' if not out['issues'] and out['matched_units']==len(units) else 'difference'
    except Exception as exc: out['issues'].append({'reason':str(exc)})
    return out

def regression_self_test():
    # Transcribed from GitHub Actions run #14; does not claim to verify live PDFs.
    cases = [
        (['1','29-09-2026','','A\u5ea7\nBLOCK A','36','3','4,741,100.00','-','-'], 'A', '4741100.00'),
        (['1','30-09-2026','','A\u5ea7\nBlock A','15','13','3,448,500.00','-','-'], 'A', '3448500.00'),
        (['2','13-10-2026','','B\u5ea7\nBLOCK B','36','9','4,140,500.00','-','-'], 'B', '4140500.00'),
        (['2','07-10-2026','','C \u5ea7\nBLOCK C','39','1','3,320,300.00','-','-'], 'C', '3320300.00'),
        (['1','14-10-2026','','D\u5ea7\nBLOCK D','28','6','3,348,600.00','-','-'], 'D', '3348600.00'),
        (['1','29-09-2026','01-10-2026','\uff21\u5ea7\u200b\uff22\uff2c\uff2f\uff23\uff2b \uff21','36','3','4,741,100.00','-','-'], 'A', '4741100.00'),
    ]
    for cells, block, price in cases:
        r = parse_cells(cells)
        if r[3]!=block or r[6]!=price: raise RuntimeError('transaction parser regression')
    try:
        block_code('A\u5ea7BLOCK B')
    except ValueError:
        pass
    else:
        raise RuntimeError('conflicting block labels were accepted')
    sample='\u6700\u5f8c\u66f4\u65b0\u65e5\u671f\uff1a2026\u5e7412\u670808\u65e5 19\u664214\u5206\u5c4b\u82d1\uff1a\u532f\u7199\u82d1 A\u5ea7\u5730\u5740\uff1a\u9326\u7fa9\u8def1\u865f\u5269\u9918\u55ae\u4f4d\u6578\u76ee\uff1a2\n\u4ee5\u4e0b\u70ba\u672a\u552e\u55ae\u4f4d\uff1a\n2\u6a13\u55ae\u4f4d5\u3001\n2\u6a13\u55ae\u4f4d6\u3002\n\u4ee5\u4e0b\u7232\u5df2\u552e\u55ae\u4f4d\uff1a\n2\u6a13\u55ae\u4f4d1\u30012\u6a13\u55ae\u4f4d2'
    actual=extract_status_sections(sample,'A')
    if actual['\u672a\u552e']!=Counter({'A/2/05':1,'A/2/06':1}) or actual['\u5df2\u552e']!=Counter({'A/2/01':1,'A/2/02':1}) or actual['\u5df2\u9078']:
        raise RuntimeError('status parser regression')
    if status_timestamp(sample)!='2026-12-08T19:14': raise RuntimeError('timestamp regression')
    print('AUDITOR BUILD:',AUDITOR_BUILD, '| regression self-test passed',flush=True)


def main():
    regression_self_test()
    dashboard=json.loads((DATA/'dashboard.json').read_text(encoding='utf-8')); manifest=json.loads((DATA/'index.json').read_text(encoding='utf-8'))
    if manifest.get('success') is not True: raise RuntimeError('download manifest not successful')
    sig=sorted((p['key'],f['url'],f['kind'],f['sha256'],f.get('text_sha256')) for p in manifest['projects'] for f in p['pdfs'])
    signature=hashlib.sha256(json.dumps(sig,ensure_ascii=False).encode('utf-8')).hexdigest()
    if signature!=dashboard.get('source_manifest_sha256'): raise RuntimeError('dashboard and source manifest do not match')
    a={p['id']:p for p in dashboard['projects']}; b={p['key']:p for p in manifest['projects']}
    if set(a)!=set(PROJECTS) or set(b)!=set(PROJECTS) or len(dashboard['projects'])!=5 or len(manifest['projects'])!=5: raise RuntimeError('project set mismatch')
    prices=json.loads((DATA/'price_master.json').read_text(encoding='utf-8'))['projects']
    master={p['id']:p for p in json.loads((DATA/'unit_master_v2.json').read_text(encoding='utf-8'))['projects'] if 'id' in p}
    report={'audit_version':1,'auditor_build':AUDITOR_BUILD,'source_manifest_sha256':signature,'dashboard_generated_at':dashboard['generated_at'],'dashboard_sha256':sha(DATA/'dashboard.json'), 'projects':[compare(k,a[k],b[k],prices.get(k)) for k in PROJECTS]}
    for item in report['projects']:
        key=item['id']; item['sales_status_audit']=status_audit(key,a[key],b[key],prices.get(key,{}),master.get(key,{}))
        item['price_pdf_audit']=price_pdf_audit(key,prices.get(key,{}))
    report['price_master_sha256']=sha(DATA/'price_master.json'); report['unit_master_sha256']=sha(DATA/'unit_master_v2.json')
    target=DATA/'transaction_audit.json'; encoded=json.dumps(report,ensure_ascii=False,indent=2)+'\n'
    if not target.exists() or target.read_text(encoding='utf-8')!=encoded:
        temp=target.with_suffix('.tmp'); temp.write_text(encoded,encoding='utf-8'); temp.replace(target)
    lines=['Transaction PDF audit (independent layout extraction; not a legal completion check):']
    for p in report['projects']:
        lines.append(f"{p['id']}: {p['status']} | matched {p['matched_count']}/{p['dashboard_count']} | issues {len(p['issues'])} | unit audit {p['sales_status_audit']['status']} ({p['sales_status_audit']['matched_units']})")
    print('\n'.join(lines))
    for p in report['projects']:
        for label, issues in [('transaction',p['issues']),('status',p['sales_status_audit']['issues'])]:
            for issue in issues[:3]: print(p['id'], label, json.dumps(issue,ensure_ascii=False)[:900])
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as out: out.write('\n\n'+'\n\n'.join(lines)+'\n')
    # A failed row audit is published explicitly; it does not prevent the independent sales-status update.

if __name__=='__main__': main()
