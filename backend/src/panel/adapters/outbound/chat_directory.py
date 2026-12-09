"""Read-only projection of ordinary chats from Codex Desktop."""
from panel.adapters.outbound import codex_data
from panel.modules.chats.application import ChatMetadata
from panel.modules.shared.errors import ChatNotFound

ORDINARY_CHAT = "archived=0 and source='vscode' and thread_source in ('user','agent_created_thread')"


class ChatDirectory:
    def __init__(self, query):
        self.query = query

    def metadata(self, tid):
        rows=self.query('state_5.sqlite',"select id,coalesce(nullif(trim(name),''),'Без названия') as title,model,reasoning_effort from threads where id=? and "+ORDINARY_CHAT,(tid,))
        if not rows: raise ChatNotFound('Чат не найден')
        row = rows[0]
        return ChatMetadata(row['id'], row.get('title'), row.get('model'), row.get('reasoning_effort'))

    def recent_ids(self, selection):
        pins = selection.pinned_first
        priority=''
        if pins:
            priority='case id '+ ' '.join('when ? then '+str(index) for index in range(len(pins)))+' else '+str(len(pins))+' end,'
        ids=self.query('state_5.sqlite', 'select id from threads where '+ORDINARY_CHAT+
                  ' order by '+priority+' coalesce(nullif(recency_at_ms,0),nullif(recency_at,0)*1000,updated_at*1000) desc,id limit ?', (*pins, selection.limit))
        return [row['id'] for row in ids]

    def active(self, thread):
        return bool(codex_data.active_turn(self.query, thread))

    def queued(self, thread):
        return bool(codex_data.queued_items(self.query, thread))

    def title(self, thread):
        rows = self.query('state_5.sqlite',
            "select coalesce(nullif(trim(name),''),'Без названия') as title from threads where id=?", (thread,))
        return rows[0]['title'] if rows else 'Чат недоступен'
