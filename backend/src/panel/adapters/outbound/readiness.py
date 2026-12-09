"""Read a passive Hammerspoon readiness report."""
import json
from pathlib import Path
import time


def observe_readiness():
    path=Path.home()/'.hammerspoon/codex-panel-health.json'
    try:
        report=json.loads(path.read_text())
        timestamp=report['time']
        if type(timestamp) not in (int,float) or report.get('version')!=1:
            raise ValueError('Invalid health report')
        age=time.time()-timestamp
        if not 0 <= age <= 15:
            return {'ready':False,'code':'stale','message':'Hammerspoon не отвечает','checkedAt':timestamp}
        if report.get('error'):
            return {'ready':False,'code':'probe_error','message':'Ошибка проверки Hammerspoon','checkedAt':timestamp}
        checks=[
            ('adapterReady',True,'adapter','Модуль Hammerspoon требует Reload Config'),
            ('desktopRunning',True,'desktop','Desktop закрыт'),
            ('accessibility',True,'accessibility','Нет разрешения Accessibility'),
            ('windowAvailable',True,'window','Окно Codex недоступно'),
            ('secureInput',False,'secure_input','Защищённый ввод блокирует управление'),
            ('modifiersHeld',False,'modifiers','Ожидаем отпускания клавиш'),
        ]
        for field,expected,code,message in checks:
            if type(report.get(field)) is not bool:
                raise ValueError('Incomplete health report')
            if report[field]!=expected:
                return {'ready':False,'code':code,'message':message,'checkedAt':timestamp}
        return {'ready':True,'code':'ready','message':'Desktop и Hammerspoon готовы','checkedAt':timestamp}
    except FileNotFoundError:
        return {'ready':False,'code':'missing','message':'Нет отчёта Hammerspoon · выполните Reload Config'}
    except (OSError,ValueError,KeyError,TypeError):
        return {'ready':False,'code':'unavailable','message':'Состояние Hammerspoon недоступно'}
