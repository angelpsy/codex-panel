import {canRecheckRequest, requestProblem, restorationProblem} from '../domain/action-status.mjs';

const problemText = {
 unknown:'Исход не подтверждён',
 attention:'Требует внимания',
 cancellation:'Отмена не подтверждена',
 restoration:'Не удалось вернуть модель',
};
const executionText = {
 waiting_for_chat:'Ожидает отправки', desktop_queued:'В очереди Desktop',
 queued:'В очереди Desktop', running:'Выполняется', cancelled:'Удалён из очереди',
 completed:'Ответ получен', completed_group:'Ответ получен',
 failed_restored:'Завершился с ошибкой', failed_group:'Завершился с ошибкой',
 needs_attention:'Требует проверки',
};
const turnText = {
 completed:'Ответ получен', interrupted:'Остановлен в Desktop', failed:'Завершился с ошибкой',
};
const cancelText = {
 requested:'Ожидает обработки', working:'Обрабатывается', failed:'Не подтверждена',
 deleted:'Удалён из очереди', stopped:'Остановлен в Desktop',
};
const efforts = {low:'Light',medium:'Medium',high:'High',xhigh:'Extra High'};
const date = seconds => new Date(seconds * 1000).toLocaleString('ru-RU');

export function createRequestDialog({document, store, commands, renderPanel}){
 const byId = id => document.getElementById(id);
 const dialog = byId('request-dialog');
 let context = null;
 let pending = null;
 let feedback = '';
 let choiceKey = '';
 let detailKey = '';
 const reviewed = new Map();

 function text(tag, value, className){
  const node = document.createElement(tag);
  node.textContent = value;
  if(className)node.className = className;
  return node;
 }

 function problemVersion(run){
  return JSON.stringify([requestProblem(run),run.status,run.phase,run.error,run.cancelOperation?.operationId,
   run.cancelOperation?.status,run.cancelOperation?.error,run.turnStatus]);
 }

 function problems(runs){
  return runs.filter(run=>requestProblem(run)&&reviewed.get(run.requestId)!==problemVersion(run))
   .sort((a,b)=>(b.createdAt||0)-(a.createdAt||0));
 }

 function currentRuns(){
  return store.state.snapshot?.runs.filter(run=>run.threadId===context.threadId&&run.actionId===context.actionId) ?? [];
 }

 function controls(run){
  return {
   recheck:canRecheckRequest(run),
   cancel:Boolean(run&&!run.terminal&&['delete','stop'].includes(run.cancelKind)&&
    !['requested','working'].includes(run.cancelOperation?.status)),
   review:Boolean(run?.requestId&&requestProblem(run)&&
    (run.terminal||(run.status==='needs_attention'&&!run.phase&&!run.cancelKind))),
  };
 }

 function renderDetails(run){
  const info = byId('request-dialog-details');
  if(!run){
   info.replaceChildren(text('p','Запрос больше не виден в текущем списке. Его можно проверить в Codex Desktop.'));
   return;
  }
  const facts = text('dl','','request-facts');
  function fact(label, value){
   facts.append(text('dt',label),text('dd',value));
  }
  const problem = requestProblem(run);
  fact('Выполнение',turnText[run.turnStatus]||executionText[run.status]||'Состояние уточняется');
  if(run.cancelOperation){
   fact('Отмена',cancelText[run.cancelOperation.status]||'Состояние уточняется');
  }
  if(restorationProblem(run))fact('Возврат модели','Не подтверждён');
  if(run.queuePaused)fact('Очередь','На паузе. Для продолжения нужна отдельная команда.');
  if(run.executionTarget?.length===2){
   const [model, effort] = run.executionTarget;
   fact('Модель запроса',model+' / '+(efforts[effort]||effort));
  }
  if(run.createdAt)fact('Создан',date(run.createdAt));
  if(run.cancelOperation?.finishedAt)fact('Проверка отмены',date(run.cancelOperation.finishedAt));

  const descriptions = {
   unknown:'Desktop пока не подтвердил, был ли этот запрос выполнен или удалён. Можно сверить очередь и историю.',
   attention:canRecheckRequest(run)
    ? 'Обработка остановилась. Проверьте состояние этого запроса в Desktop.'
    : 'Обработка остановилась. Откройте чат на Mac, чтобы проверить, что произошло.',
   cancellation:'Панель не получила подтверждения отмены. Состояние выполнения показано отдельно.',
   restoration:'Панель не смогла вернуть настройки модели после завершения работы. Текущий режим можно проверить в Desktop.',
  };
  info.replaceChildren();
  if(problem)info.append(text('p',descriptions[problem],'request-issue'));
  info.append(facts);
  if(run.cancelUnavailable&&!run.cancelKind)info.append(text('p',run.cancelUnavailable,'muted'));

  const notes = [];
  if(run.error)notes.push(restorationProblem(run)?'Возврат модели — '+run.error:run.error);
  if(run.cancelOperation?.error&&run.cancelOperation.status==='failed'){
   notes.push('Отмена — '+run.cancelOperation.error);
  }
  if(notes.length||run.requestId){
   const details = text('details','');
   details.append(text('summary','Подробности'));
   for(const note of notes)details.append(text('p',note,'request-note'));
   if(run.requestId)details.append(text('p','ID запроса · '+run.requestId,'request-id'));
   if(run.cancelOperation?.operationId){
    details.append(text('p','ID отмены · '+run.cancelOperation.operationId,'request-id'));
   }
   info.append(details);
  }
 }

 function render(){
  if(!context)return;
  const runs = currentRuns();
  const run = runs.find(row=>row.requestId===context.requestId);
  const choices = problems(runs).filter(row=>row.requestId);
  if(context.requestId&&!choices.some(row=>row.requestId===context.requestId)){
   choices.unshift(run??{requestId:context.requestId});
  }
  const picker = byId('request-dialog-picker');
  const options = choices.map(row=>[row.requestId,
   [row.createdAt?date(row.createdAt):'',problemText[requestProblem(row)]||'Текущий исход',row.requestId.slice(0,8)]
    .filter(Boolean).join(' · ')]);
  const nextChoiceKey = JSON.stringify(options);
  if(nextChoiceKey!==choiceKey){
   picker.replaceChildren(...options.map(([id,label])=>{
    const option=text('option',label);
    option.value=id;
    return option;
   }));
   choiceKey=nextChoiceKey;
  }
  if(picker.value!==context.requestId)picker.value=context.requestId||'';
  byId('request-dialog-picker-label').hidden=options.length<2;
  picker.disabled=Boolean(pending);

  const nextDetailKey=JSON.stringify(run??null);
  if(nextDetailKey!==detailKey){
   renderDetails(run);
   detailKey=nextDetailKey;
  }
  const state=store.state;
  const online=!state.disconnected&&!state.login&&state.snapshot?.dataReady!==false;
  const now=state.snapshot?.lastUpdatedAt;
  byId('request-dialog-updated').textContent=now
   ? (online?'Данные Desktop обновлены ':'Последние данные Desktop от ')+date(now)
   : '';
  byId('request-dialog-feedback').textContent=feedback||
   (!online?'Для команд нужно соединение с панелью и Desktop.':
    !state.ui.online?'Управление на Mac пока недоступно.':'');
  const available=controls(run);
  const recheck=byId('request-dialog-recheck');
  recheck.hidden=!available.recheck;
  recheck.disabled=!online||Boolean(pending);
  recheck.textContent=pending==='recheck'?'Проверяем…':'Проверить в Desktop';
  const cancel=byId('request-dialog-cancel');
  cancel.hidden=!available.cancel;
  cancel.disabled=!online||!state.ui.online||state.ui.modeSwitch||Boolean(pending);
  cancel.textContent=run?.cancelKind==='stop'?'Остановить этот запрос':'Удалить этот запрос из очереди';
  byId('request-dialog-open').disabled=!online||!state.ui.online||state.ui.modeSwitch||Boolean(pending);
  byId('request-dialog-review').hidden=!available.review;
  byId('request-dialog-review').disabled=Boolean(pending);
 }

 function close(){
  if(!context)return;
  const id=context.triggerId;
  context=null;
  pending=null;
  feedback='';
  if(dialog.open)dialog.close();
  if(id)byId(id)?.focus?.({preventScroll:true});
 }

 function open(chat, action, requestId, triggerId){
  if(dialog.open)return;
  context={threadId:chat.id,actionId:action.id,requestId,triggerId};
  choiceKey=detailKey='';
  byId('request-dialog-title').textContent=action.label;
  byId('request-dialog-chat').textContent=chat.title||'Чат';
  render();
  dialog.showModal();
 }

 async function runCommand(kind){
  const owner=context;
  if(!owner||pending||byId('request-dialog-'+kind).disabled)return;
  const run=currentRuns().find(row=>row.requestId===owner.requestId);
  if(kind!=='open'&&!controls(run)[kind])return;
  pending=kind;
  feedback='';
  render();
  const ok=await commands[kind](kind==='open'?owner.threadId:run);
  if(context!==owner)return;
  pending=null;
  feedback=ok&&kind==='open'?'Чат открыт на Mac.':
   store.state.error||(ok?'Состояние запроса обновлено.':'Не удалось выполнить команду.');
  render();
 }

 function mount(){
  byId('request-dialog-close').onclick=close;
  dialog.oncancel=event=>{event.preventDefault();close()};
  dialog.onclick=event=>{if(event.target===dialog)close()};
  byId('request-dialog-picker').onchange=event=>{
   if(!context||pending)return;
   context={...context,requestId:event.target.value};
   feedback='';
   render();
  };
  for(const kind of ['recheck','open','cancel']){
   byId('request-dialog-'+kind).onclick=()=>runCommand(kind);
  }
  byId('request-dialog-review').onclick=()=>{
   if(!context||pending)return;
   const run=currentRuns().find(row=>row.requestId===context.requestId);
   if(!controls(run).review)return;
   reviewed.set(run.requestId,problemVersion(run));
   const next=problems(currentRuns())[0];
   if(next){
    context={...context,requestId:next.requestId};
    feedback='';
    renderPanel();
   }else{
    renderPanel();
    close();
   }
  };
 }

 function unmount(){
  close();
  dialog.oncancel=dialog.onclick=null;
  for(const name of ['close','recheck','open','cancel','review'])byId('request-dialog-'+name).onclick=null;
  byId('request-dialog-picker').onchange=null;
 }

 return {open, render, problems, mount, unmount};
}
