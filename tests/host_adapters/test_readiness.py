import json
import unittest
from unittest.mock import patch
from fixtures.panel_runtime import SQLitePanelTestCase
from panel.adapters.outbound import readiness


class ReadinessTests(SQLitePanelTestCase):
    def check(self, **changes):
        report=dict(version=1,time=100,adapterReady=True,desktopRunning=True,
                    accessibility=True,windowAvailable=True,secureInput=False,modifiersHeld=False)
        report.update(changes)
        with patch.object(readiness.Path,'read_text',return_value=json.dumps(report)), patch.object(readiness.time,'time',return_value=105):
            return self.app.queries.readiness()

    def test_recent_report_is_ready(self):
        self.assertTrue(self.check()['ready'])

    def test_stale_report_never_reports_ready(self):
        self.assertEqual(self.check(time=80)['code'],'stale')

    def test_missing_report_requests_reload(self):
        with patch.object(readiness.Path,'read_text',side_effect=FileNotFoundError):
            self.assertEqual(self.app.queries.readiness()['code'],'missing')

    def test_each_blocker_is_explained(self):
        for field,value,code in [('adapterReady',False,'adapter'),('desktopRunning',False,'desktop'),
                                 ('accessibility',False,'accessibility'),('windowAvailable',False,'window'),
                                 ('secureInput',True,'secure_input'),('modifiersHeld',True,'modifiers')]:
            with self.subTest(field=field):
                self.assertEqual(self.check(**{field:value})['code'],code)

    def test_malformed_report_is_unavailable(self):
        self.assertEqual(self.check(accessibility='yes')['code'],'unavailable')
