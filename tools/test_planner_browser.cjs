// Offline browser regression using the December 12 private garage fixture.
// PWCORE and CHROME_BIN point to local Playwright Core and Chromium.
const {chromium}=require(process.env.PWCORE);
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_BIN});
 try{
 const p=await browser.newPage({viewport:{width:1280,height:720}});
 p.setDefaultTimeout(3000);
 const errors=[];p.on('pageerror',e=>{console.log(e.message);errors.push(e.message)});
 await p.goto(pathToFileURL(path.resolve(process.argv[2])).href);
 const list=()=>p.evaluate(()=>[...current()]),click=s=>p.click(s);
 if(await p.isVisible('#pending')){
   await click('#pending');assert.equal(await p.locator('#pendingList img').count(),10);
   await click('#pendingList button');await click('#mine');await click('#manualForm button');
   await click('#undo');
 }
 const orig=await list(); console.log(orig);
 const drag=(a,b)=>p.locator('.handle').nth(a).dragTo(p.locator('.item b').nth(b));
 await drag(9,1);assert.equal((await list())[1],orig[9]);
 await click('#undo');assert.deepEqual(await list(),orig);
 const pos=p.locator('.item input').nth(9);await pos.fill('2');await pos.press('Enter');
 assert.equal((await list())[1],orig[9]);await click('#undo');
 await p.fill('#query','第六元素');assert.equal(await p.locator('.pick').count(),1);
 await p.fill('#query','Revuelto');assert.equal(await p.locator('.pick').count(),2);
 console.log(await p.locator('.num').allTextContents());
 await click('#clear');await click('#append');assert.equal((await list()).length,2);
 await click('.pick');assert.equal((await list()).length,1);await click('#undo');
 const pair=await list();await p.selectOption('#sort','stars');assert.deepEqual(await list(),pair);
 await click('.edit');assert.equal(await p.locator('#bands img').count(),2);
 await p.fill('#stars','6');await p.fill('#score','4100');await click('#manualForm button');
 assert.deepEqual(await list(),pair);await click('#eligible');assert.equal(await p.locator('.pick').count(),2);
 assert.deepEqual(await p.evaluate(()=>[3600,3601,4001].map(score=>eligible({confirmed:true,score,top:4000}))),[false,true,false]);
 await click('#eligible');await click('#duel');for(let i=0;i<5;i++)await p.locator('.pick').nth(i).click();
 const five=await list();assert.equal(five.length,5);await p.locator('.pick').nth(5).click();assert.deepEqual(await list(),five);
 await drag(0,4);const swapped=await list();assert.deepEqual(swapped,[five[4],...five.slice(1,4),five[0]]);
 await click('#mp');assert.deepEqual(await list(),pair);
 await p.fill('#keyword','X Unknown');await click('#add');
 const download=p.waitForEvent('download');await click('#save');const f=await (await download).path();
 const data=JSON.parse(fs.readFileSync(f));assert.equal(data.leagues['翡翠'][0],'X Unknown');
 assert.deepEqual(data.duel_by_class.D,swapped);assert.equal(Object.values(data.garage_manual_stats)[0].stars,6);
 await p.reload();await p.setInputFiles('#file',f);await p.waitForFunction(()=>current()[0]==='X Unknown');
 assert.deepEqual(await list(),['X Unknown',...pair]);
 for(const [width,height] of [[1280,720],[1024,768],[1024,576],[853,480],[819,614],[683,512],[390,720]]){
 await p.setViewportSize({width,height});
 if(width<960)await click('#toggle');
 const result=await p.evaluate(()=>[document.documentElement.scrollWidth,el('priority').getBoundingClientRect().height,el('cars').clientHeight,...[...document.querySelectorAll('.card,.item,aside,section')].filter(e=>e.scrollWidth>e.clientWidth+1).map(e=>e.className)]);
 console.log(width,result);assert.equal(result[0],width);assert.ok(result[1]>100);assert.equal(result.length,3);
 if(width<960)await click('#toggle');
 }
 assert.deepEqual(errors,[]);
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
