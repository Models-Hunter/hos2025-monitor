/* HOS2025 V2.5.1 — local, read-only official PDF viewer.
   Integration API: window.HOSOfficialPlans.render(host, selection)
   selection: {id, block, floor, unit, unitPage, pages, direction, price, area, layout}
   PDF files stay in browser memory; no upload or public redistribution. */
(() => {
  'use strict';
  const PDFJS = 'https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/legacy/build/';
  const SOURCE = 'https://hos.housingauthority.gov.hk/mini-site/hos2025/common/pdf/Sales-Brochure-';
  const COPYRIGHT = 'https://www.housingauthority.gov.hk/tc/global-elements/copyright-notice/index.html';
  // Coordinates in original PDF points, top-left origin; highlight the actual block label.
  const META = {
    KaiYeung: {name:'啟陽苑', en:'Kai Yeung Court', page:23, count:120, hash:'754dd09aa40f952dc686e31aca98c67ec9da4a9776f379ef8ef62e6f9e881009', labels:{A:[436.7,394.2,475.9,415.4],B:[691.6,403.3,730.9,424.5]}},
    WuiHei: {name:'匯熙苑', en:'Wui Hei Court', page:19, count:124, hash:'1174f48a9eb9c652e156ed59130ff4edca6bb0c66d78fd1d277015328985c31b', labels:{A:[259.8,402.3,317.5,427.7],B:[773.2,311.3,830.9,336.7]}},
    YingFai: {name:'影輝苑', en:'Ying Fai Court', page:23, count:140, hash:'21828094463a2ff0024a75780356eee14e9501c5665e3c4199bf2eac692da754', labels:{A:[627.8,223.7,673.5,252.6],B:[569.3,514.0,614.9,542.9]}},
    LongFung: {name:'朗風苑', en:'Long Fung Court', page:20, count:156, hash:'48fc0fafa4a4a34c665a6121f7f2e4ef8f184c51daf8181981de0e9638ca5d54', labels:{A:[338,266.9,375.7,290.7],B:[597.8,304.1,635.5,327.9],C:[750.1,275.8,788.3,299.6],D:[881.7,355,919.9,378.8]}},
    YuFung: {name:'裕豐苑', en:'Yu Fung Court', page:26, count:180, hash:'f9f2b5dd7e6db06a138277f0d11a0484287d230c78b99d4930f7451c17b5f992', labels:{A:[414.5,234.9,453.5,258.6],B:[625.6,252,663.9,275.7],C:[800.2,266.9,839,290.6],D:[1000.6,408.8,1040.2,432.5]}}
  };
  const docs = new Map();
  const states = new WeakMap();
  let libPromise;
  function library(){
    if(!libPromise) libPromise=import(PDFJS+'pdf.mjs').then(lib=>{
      lib.GlobalWorkerOptions.workerSrc=PDFJS+'pdf.worker.mjs';return lib;
    }).catch(e=>{libPromise=undefined;throw e;});
    return libPromise;
  }
  function el(tag,text,cls){const x=document.createElement(tag);if(text!=null)x.textContent=text;if(cls)x.className=cls;return x;}
  function link(text,href){const a=el('a',text);a.href=href;a.target='_blank';a.rel='noopener noreferrer';return a;}
  function style(){
    if(document.getElementById('hos-official-plan-style'))return;
    const css=el('style');css.id='hos-official-plan-style';css.textContent=`
      .hop-root{display:grid;gap:12px;margin-top:12px;color:#e2e8f0}
      .hop-info,.hop-card{padding:14px;background:#0f172a;border:1px solid #334155;border-radius:12px;min-width:0}
      .hop-info h3,.hop-card h3{font-size:16px;margin:0 0 10px;color:#f1f5f9}
      .hop-meta{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;font-size:14px;margin:8px 0}
      .hop-meta div{background:#1e293b;border-radius:7px;padding:8px;overflow-wrap:anywhere}
      .hop-meta small{display:block;color:#94a3b8;margin-bottom:3px}
      .hop-controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}
      .hop-controls button,.hop-controls a{width:auto;min-height:40px;padding:9px 12px;margin:0;border:1px solid #475569;border-radius:8px;background:#334155;color:#fff;text-decoration:none;font-size:14px}
      .hop-controls a{background:#1e293b;color:#93c5fd}
      .hop-file{display:block;max-width:100%;font-size:14px;margin:8px 0}
      .hop-scroll{max-width:100%;overflow:auto;background:#e2e8f0;border-radius:7px;overscroll-behavior:contain}
      .hop-paper{position:relative;max-width:none;background:white;line-height:0}
      .hop-paper canvas{display:block;width:100%;height:auto}
      .hop-marker{position:absolute;box-sizing:border-box;border:3px solid #d97706;border-radius:4px;box-shadow:0 0 0 2px #fff4c4;pointer-events:none;background:#facc1520}
      .hop-caption{font-size:13px;color:#94a3b8;line-height:1.5;margin:9px 0 0;overflow-wrap:anywhere}
      .hop-alert{color:#fbbf24;font-size:13px;line-height:1.5}
      .hop-ok{color:#4ade80;font-size:13px;line-height:1.5}
    `;document.head.append(css);
  }
  async function digest(buf){const a=await crypto.subtle.digest('SHA-256',buf);return Array.from(new Uint8Array(a),v=>v.toString(16).padStart(2,'0')).join('');}
  const normalize=s=>String(s).replace(/\s+/g,' ').trim().toLowerCase();
  async function pageText(doc,n){const p=await doc.getPage(n);const t=await p.getTextContent();return normalize(t.items.map(x=>x.str||'').join(' '));}
  function floorMatches(t,block,floor){
    // The printed title identifies the block and floor range, not the individual flat.
    const english=new RegExp('block\\s*'+block+'\\s*(\\d+)\\s*/\\s*f(?:\\s*[-–—]\\s*(\\d+)\\s*/\\s*f)?\\s*floor\\s*plan','i');
    const chinese=new RegExp(block+'\\s*座\\s*(\\d+)\\s*樓(?:\\s*至\\s*(\\d+)\\s*樓)?\\s*平面圖','i');
    const m=t.match(english)||t.match(chinese);
    return !!m && floor>=Number(m[1]) && floor<=Number(m[2]||m[1]);
  }
  async function openFile(id,file){
    const meta=META[id];if(!file)throw Error('未選擇 PDF');
    if(file.size>90*1024*1024)throw Error('檔案過大，請使用原版售樓說明書 PDF。');
    const buf=await file.arrayBuffer();const sha=await digest(buf);
    // Only allow position overlays for the five byte-identical, inspected PDF versions.
    if(sha!==meta.hash)throw Error('此 PDF 與已核實的 '+meta.name+' 售樓說明書版本不同。為免錯配圖則，不在頁內顯示；請使用官方 PDF 連結。');
    const lib=await library();const doc=await lib.getDocument({data:new Uint8Array(buf),cMapUrl:'https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/cmaps/',cMapPacked:true,standardFontDataUrl:'https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/standard_fonts/',isEvalSupported:false}).promise;
    if(doc.numPages!==meta.count){await doc.destroy();throw Error('PDF 頁數不符');}
    const t=await pageText(doc,meta.page);
    if(!t.includes('layout plan of the development')&&!t.replace(/\s/g,'').includes('發展項目的布局圖')){await doc.destroy();throw Error('未能核實布局圖標題');}
    return doc;
  }
  function card(root,title){const c=el('section',null,'hop-card');c.append(el('h3',title));root.append(c);return c;}
  function caption(c,t,cls='hop-caption'){const p=el('p',t,cls);c.append(p);return p;}
  async function draw(c,doc,n,labelBox,active){
    const p=await doc.getPage(n);if(!active())return;
    const v=p.getViewport({scale:1});const viewport=p.getViewport({scale:Math.min(2.2,2400/v.width)});
    const sc=el('div',null,'hop-scroll');const paper=el('div',null,'hop-paper');const canvas=el('canvas');canvas.width=Math.ceil(viewport.width);canvas.height=Math.ceil(viewport.height);
    canvas.setAttribute('aria-label','官方 PDF 第 '+n+' 頁');paper.append(canvas);sc.append(paper);c.append(sc);
    const ctx=canvas.getContext('2d',{alpha:false});await p.render({canvasContext:ctx,viewport}).promise;if(!active())return;
    let zoom=100;
    const resize=()=>{paper.style.width=zoom+'%';};resize();
    if(labelBox && p.rotate===0 && Math.abs(v.width-1190.55)<2 && Math.abs(v.height-841.89)<2){
      const [x0,y0,x1,y1]=labelBox;const pad=8;const m=el('div',null,'hop-marker');
      Object.assign(m.style,{left:((x0-pad)/v.width*100)+'%',top:((y0-pad)/v.height*100)+'%',width:((x1-x0+2*pad)/v.width*100)+'%',height:((y1-y0+2*pad)/v.height*100)+'%'});paper.append(m);
    }
    const controls=el('div',null,'hop-controls');for(const [title,action] of [['− 縮小',()=>{zoom=Math.max(100,zoom-50);resize();}],['＋ 放大',()=>{zoom=Math.min(400,zoom+50);resize();}],['原圖適合畫面',()=>{zoom=100;resize();sc.scrollLeft=0;sc.scrollTop=0;}]]){const b=el('button',title);b.type='button';b.addEventListener('click',action);controls.append(b);}c.append(controls);
  }
  function render(host,selection){
    if(!host)return;style();const s={...selection};const meta=META[s.id];const token=Symbol();states.set(host,token);const active=()=>states.get(host)===token;
    host.replaceChildren();const root=el('div',null,'hop-root');host.append(root);
    if(!meta){caption(root,'暫未有此屋苑的官方圖則。','hop-alert');return;}
    const info=el('section',null,'hop-info');root.append(info);info.append(el('h3',`${meta.name} ${s.block}座 ${s.floor}樓 ${s.unit}室`));
    const grid=el('div',null,'hop-meta');info.append(grid);
    const display=(label,value)=>{const x=el('div');x.append(el('small',label),el('strong',value));grid.append(x);};
    display('坐向（原資料庫參考）',s.direction||'待核實');display('戶型（原資料庫）',s.layout||'待核實');
    display('官方價單售價',Number.isFinite(s.price)&&s.price>0?'HK$ '+s.price.toLocaleString('en-HK'):'待核實');
    display('實用面積',Number.isFinite(s.area)&&s.area>0?s.area+' 呎':'待核實');
    const url=SOURCE+s.id+'.pdf';const controls=el('div',null,'hop-controls');controls.append(link('開啟官方售樓說明書',url),link('房委會版權公告',COPYRIGHT));info.append(controls);
    const input=el('input',null,'hop-file');input.type='file';input.accept='.pdf,application/pdf';input.setAttribute('aria-label','選擇本機 '+meta.name+' 售樓說明書 PDF');info.append(input);
    const msg=caption(info,'私人閱覽：請選擇已下載的對應售樓說明書 PDF。檔案只在本機瀏覽器記憶體內使用，不會上傳；換單位毋須重新選檔，關閉網頁後須重新選擇。');
    const cards=el('div',null,'hop-root');root.append(cards);
    async function show(doc){
      if(!active())return;cards.replaceChildren();
      const layout=card(cards,'官方全屋苑布局圖');caption(layout,`來源：售樓說明書 PDF 第 ${meta.page} 頁（印刷第 ${meta.page-2} 頁）。黃框標示所選座數名稱，並非精確單位輪廓或外望範圍。`);
      await draw(layout,doc,meta.page,meta.labels[s.block],active);if(!active())return;
      const plan=card(cards,'官方住宅樓面平面圖');
      const nums=[...new Set([s.unitPage,...(Array.isArray(s.pages)?s.pages:[])].map(Number).filter(n=>Number.isInteger(n)&&n>0&&n<=doc.numPages))];
      const verified=[];for(const n of nums){if(floorMatches(await pageText(doc,n),s.block,Number(s.floor)))verified.push(n);if(!active())return;}
      if(!verified.length){caption(plan,'未能核實所選樓層的圖則頁碼，請直接查閱官方售樓說明書。','hop-alert');return;}
      // Keep all matching split pages accessible. The existing unitPage mapping is a hint only.
      caption(plan,'顯示所選座數及樓層的官方原圖；部分樓層分為多頁。室號請以原圖標示為準。本版未自動裁切單一室號。');
      for(const n of verified){if(!active())return;caption(plan,`PDF 第 ${n} 頁（印刷第 ${n-2} 頁）${n===Number(s.unitPage)?'｜原資料庫對應頁（參考）':''}`);await draw(plan,doc,n,null,active);}
    }
    input.addEventListener('change',async()=>{
      const f=input.files?.[0];if(!f)return;input.disabled=true;msg.className='hop-caption';msg.textContent='正在核對及讀取本機 PDF…';
      let doc;try{doc=await openFile(s.id,f);if(!active()){await doc.destroy();return;}const old=docs.get(s.id);if(old&&old!==doc)await old.destroy();docs.set(s.id,doc);msg.className='hop-ok';msg.textContent='已核實售樓說明書版本。';await show(doc);}catch(e){if(active()){msg.className='hop-alert';msg.textContent='未能顯示圖則：'+e.message;}}finally{if(active())input.disabled=false;}
    });
    if(docs.has(s.id)){msg.className='hop-ok';msg.textContent='已載入此屋苑的已核實本機 PDF。';show(docs.get(s.id)).catch(e=>{if(active()){msg.className='hop-alert';msg.textContent='圖則讀取失敗：'+e.message;}});}
    else caption(cards,'選擇本機售樓說明書後，即可在此查看官方原圖，毋須跳出本頁。');
  }
  window.HOSOfficialPlans=Object.freeze({render,version:'2.5.1'});
})();
