const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(__dirname+'/../src/web/index.html','utf8');
const text=(tag,value='',cls='')=>({tag,textContent:value,children:[],attrs:{},classes:new Set(cls.split(' ')),
 append(...nodes){this.children.push(...nodes)},setAttribute(k,v){this.attrs[k]=v},
 get classList(){return {add:cls=>this.classes.add(cls)}}});
let launches=[],calls=[];const error={textContent:''};
const ctx=vm.createContext({text,online:true,modeSwitch:false,
 terminalRuns:['completed','cancelled','failed_group','completed_group','failed_restored'],
 launch:(a,t)=>launches.push([a,t]),api:async(path,body)=>calls.push([path,JSON.parse(JSON.stringify(body))]),
 refresh:async()=>{},$:()=>error});
vm.runInContext(html.slice(html.indexOf('function actionStatus('),html.indexOf('async function manageQueue')),ctx);
vm.runInContext(html.slice(html.indexOf('function actionRequests('),html.indexOf('function detail()')),ctx);
const action={id:'quality',label:'Ревью качества',model:'Luna',effort:'low'},chat={id:'chat'};
const run=(id,kind,time,status)=>({requestId:id,threadId:'chat',actionId:'quality',cancelKind:kind,createdAt:time,status});
(async()=>{
 let row=ctx.renderActionRow(action,chat,[]);
 assert.equal(row.tag,'div');assert.equal(row.children.length,2);
 assert.ok(row.children.every(n=>n.tag==='button'));assert.equal(row.children[1].disabled,true);
 row.children[0].onclick();assert.deepEqual(launches,[['quality','chat']]);
 launches=[];
 row=ctx.renderActionRow(action,chat,[run('later','delete',3,'desktop_queued'),run('running','stop',1,'running'),run('next','delete',2,'desktop_queued')]);
 assert.equal(row.children[1].textContent,'■');
 await row.children[1].onclick();assert.equal(calls.at(-1)[1].requestId,'running');assert.equal(launches.length,0);
 row.children[0].onclick();assert.equal(launches.length,1);
 row=ctx.renderActionRow(action,chat,[run('later','delete',3,'desktop_queued'),run('next','delete',2,'desktop_queued')]);
 assert.equal(row.children[1].textContent,'×');await row.children[1].onclick();assert.equal(calls.at(-1)[1].requestId,'next');
 const working=run('working',null,4,'running');working.cancelOperation={status:'working',kind:'stop'};
 row=ctx.renderActionRow(action,chat,[working]);assert.equal(row.children[1].disabled,true);assert.equal(row.children[0].disabled,false);
 ctx.online=false;row=ctx.renderActionRow(action,chat,[run('next','delete',2,'desktop_queued')]);
 assert.equal(row.children[0].disabled,true);assert.equal(row.children[1].disabled,true);
 assert.ok(!html.includes('Запросы этого чата'));
 console.log('Grouped action row: launch, independent cancel, queue order and pending state passed');
})().catch(e=>{console.error(e);process.exitCode=1});
