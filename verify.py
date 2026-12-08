"""Independent PDF-to-dashboard audit; never modifies sales or transaction data."""
import hashlib
import json
import re
import os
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

def clean(value):
    import unicodedata
    return ' '.join(unicodedata.normalize('NFKC', str(value or '')).split())

def parse_cells(cells):
    # A, B, C, D (block/floor/unit), E, F, G. Only A-E are compared.
    serial, date, cancel, label, floor, unit, price = map(clean, cells[:7])
    label = re.sub(r'\s+', '', label).upper()
    m = re.fullmatch(r'([A-D])åº§(?:/)?BLOCK\1|BLOCK([A-D])|([A-D])åº§', label)
    if not m: raise ValueError('unrecognised block cell: '+label)
    block = next(x for x in m.groups() if x)
    if cancel in ('','-','â','â'): cancel=None
    if not serial.isdigit() or not floor.isdigit() or not unit.isdigit() or not AMOUNT.fullmatch(price):
        raise ValueError('invalid numeric cell')
    return canonical(dict(serial=serial,date=date,cancelled=cancel,block=block,floor=floor,unit=unit,price=price.replace(',','')))

def parse_line(line):
    line=clean(line)
    m=re.match(r'^(\d+)\s+(\d{2}-\d{2}-\d{4})\s+(?:(\d{2}-\d{2}-\d{4}|[-ââ])\s+)?(?:([A-D])\s*åº§\s*)?BLOCK\s*([A-D])\s+(\d+)\s+(\d+)\s+((?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})(?=\s|$)',line,re.I)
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
            text='\n'.join(pages)
            import unicodedata
            text=unicodedata.normalize('NFKC',text)
            text=re.sub(r'(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])','',text)
            # Split Chinese state headers independently of the original regex. If the second
            # engine does not preserve the text layout, fail visibly, never guess the state.
            heads=list(re.finditer(r'ä»¥ä¸çº\s*(æªå®|å·²é¸|å·²å®)\s*å®ä½\s*[:ï¼]',text))
            found={x:Counter() for x in ('æªå®','å·²é¸','å·²å®')}
            if not heads: raise ValueError('no independent status sections '+filename+'; sample='+text[:400])
            for i,h in enumerate(heads):
                section=text[h.end():heads[i+1].start() if i+1<len(heads) else len(text)]
                # English duplicate lists and page headers are not Chinese unit entries.
                # Chinese entries are unambiguous; do not truncate at interleaved English headings.
                for m in re.finditer(r'(\d+)\s*æ¨\s*å®ä½\s*(\d+)',section): found[h[1]][f'{block}/{int(m[1])}/{int(m[2]):02d}']+=1
            count_values={int(x.replace(',','')) for x in re.findall(r'å©é¤å®ä½æ¸ç®\s*[:ï¼]\s*([\d,]+)',text)}
            if count_values!={b['remaining']}: issues.append({'block':block,'reason':'official remaining count mismatch','pdf_counts':sorted(count_values),'dashboard':b['remaining']})
            stamp=re.search(r'æå¾æ´æ°æ¥æ\s*[:ï¼]\s*([^\n]+)',text)
            if not stamp or not b.get('updated') or ''.join(stamp[1].split())!=''.join(b['updated'].split()): issues.append({'block':block,'reason':'official update date not matched'})
            for state,field,count_field in [('æªå®','units','available_count'),('å·²é¸','selected_units','selected_count'),('å·²å®','sold_units','sold_count')]:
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

def main():
    dashboard=json.loads((DATA/'dashboard.json').read_text(encoding='utf-8')); manifest=json.loads((DATA/'index.json').read_text(encoding='utf-8'))
    if manifest.get('success') is not True: raise RuntimeError('download manifest not successful')
    sig=sorted((p['key'],f['url'],f['kind'],f['sha256'],f.get('text_sha256')) for p in manifest['projects'] for f in p['pdfs'])
    signature=hashlib.sha256(json.dumps(sig,ensure_ascii=False).encode('utf-8')).hexdigest()
    if signature!=dashboard.get('source_manifest_sha256'): raise RuntimeError('dashboard and source manifest do not match')
    a={p['id']:p for p in dashboard['projects']}; b={p['key']:p for p in manifest['projects']}
    if set(a)!=set(PROJECTS) or set(b)!=set(PROJECTS) or len(dashboard['projects'])!=5 or len(manifest['projects'])!=5: raise RuntimeError('project set mismatch')
    prices=json.loads((DATA/'price_master.json').read_text(encoding='utf-8'))['projects']
    master={p['id']:p for p in json.loads((DATA/'unit_master_v2.json').read_text(encoding='utf-8'))['projects'] if 'id' in p}
    report={'audit_version':1,'source_manifest_sha256':signature,'dashboard_generated_at':dashboard['generated_at'],'dashboard_sha256':sha(DATA/'dashboard.json'), 'projects':[compare(k,a[k],b[k],prices.get(k)) for k in PROJECTS]}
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
