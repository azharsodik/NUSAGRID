// NUSAGRID Network: data ilustrasi dan aturan validasi
const SITE={pnk:{n:'GI Pontianak',lat:-0.03,lon:109.34},sgk:{n:'GI Singkawang',lat:0.91,lon:108.99},smb:{n:'GI Sambas',lat:1.36,lon:109.30},sgg:{n:'GI Sanggau',lat:0.12,lon:110.60},stg:{n:'GI Sintang',lat:0.08,lon:111.49},ktp:{n:'GI Ketapang',lat:-1.83,lon:109.98},ptb:{n:'GI Putussibau',lat:0.83,lon:112.93},ses:{n:'Titik interkoneksi Sesco',lat:1.05,lon:110.05}};
const KVS=[275,150,70,20];
const KVV={275:'var(--kv-275)',150:'var(--kv-150)',70:'var(--kv-70)',20:'var(--kv-20)'};
const GT={coal:{n:'PLTU',l:'U',c:'g-coal'},gas:{n:'PLTG/GU',l:'G',c:'g-gas'},diesel:{n:'PLTD',l:'D',c:'g-diesel'},hydro:{n:'PLTA/MH',l:'A',c:'g-hydro'},bio:{n:'PLTBm',l:'B',c:'g-bio'},solar:{n:'PLTS',l:'S',c:'g-solar'},wind:{n:'PLTB',l:'W',c:'g-wind'},bess:{n:'BESS',l:'E',c:'g-bess'},import:{n:'Impor',l:'I',c:'g-imp'}};
const GORD=['coal','gas','diesel','hydro','bio','solar','wind','bess','import'];
const CD=[{id:'hawk',n:'ACSR Hawk',r:0.119,x:0.397,mva:260},{id:'dove',n:'ACSR Dove',r:0.19,x:0.41,mva:160},{id:'zebra',n:'ACSR Zebra 4x',r:0.033,x:0.32,mva:500},{id:'xlpe',n:'Kabel XLPE',r:0.027,x:0.13,mva:220}];
const GROW={2026:1,2030:1.225,2035:1.578};
const BTP=['Slack','PV','PQ'];
const dist=(a,b)=>{const R=6371,r=Math.PI/180,dl=(b.lat-a.lat)*r,dn=(b.lon-a.lon)*r,h=Math.sin(dl/2)**2+Math.cos(a.lat*r)*Math.cos(b.lat*r)*Math.sin(dn/2)**2;return 2*R*Math.asin(Math.sqrt(h))*1.2;};
const inSvc=(e,y)=>e.cod<=y&&(e.ret==null||y<e.ret);
const code=(id)=>String(id).toUpperCase();
function initModel(){
  const B=(id,nm,kv,tp,cod,x,y,w,site)=>({id,nm,kv,tp,cod,x,y,w,site,lat:SITE[site].lat,lon:SITE[site].lon});
  const buses=[B('pnk','GI Pontianak',150,'Slack',2005,40,335,230,'pnk'),B('sgk','GI Singkawang',150,'PV',2010,40,205,170,'sgk'),B('sg2','GI Singkawang 275 kV',275,'PQ',2018,300,205,90,'sgk'),B('smb','GI Sambas',150,'PQ',2015,40,84,120,'smb'),B('ses','Titik interkoneksi Sesco',275,'PV',2018,430,84,170,'ses'),B('se1','Sesco 150 kV',150,'PQ',2022,430,205,150,'ses'),B('sgg','GI Sanggau',150,'PV',2012,340,335,160,'sgg'),B('stg','GI Sintang',150,'PQ',2020,590,335,130,'stg'),B('ktp','GI Ketapang',150,'Slack',2010,40,500,170,'ktp'),B('ptb','GI Putussibau',150,'Slack',2012,590,500,120,'ptb')];
  const bm=id=>buses.find(q=>q.id===id),cd=id=>CD.find(c=>c.id===id);
  const L=(id,a,b,kv,cond,rate,cod)=>{const c=cd(cond);return {id,a,b,kv,len:+dist(bm(a),bm(b)).toFixed(1),cond,r:c.r,x:c.x,rate,cod,ckt:1};};
  const lines=[L('L-01','pnk','sgk',150,'hawk',260,2010),L('L-02','sgk','smb',150,'dove',160,2015),L('L-03','pnk','sgg',150,'hawk',260,2012),L('L-04','sgg','stg',150,'hawk',180,2020),L('L-05','stg','ptb',150,'dove',100,2032),L('L-06','pnk','ktp',150,'hawk',180,2030),L('L-07','sg2','ses',275,'zebra',500,2018),L('L-08','se1','sgg',150,'hawk',220,2022)];
  const trafos=[{id:'T-01',nm:'IBT SGK 275/150 kV',a:'sg2',b:'sgk',mva:500,vk:12.5,cod:2018},{id:'T-02',nm:'IBT SES 275/150 kV',a:'ses',b:'se1',mva:250,vk:12,cod:2022,ax:540,bx:540}];
  const G=(id,nm,tp,mw,cod,ret,bus)=>({id,nm,tp,mw,cod,ret,bus});
  const gens=[G('G-01','PLTU A','coal',100,2016,2046,'pnk'),G('G-02','PLTU B','coal',230,2019,2050,'sgk'),G('G-03','PLTD Kota','diesel',280,2005,2036,'pnk'),G('G-04','PLTD Ketapang','diesel',60,2010,2046,'ktp'),G('G-05','PLTMH Timur','hydro',20,2012,2060,'ptb'),G('G-06','PLTBm C','bio',35,2018,2048,'sgg'),G('G-07','PLTS Utara','solar',20,2023,2058,'sgk'),G('G-08','PLTS Utara fase 2','solar',60,2026,2062,'sgk'),G('G-09','Impor Sesco','import',230,2018,2060,'ses'),
    G('G-10','BESS Selatan','bess',25,2027,2042,'pnk'),G('G-11','PLTG B','gas',200,2029,2064,'pnk'),G('G-12','BESS Pontianak','bess',50,2029,2044,'pnk'),G('G-13','PLTS Sanggau','solar',80,2028,2063,'sgg'),G('G-14','PLTS Sintang','solar',60,2029,2064,'stg'),G('G-15','PLTS Ketapang','solar',80,2030,2065,'ktp'),G('G-16','PLTS Sambas','solar',70,2030,2066,'smb'),G('G-17','PLTB Barat','wind',50,2030,2060,'smb'),G('G-18','BESS Sanggau','bess',50,2031,2046,'sgg'),G('G-19','PLTBm D','bio',55,2033,2060,'ktp'),G('G-20','PLTS Sanggau fase 2','solar',100,2033,2068,'sgg'),G('G-21','PLTS Pontianak Timur','solar',90,2033,2069,'pnk'),G('G-22','BESS Ketapang','bess',50,2034,2049,'ktp'),G('G-23','PLTS Sintang fase 2','solar',80,2035,2071,'stg'),G('G-24','PLTB Ketapang','wind',50,2035,2065,'ktp')];
  const SH={pnk:0.40,sgk:0.15,smb:0.06,sgg:0.12,stg:0.09,ktp:0.13,ptb:0.05};
  const loads=Object.keys(SH).map((b,i)=>({id:'D-0'+(i+1),nm:'Beban '+SITE[b].n.replace('GI ',''),bus:b,mw:+(757.4*SH[b]).toFixed(1),pf:b==='ktp'?0.82:0.92}));
  const caps=[{id:'K-01',nm:'Kapasitor GI Sintang',bus:'stg',mvar:10,cod:2022},{id:'K-02',nm:'Kapasitor GI Ketapang',bus:'ktp',mvar:15,cod:2024}];
  return {buses,lines,trafos,gens,loads,caps};
}
const SEVR={alarm:3,caution:2,info:1};
function components(M,year){
  const bs=M.buses.filter(b=>b.cod<=year);const idx={};bs.forEach((b,i)=>idx[b.id]=i);const par=bs.map((_,i)=>i);
  const f=(i)=>{while(par[i]!==i){par[i]=par[par[i]]; i=par[i];}return i;};
  const un=(a,b)=>{if(idx[a]===undefined||idx[b]===undefined)return;par[f(idx[a])]=f(idx[b]);};
  M.lines.forEach(l=>{if(l.cod<=year)un(l.a,l.b);});M.trafos.forEach(t=>{if(t.cod<=year)un(t.a,t.b);});
  const g={};bs.forEach(b=>{const r=f(idx[b.id]);(g[r]=g[r]||[]).push(b.id);});
  return Object.values(g);
}
function validate(M,year){
  const out=[];const bm={};M.buses.forEach(b=>bm[b.id]=b);
  const add=(sev,rule,msg,det,k,id,fix)=>out.push({sev,rule,msg,det,k,id,fix:fix||null});
  const inc={};M.buses.forEach(b=>inc[b.id]=0);
  M.lines.forEach(l=>{if(l.a in inc)inc[l.a]++;if(l.b in inc)inc[l.b]++;});M.trafos.forEach(t=>{if(t.a in inc)inc[t.a]++;if(t.b in inc)inc[t.b]++;});
  M.buses.forEach(b=>{if(!inc[b.id])add('alarm','V01','Bus '+code(b.id)+' tidak terhubung','Tidak ada saluran atau trafo pada bus ini. Hubungkan ke jaringan atau hapus bus.','bus',b.id,{key:'delBus',label:'Hapus bus'});});
  const nm={};M.buses.forEach(b=>{const k=b.nm.trim().toLowerCase();(nm[k]=nm[k]||[]).push(b);});
  Object.values(nm).forEach(a=>{if(a.length>1)a.slice(1).forEach(b=>add('caution','V05','Nama bus ganda: '+b.nm,'Nama yang sama dipakai oleh '+a.map(q=>code(q.id)).join(' dan ')+'. Impor dan laporan memakai nama sebagai kunci.','bus',b.id,{key:'dupName',label:'Tambah akhiran'}));});
  M.lines.forEach(l=>{
    const A=bm[l.a],B=bm[l.b];const nmz=code(l.a)+'–'+code(l.b);
    if(!(l.r>0&&l.x>0))add('alarm','V02','Saluran '+l.id+' tanpa impedansi','R atau X belum diisi pada saluran '+nmz+'. Aliran daya tidak dapat dihitung sebelum data ini lengkap.','line',l.id,{key:'fillZ',label:'Isi dari konduktor'});
    if(A&&B&&(l.kv!==A.kv||l.kv!==B.kv))add('alarm','V03','Tegangan saluran '+l.id+' tidak sesuai bus','Saluran '+l.kv+' kV pada bus '+code(A.id)+' ('+A.kv+' kV) dan '+code(B.id)+' ('+B.kv+' kV).','line',l.id,A.kv!==B.kv?{key:'toTrafo',label:'Ganti dengan trafo'}:{key:'kvToBus',label:'Samakan dengan bus'});
    if(!(l.rate>0))add('caution','V06','Saluran '+l.id+' tanpa rating','Rating termal belum diisi pada saluran '+nmz+'. Pembebanan saluran tidak dapat dinilai.','line',l.id,{key:'fillRate',label:'Isi dari konduktor'});
    if(!(l.len>0))add('caution','V04','Saluran '+l.id+' tanpa panjang','Panjang saluran '+nmz+' kosong atau nol.','line',l.id,null);
  });
  M.trafos.forEach(t=>{
    const A=bm[t.a],B=bm[t.b];
    if(!(t.mva>0))add('alarm','V02','Trafo '+t.id+' tanpa kapasitas','Kapasitas MVA belum diisi.','trafo',t.id,null);
    if(A&&B&&A.kv===B.kv)add('caution','V03','Trafo '+t.id+' tidak mengubah tegangan','Kedua sisi trafo berada pada '+A.kv+' kV. Periksa tegangan bus.','trafo',t.id,null);
    if(!(t.vk>0))add('caution','V04','Trafo '+t.id+' tanpa impedansi','Vk (%) belum diisi.','trafo',t.id,null);
  });
  M.gens.forEach(g=>{
    const B=bm[g.bus];
    if(!(g.mw>0))add('alarm','V02','Pembangkit '+g.nm+' tanpa kapasitas','Kapasitas MW kosong atau nol.','gen',g.id,null);
    if(B&&g.cod<B.cod)add('caution','V07',g.nm+' beroperasi lebih awal dari bus '+code(B.id),'COD pembangkit '+g.cod+' lebih awal dari COD bus '+B.cod+'.','gen',g.id,{key:'busCod',label:'Samakan COD bus'});
    if(g.ret!=null&&g.ret<=g.cod)add('caution','V07',g.nm+': tahun pensiun sebelum COD','Pensiun '+g.ret+' tidak setelah COD '+g.cod+'.','gen',g.id,null);
  });
  M.loads.forEach(d=>{if(d.pf<0.85)add('caution','V08','Faktor daya rendah: '+d.nm,'Faktor daya '+String(d.pf).replace('.',',')+' di bawah batas data 0,85. Periksa data pengukuran.','load',d.id,{key:'pf90',label:'Setel 0,90'});});
  // pulau jaringan
  const comps=components(M,year);
  const info=comps.map(ids=>{const gw=M.gens.filter(g=>ids.includes(g.bus)&&inSvc(g,year)).reduce((a,g)=>a+g.mw,0);const ld=M.loads.filter(d=>ids.includes(d.bus)).reduce((a,d)=>a+d.mw*(GROW[year]||1),0);return {ids,gw,ld,sl:ids.some(i=>bm[i].tp==='Slack')};});
  info.sort((a,b)=>b.ld-a.ld);
  info.forEach((c,i)=>{
    const names=c.ids.map(code).join(', ');
    if(i>0){const jn=[...M.lines,...M.trafos].filter(e=>e.cod>year&&((c.ids.includes(e.a))!==(c.ids.includes(e.b)))).map(e=>e.cod);const j=jn.length?Math.min(...jn):null;add('info','V09','Pulau jaringan terpisah: '+names,'Pembangkit '+Math.round(c.gw)+' MW, beban '+Math.round(c.ld)+' MW pada varian '+year+'.'+(j?' Terhubung ke sistem utama pada '+j+'.':' Tidak ada rencana interkoneksi.'),'bus',c.ids[0],null);}
    if(c.ld>0&&c.gw<=0)add('alarm','V11','Pulau tanpa pembangkit: '+names,'Beban '+Math.round(c.ld)+' MW tanpa pembangkit atau impor pada varian '+year+'.','bus',c.ids[0],null);
    else if(c.gw>0&&!c.sl){const big=c.ids.map(i=>({i,g:M.gens.filter(g=>g.bus===i&&inSvc(g,year)).reduce((a,g)=>a+g.mw,0)})).sort((a,b)=>b.g-a.g)[0].i;add('caution','V10','Pulau tanpa bus slack: '+names,'Aliran daya memerlukan satu bus referensi pada setiap pulau jaringan.','bus',big,{key:'mkSlack',label:'Jadikan '+code(big)+' slack'});}
  });
  const np=M.lines.filter(e=>e.cod>year).length+M.trafos.filter(e=>e.cod>year).length+M.gens.filter(e=>e.cod>year).length+M.caps.filter(e=>e.cod>year).length;
  if(np>0)add('info','V12',np+' elemen berstatus rencana','Elemen dengan COD setelah '+year+' ditampilkan putus-putus dan tidak ikut perhitungan varian ini.','bus',M.buses[0]?M.buses[0].id:'',null);
  out.sort((a,b)=>SEVR[b.sev]-SEVR[a.sev]);
  return out;
}
module.exports={SITE,KVS,KVV,GT,GORD,CD,GROW,BTP,dist,inSvc,code,initModel,components,validate};
