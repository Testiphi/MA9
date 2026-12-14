// Developer-only. PWCORE and CHROME_BIN as in test_planner_browser.cjs.
// Pass a new output directory and the read-only RacePick repo path.
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process'), {pathToFileURL}=require('node:url');
const {chromium}=require(process.env.PWCORE);
const out=path.resolve(process.argv[2]), repo=path.resolve(process.argv[3]);
const core=require(path.join(repo,'selection_core.js'));
const {parseGarageCode}=require(path.join(repo,'home_presenter.js'));
const cars=require(path.join(repo,'cars.json')).cars;
const {zone5Cars,zone4Cars,rules}=core.carRules(cars);
const knownCars=[...new Set([...zone5Cars,...zone4Cars])];
const parse=code=>parseGarageCode(code,{server:'cn',knownCars,starRules:rules,
 nickToName:Object.fromEntries(Object.values(cars).map(c=>[c.nickname,c.title]))});
const samples=['玻璃:6,f5,杰皇:5','玻璃:6,玻璃:6,f5','狼崽:3','f5:7','未知车型,f5:3','',''];
const results=samples.map((s,i)=>parse(i===5?'RP1:global|f5':'RP1:cn|'+s));
console.log(results);
assert.deepEqual(results[0].stars,{玻璃:6,杰皇:5});
assert.deepEqual(results[1].cars,['玻璃','f5']);
assert.deepEqual(results[2].clamped,[{car:'狼崽',from:3,to:5}]);
assert.deepEqual(results[4].unknown,['未知车型']);assert.equal(results[4].stars.f5,3);
for(const i of [3,5,6])assert.equal(results[i].ok,false);
execFileSync(process.env.PYTHON||'python',['-B',path.join(__dirname,'mp_car_planner.py'),'--out',out]);
const source=fs.readFileSync(path.join(out,'MA9-选车顺序.html'),'utf8');
const boot=JSON.parse(source.match(/const boot=(.*);/)[1]), pool=boot.racepick.pool;
const preview=new Function(source.slice(source.indexOf('function racepickPreview'),source.indexOf('let rpVersion'))+';return racepickPreview')();
const run=(cs,personal=[],stats={},ref=boot.racepick)=>preview(cs,new Set(personal),stats,ref,true);
const all=boot.cars.map(c=>({...c,confirmed:true}));
const full=parse(run(all).code);
assert.deepEqual(new Set(full.cars),new Set(knownCars));assert.deepEqual(full.unknown,[]);
assert.deepEqual(full.clamped,[]);assert.deepEqual(full.stars,{});
const receipt=require(path.resolve(process.argv[4]||path.join(repo,'../本地归档/RP-02-20261214/cases.json')));
for(const [input,expected] of Object.entries(receipt.cases))assert.deepEqual(parse(input),expected,input);
assert.equal(run(all).code,receipt.all);
assert.deepEqual(parse(receipt.full).cars,knownCars);
let tested=0, adjusted=0, invalid=0;
for(const v of all.filter(c=>pool[c.id])){
 const {nick}=pool[v.id];
 for(let stars=1;stars<=6;stars++){
  const result=run([v],[],{[v.id]:{stars}});
  const legal=stars<=(v.cap??6);
  assert.equal(result.code,'RP1:cn|'+nick+(legal?':'+stars:''));
  const parsed=parse(result.code);
  assert.deepEqual(parsed.cars,[nick]);assert.deepEqual(parsed.unknown,[]);
  if(!legal){invalid++;assert.deepEqual(parsed.stars,{})}
  else{
   const expected=core.carStars(rules[nick],'zone5',stars);
   assert.equal(parsed.stars[nick],expected);
   assert.equal(parsed.clamped.length,Number(expected!==stars));
   if(expected!==stars){adjusted++;assert.match(result.rows[0][3],/调整/)}
  }
  tested++;
 }
}
console.log({pool:full.cars.length,tested,adjusted,invalid,cases:Object.keys(receipt.cases).length});
const car=n=>boot.cars.find(c=>pool[c.id]?.nick===n);
const a=car('玻璃'),b=car('f5'),c=car('杰皇'),d=car('狼崽');
assert.equal(run(boot.cars).code,'');
assert.equal(run([all.find(v=>pool[v.id]===null)]).code,'');
assert.equal(run([a],[a.id]).code,'RP1:cn|玻璃');
assert.equal(run([a],[],{[a.id]:{stars:6}}).code,'');
for(const stars of [0,1,6,7,2.5]){
 const v={...a,confirmed:true,confirmedStars:stars};
 assert.equal(run([v,v],[a.id]).code,'RP1:cn|玻璃'+([1,6].includes(stars)?':'+stars:''));
}
const conflict=run([{...a,confirmed:true,confirmedStars:2}],[a.id],{[a.id]:{stars:6}});
assert.match(conflict.rows[0][3],/冲突/);assert.equal(conflict.code,'RP1:cn|玻璃');
for(const value of [undefined,false])assert.match(run([a],[a.id],{},{pool:{[a.id]:value}}).note,/映射/);
function save(name,data){
 const file=path.join(out,name+'.html');
 fs.writeFileSync(file,source.replace(/const boot=.*;/,()=> 'const boot='+JSON.stringify(data).replaceAll('<','\u003c')+';'));
 return file;
}
const reg=structuredClone(boot);
for(const v of reg.cars){
 v.confirmed=true;v.score=v.top;
 v.bands=Array(2).fill('data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==');
}
save('regression',reg);
boot.hasScan=true;boot.garageKey='FAKE-A';
a.confirmed=b.confirmed=true;b.starCandidate=4;
Object.assign(boot.base,{garage_key:boot.garageKey,personal_vehicle_ids:[c.id,d.id],
 garage_history_ids:[car('猫头鹰').id],garage_manual_stats:{[a.id]:{stars:6,score:3999},[c.id]:{stars:5},[d.id]:{stars:3}}});
const file=save('preview',boot),before=fs.readFileSync(file);
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,args:['--disable-background-networking']});
 try{
 const p=await browser.newPage({offline:true,viewport:{width:1280,height:800}});
 p.setDefaultTimeout(4000);
 const errors=[];p.on('pageerror',e=>errors.push(e.message));
 p.on('request',r=>{if(/^https?:/.test(r.url()))errors.push(r.url())});
 await p.addInitScript(()=>{
  window.writes=[];window.pickers=0;window.showDirectoryPicker=()=>{window.pickers++;throw Error()};
  Object.defineProperty(navigator,'clipboard',{value:{async writeText(s){if(window.deny)throw Error();window.writes.push(s)}}});
 });
 await p.goto(pathToFileURL(file).href);
 const state=()=>p.evaluate(()=>JSON.stringify([config,original,edits,[...manual],[...historyIds],dirty,undo,boot]));
 const click=id=>p.click('#'+id);
 assert.match(await p.evaluate(()=>{try{loadConfig({...config,garage_key:'FAKE-B'})}catch(e){return e.message}}),/账号/);
 await click('clear');const baseline=await state();
 assert.ok(await p.evaluate(()=>dirty));
 await click('rpOpen');
 const code=()=>p.inputValue('#rpCode'), initial=await code();
 const actual=parse(initial);
 console.log(initial,actual);
 assert.deepEqual(new Set(actual.cars),new Set(['玻璃','f5','杰皇','狼崽']));
 assert.deepEqual(actual.stars,{玻璃:6,杰皇:5,狼崽:5});assert.deepEqual(actual.clamped,[{car:'狼崽',from:3,to:5}]);assert.deepEqual(actual.unknown,[]);
 assert.deepEqual(await p.locator('#rpCounts b').allTextContents(),['4','2','2','1']);
 await p.screenshot({path:path.join(out,'preview.png')});
 await click('rpNames');assert.deepEqual(parse(await code()).stars,{});
 await click('rpNames');assert.equal(await code(),initial);
 await p.evaluate(()=>el('rpCode').value+=',RP1:global|f5');
 await click('rpCopy');assert.equal(await code(),initial);
 assert.deepEqual(await p.evaluate(()=>window.writes),[]);
 await click('rpManual');assert.deepEqual(new Set(parse(await code()).cars),new Set(['玻璃','f5']));
 await click('rpCancel');assert.equal(await state(),baseline);
 assert.deepEqual(await p.evaluate(()=>window.writes),[]);
 await click('rpOpen');await click('rpCopy');
 assert.deepEqual(await p.evaluate(()=>window.writes),[initial]);
 assert.match(await p.innerText('#rpFeedback'),/已复制/);
 await p.evaluate(()=>window.deny=true);await click('rpCopy');
 assert.equal(await p.evaluate(()=>el('rpCode').selectionEnd-el('rpCode').selectionStart),initial.length);
 assert.match(await p.innerText('#rpFeedback'),/手动复制/);
 await p.setViewportSize({width:390,height:720});
 assert.ok(await p.evaluate(()=>el('rpBox').scrollWidth<=el('rpBox').clientWidth));
 await p.keyboard.press('Escape');assert.equal(await state(),baseline);
 assert.equal(await p.evaluate(()=>window.pickers),0);
 assert.deepEqual(fs.readFileSync(file),before);assert.deepEqual(errors,[]);
 await p.evaluate(id=>{catalog.get(id).confirmedStars=2},a.id);
 const prior=await state();
 await click('rpOpen');
 assert.equal(parse(await code()).stars.玻璃,undefined);
 await p.selectOption('#rpList select','scan');assert.equal(parse(await code()).stars.玻璃,2);
 await p.selectOption('#rpList select','manual');assert.equal(parse(await code()).stars.玻璃,6);
 await click('rpCancel');assert.equal(await state(),prior);
 await click('rpOpen');assert.equal(parse(await code()).stars.玻璃,undefined);
 await click('rpCancel');assert.deepEqual(errors,[]);
 console.log('RP02 OK');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
