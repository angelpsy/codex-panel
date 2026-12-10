import {actionStatus, actionRequests, requestProblem} from '../domain/action-status.mjs';
import {createFullscreen} from '../adapters/browser.mjs';
import {createRequestDialog} from './request-dialog.mjs';

export function createPanelView({
 document = globalThis.document,
 window = globalThis.window,
 fullscreen = createFullscreen(document),
 store,
 commands,
 confirm = message => globalThis.confirm(message),
}) {
 const ui = store.state.ui;
 let selected = null;
 let touching = false;
 let helpChatId = null;
 let generation = 0;
 let openedPrompts = new Set();
 const requestDialog=createRequestDialog({document,store,commands,renderPanel:render});
const $=id=>document.getElementById(id),names={waiting_for_chat:'Ожидает отправки группы в Desktop',desktop_queued:'В очереди Desktop',group_finishing:'Ответ получен · ждём завершения группы',completed_group:'Группа завершена',failed_group:'Группа завершена с ошибкой',opening:'Открываем чат',capturing:'Запоминаем исходные настройки',switching:'Выбираем модель действия',enqueueing:'Отправляем промпт',queued:'Ожидаем запуска в Desktop',turn_finished:'Ответ получен',opening_for_restore:'Открываем чат для возврата',settings_ready:'Extra High уже выбран',settings_preserved:'Extra High сохранён',restoring:'Возвращаем Astra / Medium',completed:'Готово · Astra / Medium восстановлен',failed_restored:'Действие не завершено · Astra / Medium восстановлен',needs_attention:'Требуется внимание',outcome_unknown:'Исход не подтверждён',running:'Выполняется',cancelled:'Удалён из очереди · не выполнялся'};
function text(tag, value, cls) {
 const element = document.createElement(tag);
 element.textContent = value;
 if (cls) element.className = cls;
 return element;
}
function renderActionRow(a,c,runs){
 const problems=requestDialog.problems(runs);
 const problem=problems[0];
 const {active,target,cancelling}=actionRequests(runs.filter(run=>!requestProblem(run)||problems.includes(run)));
 const row=text('div','','action-row');row.setAttribute('role','group');row.setAttribute('aria-label',a.label);
 if(active.length||cancelling)row.classList.add('has-activity');
 if(problem)row.classList.add('outcome-unconfirmed');
 const main=text('div','','action-launch');main.id='action-'+c.id+'-'+a.id;
 const openProblem=(event,returnFocus=main.id+'-preset')=>{
  event?.stopPropagation();
  requestDialog.open(c,a,problem.requestId,returnFocus);
 };
 if(problem)row.onclick=event=>openProblem(event);
 main.disabled=!problem&&(!ui.online||ui.modeSwitch);
 if(problem)main.setAttribute('aria-haspopup','dialog');
 main.setAttribute('aria-label',(problem?'Разобрать запрос: ':active.length?'Добавить ещё один запрос: ':'Запустить: ')+a.label);
 main.append(text('span',a.label,'action-label'));
 const meta=text('span','','action-meta');meta.setAttribute('aria-live','polite');
 const latest=[...runs].sort((a,b)=>(b.createdAt||0)-(a.createdAt||0))[0];
 const activity=actionStatus(active);
 let caption=activity||a.model+' / '+a.effort;
 if(active.length&&active.every(r=>r.status==='group_finishing'))caption='Ответ получен · завершаем группу';
 const issue=requestProblem(problem);
 if(issue==='unknown')caption='Исход не подтверждён · подробнее';
 else if(issue==='cancellation')caption='Отмена не подтверждена · подробнее';
 else if(issue==='restoration')caption='Не удалось вернуть модель · подробнее';
 else if(problem)caption='Требует внимания · подробнее';
 else if(cancelling)caption=cancelling.cancelOperation.kind==='stop'?'Останавливаем…':'Удаляем из очереди…';
 else if(latest?.status==='cancelled'&&!active.length)caption='Удалён из очереди';
 else if(latest?.cancelOperation?.status==='stopped'&&!active.length)caption='Остановлен · очередь на паузе';
 if(cancelling||active.some(r=>r.cancelKind==='stop'||r.status==='running'))meta.append(text('span','','spinner'));
 meta.append(text('span',caption,'action-meta-text'));meta.title=caption;
 main.append(meta);
 const zones=text('div','','action-zones');
 for(const changeModel of [true,false]){
  const label=changeModel?'Со сменой модели':'Текущая модель';
  const button=text('button',label,'action-zone');button.type='button';
  button.id=main.id+(changeModel?'-preset':'-current');
  button.disabled=main.disabled;
  button.title=problem?'Показать сведения о запросе':label;
  button.setAttribute('aria-label',(problem?'Разобрать запрос: ':label+': ')+a.label);
  if(problem)button.setAttribute('aria-haspopup','dialog');
  button.onclick=event=>problem?openProblem(event,button.id):commands.launch(a.id,c.id,changeModel);
  zones.append(button);
 }
 main.append(zones);
 row.append(main);
 const cancel=text('button','','action-cancel');cancel.type='button';cancel.id='cancel-action-'+c.id+'-'+a.id;
 if(problem){
  cancel.textContent='?';cancel.title='Показать сведения о запросе';
  cancel.setAttribute('aria-label',cancel.title+': '+a.label);cancel.setAttribute('aria-haspopup','dialog');
  cancel.onclick=event=>openProblem(event,cancel.id);
 }else if(target){
  const stop=(target.cancelKind||target.cancelOperation?.kind)==='stop';
  const label=(stop?'Остановить текущий запрос: ':'Удалить ближайший запрос из очереди: ')+a.label;
  cancel.title=label;cancel.setAttribute('aria-label',label);
  cancel.textContent=stop?'■':'×';cancel.disabled=!ui.online||ui.modeSwitch||Boolean(cancelling);
  if(cancelling){cancel.textContent='';cancel.append(text('span','','spinner'))}
  cancel.onclick=async()=>{
   cancel.disabled=true;
   if (!await commands.cancel(target)) cancel.disabled=!ui.online||ui.modeSwitch;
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
 open.onclick=()=>commands.open(c.id);
 const unpause=text('button','▶');unpause.type='button';unpause.id='unpause-'+c.id;
 unpause.disabled=unavailable||!paused||c.status!=='idle'||waiting||cancelling;
 unpause.title=paused?'Снять паузу панели после очистки очереди':'Пауза панели не установлена';
 unpause.setAttribute('aria-label','Снять паузу панели');
 unpause.onclick=()=>{unpause.disabled=true;return commands.releasePause(c.id)};
 const retry=text('button','↻');retry.type='button';retry.id='retry-queue-'+c.id;
 retry.title='Продолжить отправку ожидающих запросов панели';retry.setAttribute('aria-label',retry.title);
 retry.disabled=unavailable||!waiting||paused||cancelling;
 retry.onclick=()=>commands.retry(c.id);
 const clear=text('button','⌫');clear.type='button';clear.id='clear-queue-'+c.id;
 clear.title='Очистить ещё не отправленные запросы панели';clear.setAttribute('aria-label',clear.title);
 clear.disabled=unavailable||!waiting||cancelling;
 clear.onclick=()=>{if(confirm('Удалить ещё не отправленные запросы этого чата из очереди панели?'))commands.clear(c.id)};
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
     button.onclick=()=>commands.mode(c.id,id);
     modes.append(button);
    }
    return modes;
}
function render(){
 const state = store.state.snapshot;
 if (!state) return;
 if(!touching){
  const focus=document.activeElement?.id;
  $('chats').replaceChildren();
  for(const c of state.chats){
   const expanded=selected===c.id;
   const card=text('div','','chat-card');
   const b=text('button','','chat');b.id='chat-'+c.id;
   b.setAttribute('aria-expanded',String(expanded));b.setAttribute('aria-controls','actions-'+c.id);
   const stale=state.dataReady===false;
   const icon=text('span',stale?'?':c.status==='busy'?'':'○',!stale&&c.status==='busy'?'status-icon spinner':'status-icon');icon.setAttribute('role','img');icon.setAttribute('aria-label',stale?'Статус пока неизвестен':c.status==='busy'?'Чат занят':'Свободен');
   const title=text('span',c.title,'chat-title');
   const chatRuns=state.runs.filter(r=>r.threadId===c.id);
   const problems=requestDialog.problems(chatRuns);
   const status=actionStatus(chatRuns.filter(run=>!requestProblem(run)||problems.includes(run)));
   const chatProgress=text('small',status||'\u00a0','action-status');chatProgress.title=status;title.append(chatProgress);
   b.append(icon,title);
   b.type='button';
   b.onclick=()=>{
    touching=false;helpChatId=null;
    selected=selected===c.id?null:c.id;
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
    if (!await commands.pin(c.id, !c.pinned)) pin.disabled=false;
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
 commands.retainDetails(visibleIds);
 for (const r of state.runs) {
  const el=text('article','','run');
  el.append(text('strong',r.action?.label||r.actionId),text('p',r.chatTitle||'Чат'));
  const target=r.executionTarget;
  const model=target?.[0]==='gpt-6-astra'?'Astra':target?.[0];
  const effort=({xhigh:'Extra High',medium:'Medium',high:'High',low:'Low'})[target?.[1]]||target?.[1];
  el.append(text('p',r.changeModel===false?'Без смены модели · текущие настройки Desktop':target?'Модель запроса: '+model+' / '+effort:'Модель запроса пока не сохранена'));
  if (r.hasPrompt) el.append(renderPrompt(r.requestId));
  el.append(text('p',r.turnStatus==='interrupted'?'Остановлен в Desktop':names[r.phase||r.status]||r.status));
  if(r.requestId&&r.threadId&&requestProblem(r)){
   const review=text('button','Разобрать запрос');
   review.type='button';review.id='inspect-'+r.requestId;review.setAttribute('aria-haspopup','dialog');
   review.onclick=()=>requestDialog.open({id:r.threadId,title:r.chatTitle},
    {id:r.actionId,label:r.action?.label||r.actionId},r.requestId,review.id);
   el.append(review);
  }
  if(r.error)el.append(text('p',r.error));
  const cancellation=r.cancelOperation;
  const cancelling=['requested','working'].includes(cancellation?.status);
  if(r.queuePaused)el.append(text('p','Очередь на паузе · автоматическое продолжение отключено'));
  if(cancelling)el.append(text('p',cancellation.kind==='stop'?'Останавливаем запрос…':'Удаляем из очереди…'));
  if(cancellation?.status==='failed'&&r.status!=='cancelled')el.append(text('p','Отмена не подтверждена: '+cancellation.error));
  if(r.cancelUnavailable)el.append(text('p',r.cancelUnavailable));
  $('runs').append(el);
 }
 if(!state.runs.length)$('runs').textContent='Пока нет действий';
 requestDialog.render();
}
function updateScreen(state, update) {
 $('error').textContent = state.error;
 $('login').hidden = !state.login;
 if (update === 'snapshot' || update === 'connection') {
  const connection = $('connection');
  if (state.disconnected) {
   connection.textContent = '○ Нет соединения с панелью · повтор через 5 с';
   connection.className = 'not-ready';
  } else {
   const health = state.snapshot.readiness;
   connection.textContent = health ? (health.ready?'● ':'◌ ') + health.message
    : '◌ Проверка готовности требует перезапуска панели';
   connection.title = 'Связь с панелью установлена · ' + state.connectedAt.toLocaleTimeString();
   connection.className = health?.ready ? 'ready' : 'not-ready';
   if (state.snapshot.dataReady !== false && !state.snapshot.chats.some(c => c.id === selected)) {
    selected = null;
   }
  }
 }
 if (update !== 'feedback') render();
 else requestDialog.render();
}
function renderPrompt(requestId) {
 const details = text('details', '');
 const content = text('p', '', 'request-prompt');
 details.open = openedPrompts.has(requestId);
 details.append(text('summary', 'Исходный запрос'), content);
 async function showPrompt() {
  content.textContent = 'Загружаем…';
  const viewGeneration = generation;
  try {
   const prompt = await commands.prompt(requestId);
   if (viewGeneration === generation && prompt !== undefined && details.isConnected !== false) {
    content.textContent = prompt;
   }
  } catch (error) {
   if (viewGeneration === generation && details.isConnected !== false) content.textContent = error.message;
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

function syncFullscreen(){
 const active=fullscreen.active();
 const button=$('fullscreen');
 button.textContent=active?'↙':'⛶';
 button.setAttribute('aria-pressed',String(active));
 button.title=active?'Выйти из полноэкранного режима':'На весь экран';
 button.setAttribute('aria-label',button.title);
}
let cleanup = [];
function unmount() {
 generation++;
 touching=false;
 for (const dispose of cleanup.splice(0)) dispose();
}
function listen(target, event, handler) {
 target.addEventListener(event, handler);
 cleanup.push(()=>target.removeEventListener(event, handler));
}
function mount() {
 unmount();
 requestDialog.mount();
 cleanup.push(requestDialog.unmount,store.subscribe(updateScreen));
 if (store.state.snapshot || store.state.disconnected) {
  updateScreen(store.state, store.state.disconnected ? 'connection' : 'snapshot');
 }
$('fullscreen').onclick=async()=>{
 const mountedGeneration=generation;
 try{
  const supported = await fullscreen.toggle();
  if (!supported && mountedGeneration === generation) {
   store.setError('Этот браузер не поддерживает полноэкранный режим страницы.');
   return;
  }
  if(mountedGeneration===generation)syncFullscreen();
 }catch(error){
  if(mountedGeneration===generation)store.setError('Не удалось переключить полноэкранный режим: '+error.message);
 }
};
cleanup.push(fullscreen.subscribe(syncFullscreen));
syncFullscreen();
listen(document,'click',e=>{if(helpChatId&&!e.target.closest('.chat-help'))closeChatHelp()});
listen(document,'keydown',e=>{if(e.key==='Escape'&&helpChatId){const id=helpChatId;closeChatHelp();$('help-'+id)?.focus()}});
 $('connect').onclick=async()=>{
  if (await commands.pair($('key').value.trim())) $('key').value='';
 };
 $('chats').onpointerdown=()=>touching=true;
 listen(window,'pointerup',()=>{touching=false});
 listen(window,'pointercancel',()=>{touching=false});
 cleanup.push(()=>{
  for(const id of ['fullscreen','connect']) $(id).onclick=null;
  $('chats').onpointerdown=null;
 });
}
 return {mount, unmount, renderActionRow, renderChatControls, renderModelHelp, closeChatHelp, renderModes};
}
