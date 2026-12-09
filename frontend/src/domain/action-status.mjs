export function actionStatus(runs){
 const queued=runs.filter(r=>['waiting_for_chat','desktop_queued','queued'].includes(r.status)).length;
 const running=runs.filter(r=>!r.terminal&&!['waiting_for_chat','desktop_queued','queued','needs_attention'].includes(r.status)).length;
 const unknown=runs.filter(outcomeUnconfirmed).length;
 const errors=runs.filter(r=>r.status==='needs_attention'&&!outcomeUnconfirmed(r)).length;
 return [queued?'В очереди: '+queued:'',running?'Выполняется: '+running:'',unknown?'Исход не подтверждён'+(unknown>1?': '+unknown:''):'',errors?'Требует внимания: '+errors:''].filter(Boolean).join(' · ');
}
export function actionRequests(runs){
 const active=runs.filter(r=>!r.terminal);
 const cancelling=runs.find(r=>['requested','working'].includes(r.cancelOperation?.status));
 const candidates=active.filter(r=>r.cancelKind).sort((a,b)=>(a.createdAt||0)-(b.createdAt||0));
 const target=cancelling||candidates.find(r=>r.cancelKind==='stop')||candidates[0];
 return {active,target,cancelling};
}

export function outcomeUnconfirmed(run){
 return !run.terminal && run.phase==='outcome_unknown' && Boolean(run.requestId && run.threadId);
}
