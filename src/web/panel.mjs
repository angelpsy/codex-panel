export function createPanel({
 document = globalThis.document,
 window = globalThis.window,
 request,
 confirm = message => globalThis.confirm(message),
} = {}) {
let token = '';
let selected=null,state=null,loading=false,touching=false;
 const ui = {online:false, modeSwitch:false};
 const pending = new Map();
 let openedPrompts = new Set();
 const prompts = new Map();
let dependencyNotice=false;
let helpChatId=null;
function makeId(){let b=crypto.getRandomValues(new Uint8Array(16));b[6]=(b[6]&15)|64;b[8]=(b[8]&63)|128;let h=[...b].map(v=>v.toString(16).padStart(2,'0')).join('');return h.slice(0,8)+'-'+h.slice(8,12)+'-'+h.slice(12,16)+'-'+h.slice(16,20)+'-'+h.slice(20)}
const $=id=>document.getElementById(id),names={waiting_for_chat:'Ожидает отправки группы в Desktop',desktop_queued:'В очереди Desktop',group_finishing:'Ответ получен · ждём завершения группы',completed_group:'Группа завершена',failed_group:'Группа завершена с ошибкой',opening:'Открываем чат',capturing:'Запоминаем исходные настройки',switching:'Выбираем модель действия',enqueueing:'Отправляем промпт',queued:'Ожидаем запуска в Desktop',turn_finished:'Ответ получен',opening_for_restore:'Открываем чат для возврата',settings_ready:'Extra High уже выбран',settings_preserved:'Extra High сохранён',restoring:'Возвращаем Astra / Medium',completed:'Готово · Astra / Medium восстановлен',failed_restored:'Действие не завершено · Astra / Medium восстановлен',needs_attention:'Требуется внимание',running:'Выполняется',cancelled:'Удалён из очереди · не выполнялся'};
async function fetchApi(path,body){let r=await fetch(path,{method:body?'POST':'GET',headers:{...(token?{Authorization:'Bearer '+token}:{}),...(body?{'Content-Type':'application/json'}:{})},body:body?JSON.stringify(body):undefined,signal:AbortSignal.timeout(path==='/api/mode'?50000:5000)});let d=await r.json();if(!r.ok){if(r.status===401)$('login').hidden=false;throw Error(d.error)}return d}
function text(tag, value, cls) {
 const element = document.createElement(tag);
 element.textContent = value;
 if (cls) element.className = cls;
 return element;
}
 const api = request ?? fetchApi;

function actionStatus(runs){
 const queued=runs.filter(r=>['waiting_for_chat','desktop_queued','queued'].includes(r.status)).length;
 const running=runs.filter(r=>!r.terminal&&!['waiting_for_chat','desktop_queued','queued','needs_attention'].includes(r.status)).length;
 const errors=runs.filter(r=>r.status==='needs_attention').length;
 return [queued?'В очереди: '+queued:'',running?'Выполняется: '+running:'',errors?'Требует внимания: '+errors:''].filter(Boolean).join(' · ');
}
async function manageQueue(threadId,operation){
 try{
  const result=await api('/api/queue/'+operation,{threadId});
  $('error').textContent=result.message||'';
  await refresh();
 }catch(error){$('error').textContent=error.message}
}
function actionRequests(runs){
 const active=runs.filter(r=>!r.terminal);
 const cancelling=runs.find(r=>['requested','working'].includes(r.cancelOperation?.status));
 const candidates=active.filter(r=>r.cancelKind).sort((a,b)=>(a.createdAt||0)-(b.createdAt||0));
 const target=cancelling||candidates.find(r=>r.cancelKind==='stop')||candidates[0];
 return {active,target,cancelling};
}
function renderActionRow(a,c,runs){
 const {active,target,cancelling}=actionRequests(runs);
 const row=text('div','','action-row');row.setAttribute('role','group');row.setAttribute('aria-label',a.label);
 if(active.length||cancelling)row.classList.add('has-activity');
 const main=text('button','','action-launch');main.type='button';main.id='action-'+c.id+'-'+a.id;
 main.disabled=!ui.online||ui.modeSwitch;
 main.setAttribute('aria-label',(active.length?'Добавить ещё один запрос: ':'Запустить: ')+a.label);
 main.append(text('span',a.label,'action-label'));
 const meta=text('span','','action-meta');meta.setAttribute('aria-live','polite');
 const latest=[...runs].sort((a,b)=>(b.createdAt||0)-(a.createdAt||0))[0];
 const activity=actionStatus(active);
 let caption=activity||a.model+' / '+a.effort;
 if(active.length&&active.every(r=>r.status==='group_finishing'))caption='Ответ получен · завершаем группу';
 if(cancelling)caption=cancelling.cancelOperation.kind==='stop'?'Останавливаем…':'Удаляем из очереди…';
 else if(latest?.cancelOperation?.status==='failed'&&!active.length)caption='Отмена не выполнена · см. журнал';
 else if(latest?.cancelOperation?.status==='deleted'&&!active.length)caption='Удалён из очереди';
 else if(latest?.cancelOperation?.status==='stopped'&&!active.length)caption='Остановлен · очередь на паузе';
 if(cancelling||active.some(r=>r.cancelKind==='stop'||r.status==='running'))meta.append(text('span','','spinner'));
 meta.append(text('span',caption,'action-meta-text'));meta.title=caption;
 main.append(meta);main.onclick=()=>launch(a.id,c.id);row.append(main);
 const cancel=text('button','','action-cancel');cancel.type='button';cancel.id='cancel-action-'+c.id+'-'+a.id;
 if(target){
  const stop=(target.cancelKind||target.cancelOperation?.kind)==='stop';
  const label=(stop?'Остановить текущий запрос: ':'Удалить ближайший запрос из очереди: ')+a.label;
  cancel.title=label;cancel.setAttribute('aria-label',label);
  cancel.textContent=stop?'■':'×';cancel.disabled=!ui.online||ui.modeSwitch||Boolean(cancelling);
  if(cancelling){cancel.textContent='';cancel.append(text('span','','spinner'))}
  cancel.onclick=async()=>{
   cancel.disabled=true;
   try{await api('/api/cancel',{threadId:target.threadId,requestId:target.requestId,kind:target.cancelKind});$('error').textContent='';await refresh()}
   catch(e){$('error').textContent=e.message;cancel.disabled=!ui.online||ui.modeSwitch}
  };
 }else{
  cancel.disabled=true;cancel.tabIndex=-1;cancel.classList.add('empty');cancel.setAttribute('aria-hidden','true');
 }
 row.append(cancel);return row;
}
function renderChatControls(c,runs){
 const paused=Boolean(c.queuePaused||runs.some(r=>r.queuePaused));
 const waiting=runs.some(r=>r.status==='waiting_for_chat');
 const cancelling=runs.some(r=>['requested','working'].includes(r.cancelOperation?.status));
 const unavailable=!ui.online||ui.modeSwitch;
 const row=text('div','','chat-controls');row.setAttribute('role','group');row.setAttribute('aria-label','Управление чатом');
 const open=text('button','↗ Открыть на Mac','open-chat');open.type='button';open.id='open-'+c.id;open.disabled=unavailable;
 open.onclick=async()=>{try{await api('/api/open',{threadId:c.id})}catch(e){$('error').textContent=e.message}};
 const unpause=text('button','▶');unpause.type='button';unpause.id='unpause-'+c.id;
 unpause.disabled=unavailable||!paused||c.status!=='idle'||waiting||cancelling;
 unpause.title=paused?'Снять паузу панели после очистки очереди':'Пауза панели не установлена';
 unpause.setAttribute('aria-label','Снять паузу панели');
 unpause.onclick=async()=>{unpause.disabled=true;try{await api('/api/queue/unpause',{threadId:c.id});$('error').textContent='';await refresh()}catch(e){$('error').textContent=e.message;await refresh()}};
 const retry=text('button','↻');retry.type='button';retry.id='retry-queue-'+c.id;
 retry.title='Продолжить отправку ожидающих запросов панели';retry.setAttribute('aria-label',retry.title);
 retry.disabled=unavailable||!waiting||paused||cancelling;
 retry.onclick=()=>manageQueue(c.id,'retry');
 const clear=text('button','⌫');clear.type='button';clear.id='clear-queue-'+c.id;
 clear.title='Очистить ещё не отправленные запросы панели';clear.setAttribute('aria-label',clear.title);
 clear.disabled=unavailable||!waiting||cancelling;
 clear.onclick=()=>{if(confirm('Удалить ещё не отправленные запросы этого чата из очереди панели?'))manageQueue(c.id,'clear')};
 row.append(open,unpause,retry,clear);
 const status=text('p',paused?'Очередь на паузе · Resume отключён':waiting?'Есть запросы, ожидающие отправки':'Управление чатом','muted chat-controls-status');
 status.title=status.textContent;status.setAttribute('role','status');
 return [row,status];
}
function renderModelHelp(c){
 const line=text('div','','chat-model-line');
 line.append(text('p',c.model+' / '+c.reasoning_effort,'muted'));
 const help=text('div','','chat-help');
 const button=text('button','?','chat-help-button');button.type='button';button.id='help-'+c.id;
 button.title='Что означают кнопки управления чатом';button.setAttribute('aria-label',button.title);
 button.setAttribute('aria-expanded',String(helpChatId===c.id));button.setAttribute('aria-controls','help-popup-'+c.id);
 const popup=text('div','','chat-help-popup');popup.id='help-popup-'+c.id;popup.hidden=helpChatId!==c.id;
 popup.setAttribute('role','tooltip');button.setAttribute('aria-describedby',popup.id);
 for(const explanation of [
  '▶ Снять паузу панели — разрешить новые действия после очистки очереди. Не нажимает Resume в Desktop.',
  '↻ Продолжить отправку — запустить обработку запросов, которые ещё ожидают отправки из панели.',
  '⌫ Очистить ожидающие — удалить только неотправленные запросы панели. Очередь Desktop и выполняющиеся запросы сохраняются.',
  'Серые кнопки сейчас недоступны.'
 ])popup.append(text('p',explanation));
 button.onclick=()=>{helpChatId=helpChatId===c.id?null:c.id;popup.hidden=helpChatId!==c.id;button.setAttribute('aria-expanded',String(!popup.hidden))};
 help.append(button,popup);line.append(help);return line;
}
function closeChatHelp(){
 if(!helpChatId)return;
 const id=helpChatId;helpChatId=null;
 const popup=$('help-popup-'+id),button=$('help-'+id);
 if(popup)popup.hidden=true;if(button)button.setAttribute('aria-expanded','false');
}
function renderModes(c, modeEntries){
    const modes=text('div','','mode-actions');
    for(const [id,icon,label,model,effort] of modeEntries){
     const button=text('button',icon);
     button.title=label;button.setAttribute('aria-label',label);
     button.setAttribute('aria-pressed',String(c.model===model&&c.reasoning_effort===effort));
     button.disabled=!ui.online||ui.modeSwitch;
     button.onclick=async()=>{
      ui.modeSwitch=true;render();$('error').textContent='';
      try{await api('/api/mode',{threadId:c.id,mode:id})}
      catch(e){$('error').textContent=e.message}
      finally{ui.modeSwitch=false;await refresh();render()}
     };
     modes.append(button);
    }
    return modes;
}
function detail(){if(state)render()}
function render(){
 if(!touching){
  const focus=document.activeElement?.id;
  $('chats').replaceChildren();
  for(const c of state.chats){
   const expanded=selected?.id===c.id;
   const card=text('div','','chat-card');
   const b=text('button','','chat');b.id='chat-'+c.id;
   b.setAttribute('aria-expanded',String(expanded));b.setAttribute('aria-controls','actions-'+c.id);
   const stale=state.dataReady===false;
   const icon=text('span',stale?'?':c.status==='busy'?'':'○',!stale&&c.status==='busy'?'status-icon spinner':'status-icon');icon.setAttribute('role','img');icon.setAttribute('aria-label',stale?'Статус пока неизвестен':c.status==='busy'?'Чат занят':'Свободен');
   const title=text('span',c.title,'chat-title');
   const chatRuns=state.runs.filter(r=>r.threadId===c.id);
   const status=actionStatus(chatRuns);
   const chatProgress=text('small',status||'\u00a0','action-status');chatProgress.title=status;title.append(chatProgress);
   b.append(icon,title);
   b.type='button';
   b.onclick=()=>{
    touching=false;helpChatId=null;
    selected=selected?.id===c.id?null:c;
    render();
   };
   const heading=text('div','','chat-heading');
   const pin=text('button','📌','pin-chat');
   pin.type='button';pin.id='pin-'+c.id;
   pin.title=c.pinned?'Открепить чат':'Закрепить чат';
   pin.setAttribute('aria-label',pin.title);pin.setAttribute('aria-pressed',String(Boolean(c.pinned)));
   pin.disabled=!ui.online;
   pin.onclick=async()=>{
    pin.disabled=true;
    try{await api('/api/pin',{threadId:c.id,pinned:!c.pinned});$('error').textContent='';await refresh()}
    catch(error){$('error').textContent=error.message;pin.disabled=false}
   };
   heading.append(b,pin);card.append(heading);
   const content=text('div','','chat-actions');content.id='actions-'+c.id;content.hidden=!expanded;
   if(expanded){
    content.append(renderModelHelp(c));
    content.append(...renderChatControls(c,chatRuns));
    content.append(renderModes(c, state.modes));
    for(const a of state.actions){
     content.append(renderActionRow(a,c,chatRuns.filter(r=>r.actionId===a.id)));
    }
   }
   card.append(content);$('chats').append(card);
  }
  if(!state.chats.length&&state.dataReady===false)$('chats').append(text('p','Чаты появятся автоматически, когда Codex предоставит данные.','muted'));
  if(focus)$(focus)?.focus({preventScroll:true});
 }
 $('runs').replaceChildren();
 const visibleIds = new Set(state.runs.map(run => run.requestId));
 openedPrompts = new Set([...openedPrompts].filter(id => visibleIds.has(id)));
 for (const id of prompts.keys()) {
  if (!visibleIds.has(id)) prompts.delete(id);
 }
 for (const r of state.runs) {
  const el=text('article','','run');
  el.append(text('strong',r.action?.label||r.actionId),text('p',r.chatTitle||'Чат'));
  const target=r.executionTarget;
  const model=target?.[0]==='gpt-6-astra'?'Astra':target?.[0];
  const effort=({xhigh:'Extra High',medium:'Medium',high:'High',low:'Low'})[target?.[1]]||target?.[1];
  el.append(text('p',target?'Модель запроса: '+model+' / '+effort:'Модель запроса пока не сохранена'));
  if (r.hasPrompt) el.append(renderPrompt(r.requestId));
  el.append(text('p',r.turnStatus==='interrupted'?'Остановлен в Desktop':names[r.phase||r.status]||r.status));
  if(r.error)el.append(text('p',r.error));
  const cancellation=r.cancelOperation;
  const cancelling=['requested','working'].includes(cancellation?.status);
  if(r.queuePaused)el.append(text('p','Очередь на паузе · автоматическое продолжение отключено'));
  if(cancelling)el.append(text('p',cancellation.kind==='stop'?'Останавливаем запрос…':'Удаляем из очереди…'));
  if(cancellation?.status==='failed')el.append(text('p','Отмена не подтверждена: '+cancellation.error));
  if(r.cancelUnavailable)el.append(text('p',r.cancelUnavailable));
  $('runs').append(el);
 }
 if(!state.runs.length)$('runs').textContent='Пока нет действий';
}
async function refresh(){
 if(loading)return;loading=true;
 try{
  const next=await api('/api/state');
  if(next.apiVersion!==3)throw Error('Сервер панели требует перезапуска: остановите прежний mise run start и запустите его снова.');
  state=next;
  if(selected&&state.dataReady!==false)selected=state.chats.find(c=>c.id===selected.id)||null;
  ui.online=state.dataReady!==false&&state.readiness?.ready!==false;
  const health=state.readiness;
  $('connection').textContent=health?(health.ready?'● ':'◌ ')+health.message:'◌ Проверка готовности требует перезапуска панели';
  $('connection').title='Связь с панелью установлена · '+new Date().toLocaleTimeString();
  $('connection').className=health?.ready?'ready':'not-ready';
  if(state.dataReady===false){
   dependencyNotice=true;
   $('error').textContent='Данные Codex пока недоступны. Панель повторит проверку автоматически.'+(state.lastUpdatedAt?' Показаны последние известные данные.':'');
  }else if(dependencyNotice){$('error').textContent='';dependencyNotice=false}
  $('login').hidden=true;render();
 }catch(e){
  ui.online=false;dependencyNotice=true;
  $('connection').textContent='○ Нет соединения с панелью · повтор через 5 с';
  $('connection').className='not-ready';$('error').textContent=e.message;detail();
 }finally{loading=false}
}
function renderPrompt(requestId) {
 const details = text('details', '');
 const content = text('p', '', 'request-prompt');
 details.open = openedPrompts.has(requestId);
 details.append(text('summary', 'Исходный запрос'), content);
 async function showPrompt() {
  content.textContent = 'Загружаем…';
  let result = prompts.get(requestId);
  if (!result) {
   result = api('/api/request/' + requestId);
   prompts.set(requestId, result);
  }
  try {
   content.textContent = (await result).prompt;
  } catch (error) {
   if (prompts.get(requestId) === result) prompts.delete(requestId);
   content.textContent = error.message;
  }
 }
 if (details.open) showPrompt();
 details.ontoggle = () => {
  if (!details.isConnected) return;
  if (details.open) {
   openedPrompts.add(requestId);
   showPrompt();
  } else {
   openedPrompts.delete(requestId);
  }
 };
 return details;
}

async function launch(actionId, threadId) {
 const key = threadId + '/' + actionId;
 const previous = pending.get(key);
 if (previous?.sending) return;
 const body = previous?.body ?? {threadId, actionId, requestId:makeId()};
 pending.set(key, {body, sending:true});
 try {
  await api('/api/run', body);
  pending.delete(key);
  $('error').textContent = '';
  await refresh();
 } catch (error) {
  pending.set(key, {body, sending:false});
  $('error').textContent = error.message + ' · При повторе используется тот же запрос.';
 }
}
function fullscreenElement(){
 return document.fullscreenElement||document.webkitFullscreenElement;
}
function syncFullscreen(){
 const active=Boolean(fullscreenElement());
 const button=$('fullscreen');
 button.textContent=active?'↙':'⛶';
 button.setAttribute('aria-pressed',String(active));
 button.title=active?'Выйти из полноэкранного режима':'На весь экран';
 button.setAttribute('aria-label',button.title);
}
function mount() {
 token = window.location.hash.slice(1) || window.sessionStorage.getItem('panel-key') || '';
 window.history.replaceState(null, '', window.location.pathname);
 if (token) window.sessionStorage.setItem('panel-key', token);
$('fullscreen').onclick=async()=>{
 try{
  if(fullscreenElement()){
   const exit=document.exitFullscreen||document.webkitExitFullscreen;
   await exit.call(document);
  }else{
   const root=document.documentElement;
   const enter=root.requestFullscreen||root.webkitRequestFullscreen;
   if(!enter){
    $('error').textContent='Этот браузер не поддерживает полноэкранный режим страницы.';
    return;
   }
   await enter.call(root);
  }
  syncFullscreen();
 }catch(error){
  $('error').textContent='Не удалось переключить полноэкранный режим: '+error.message;
 }
};
document.addEventListener('fullscreenchange',syncFullscreen);
document.addEventListener('webkitfullscreenchange',syncFullscreen);
syncFullscreen();
document.addEventListener('click',e=>{if(helpChatId&&!e.target.closest('.chat-help'))closeChatHelp()});
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&helpChatId){const id=helpChatId;closeChatHelp();$('help-'+id)?.focus()}});
$('connect').onclick=async()=>{try{await api('/api/pair',{code:$('key').value.trim()});token='';window.sessionStorage.removeItem('panel-key');$('key').value='';$('error').textContent='';await refresh()}catch(e){$('error').textContent=e.message}};$('chats').onpointerdown=()=>touching=true;window.addEventListener('pointerup',()=>{touching=false});window.addEventListener('pointercancel',()=>{touching=false});document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});window.addEventListener('online',refresh);setInterval(refresh,5000);refresh();
}
 return {mount, ui, refresh, renderActionRow, renderChatControls, renderModelHelp, closeChatHelp, renderModes};
}
