"""Thread pools and Desktop UI ownership for the panel runtime."""

class ThreadWorkers:
    poll_interval = .25

    def __init__(self, tasks, ui):
        self.tasks, self.ui = tasks, ui

    def busy(self, thread): return self.tasks.busy('queue', thread)
    def reap(self): pass

    def start(self, work, worker):
        return self.tasks.submit('queue', work.thread_id, worker, work)

    def stop_admitting(self):
        self.tasks.stop_admitting()
        self.ui.stop_admitting()

    def join(self):
        self.tasks.join()
        self.ui.wait_idle()
