const fs=require("node:fs"),assert=require("node:assert/strict");
const path=require("node:path");
const source=fs.readFileSync(process.argv[2]||path.resolve(__dirname,"mp_car_planner.html"),"utf8").split("<script>")[1].split("</script>")[0];
new Function(source);
const files=new Map(),order="mp_car_selection_strategy.json",nodes={};
let confirmOK=true,pickers=0,failBackup=false,message="",dirty=false,config;
const el=id=>nodes[id]??={};
const dir={async getFileHandle(k,opts){
 if(!files.has(k)&&!opts?.create)throw new DOMException("missing","NotFoundError");
 return {getFile:async()=>({text:async()=>files.get(k)}),createWritable:async()=>({
  write:async text=>{if(failBackup&&k.endsWith(".bak"))throw Error("backup");files.set(k,text)},
  close:async()=>{},abort:async()=>{}
 })};
}};
const base=fs.readFileSync(path.resolve(__dirname,"../data/sources",order),"utf8");
const root={name:"test",getFileHandle:async n=>assert.equal(n,"MFAAvalonia.exe"),
 getDirectoryHandle:async n=>n==="config"?dir:{getDirectoryHandle:async()=>({
  getFileHandle:async()=>({getFile:async()=>({text:async()=>base})})
 })}};
const window={showDirectoryPicker:async()=>{pickers++;return root}};
const logic=source.slice(source.indexOf("const orderName="),source.indexOf('el("save").onclick'));
new Function("el","window","confirm","loadConfig","serializeOrder","say","let dirty=false;"+logic)(
 el,window,()=>confirmOK,doc=>config=doc,()=>JSON.stringify(config),s=>message=s);
const read=el("readPackage").onclick,save=el("install").onclick;
(async()=>{
 await read();assert.deepEqual(config,JSON.parse(base));assert.equal(files.size,0);
 config.garage_key="a";await save();assert.equal(pickers,1);
 const first=files.get(order);assert.equal(first,JSON.stringify(config));
 config.fuel_policy="drain";config.test=1;
 confirmOK=false;await save();assert.equal(files.get(order),first);
 confirmOK=true;failBackup=true;await save();assert.equal(files.get(order),first);assert.match(message,/backup/);
 failBackup=false;await save();assert.equal(files.size,2);assert.equal([...files.values()][1],first);
 const stored=files.get(order);assert.equal(stored,JSON.stringify(config));
 config.garage_key="b";await save();assert.equal(files.get(order),stored);assert.match(message,/账号/);
 files.set(order,first);await save();assert.match(message,/其他程序/);assert.equal(files.get(order),first);
 await read();assert.deepEqual(config,JSON.parse(first));assert.equal(pickers,2);
 console.log("MA9 editor package round trip OK");
})();
