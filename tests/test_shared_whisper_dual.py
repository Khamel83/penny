"""Synthetic dual-lane safety tests; no model is loaded."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from shared_whisper.dual import (MAX_PEAK_BYTES, DualLaneSupervisor, Registry,
                                 SharedGuard, SingleLaneFallback, benchmark)
from shared_whisper.protocol import ClientKind, WhisperBusy
from shared_whisper.server import build_supervisor_from_environment, create_app
from shared_whisper.supervisor import SharedWhisperSupervisor


def receipt(tmp_path, **overrides):
    data = {'kind': 'c1_concurrent_peak', 'verified': True, 'primary_model': 'primary',
            'secondary_model': 'secondary', 'secondary_revision': 'rev',
            'peak_bytes': MAX_PEAK_BYTES - 1, 'minimum_free_percent': 20, **overrides}
    path = tmp_path / 'c1.json'
    path.write_text(json.dumps(data))
    return path


def test_memory_evidence_is_required(tmp_path):
    assert benchmark(receipt(tmp_path), 'primary')['secondary_model'] == 'secondary'
    with pytest.raises(ValueError):
        benchmark(receipt(tmp_path, peak_bytes=MAX_PEAK_BYTES), 'primary')
    with pytest.raises(ValueError):
        benchmark(receipt(tmp_path, minimum_free_percent=19), 'primary')
    with pytest.raises(ValueError):
        benchmark(receipt(tmp_path, secondary_model='auto'), 'primary')


def test_guard_ignores_only_live_owned_workers():
    class Worker:
        pid = 123
        def is_alive(self): return True
        def terminate(self): pass
    class Guard:
        def large_owner_lines(self): return ['123 Penny Shared Whisper Worker']
        def pressure_high(self): return False
    registry = Registry()
    worker = registry.wrap_factory(Worker)()
    guard = SharedGuard(Guard(), registry)
    assert guard.large_owner_state() == 'absent'
    worker.terminate()
    assert guard.large_owner_state() == 'present'


class Lane:
    def __init__(self):
        self.started = threading.Event()
        self.released = threading.Event()
        self.preemptions = 0
        self.client = None
    def _start_job(self, client, **kwargs):
        self.client = client
        self.started.set()
        return object()
    def _wait_for_job(self, job):
        self.released.wait(3)
        return SimpleNamespace(model_id='secondary')
    def handle_request(self, client, **kwargs): return 'penny'
    def preempt_non_penny(self):
        self.preemptions += 1
        self.released.set()
        return True
    def status(self): return {'healthy': True, 'active_client': self.client.value if self.client else None, 'worker_count': 0}
    def expire_idle(self): return False


class Guard:
    def __init__(self): self.high = False
    def pressure_high(self): return self.high


def test_two_lanes_and_penny_preemption():
    primary, secondary, guard = Lane(), Lane(), Guard()
    dual = DualLaneSupervisor(primary, secondary, guard, 'primary', 'secondary')
    try:
        results = []
        threads = [threading.Thread(target=lambda lane=lane: results.append(dual.handle_request(
            ClientKind.ATLAS, audio_path='fake', options={'_lane': lane}))) for lane in ('primary', 'secondary')]
        for thread in threads:
            thread.start()
        assert primary.started.wait(1) and secondary.started.wait(1)
        assert dual.status()['max_concurrent'] == 2
        assert dual.handle_request(ClientKind.PENNY, audio_path='fake', options={}) == 'penny'
        assert secondary.preemptions == 1
        primary.released.set()
        for thread in threads:
            thread.join(2)
        assert len(results) == 2
    finally:
        dual.close()


def test_pressure_blocks_and_interrupts_replaceable_work():
    primary, secondary, guard = Lane(), Lane(), Guard()
    dual = DualLaneSupervisor(primary, secondary, guard, 'primary', 'secondary')
    try:
        guard.high = True
        with pytest.raises(Exception, match='memory_pressure'):
            dual.handle_request(ClientKind.ATLAS, audio_path='fake', options={})
        deadline = time.monotonic() + 2.5
        while secondary.preemptions == 0 and time.monotonic() < deadline:
            time.sleep(.02)
        assert secondary.preemptions > 0 and primary.preemptions > 0
    finally:
        dual.close()


def test_second_penny_request_cannot_release_first_priority():
    class BusyPenny(Lane):
        def __init__(self):
            super().__init__()
            self.calls = 0
        def handle_request(self, client, **kwargs):
            self.calls += 1
            if self.calls > 1:
                raise WhisperBusy()
            self.started.set()
            self.released.wait(2)
            return 'penny'
    primary, secondary = BusyPenny(), Lane()
    dual = DualLaneSupervisor(primary, secondary, Guard(), 'primary', 'secondary')
    thread = threading.Thread(target=lambda: dual.handle_request(ClientKind.PENNY, audio_path='fake', options={}))
    try:
        thread.start()
        assert primary.started.wait(1)
        with pytest.raises(WhisperBusy):
            dual.handle_request(ClientKind.PENNY, audio_path='fake', options={})
        with pytest.raises(WhisperBusy, match='penny_has_priority'):
            dual.handle_request(ClientKind.ATLAS, audio_path='fake', options={'_lane': 'secondary'})
    finally:
        primary.released.set()
        thread.join(2)
        dual.close()


def test_default_single_and_bad_proof_keep_service_available(monkeypatch, tmp_path):
    monkeypatch.delenv('PENNY_SHARED_DUAL_LANE_ENABLED', raising=False)
    single = build_supervisor_from_environment()
    assert isinstance(single, SharedWhisperSupervisor)
    monkeypatch.setenv('PENNY_SHARED_DUAL_LANE_ENABLED', '1')
    monkeypatch.setenv('PENNY_SHARED_DUAL_RECEIPT', str(tmp_path / 'missing'))
    fallback = build_supervisor_from_environment()
    assert isinstance(fallback, SingleLaneFallback) and not fallback.supports_lanes


def test_http_lane_validation_and_health():
    class Fake:
        supports_lanes = True
        lane_models = {'primary': 'primary', 'secondary': 'secondary'}
        def status(self): return {'healthy': True, 'max_concurrent': 2, 'active_client': None}
        def expire_idle(self): pass
    app = create_app(Fake(), auth_token='secret', model_id='primary')
    client = app.test_client()
    assert client.get('/health').json['max_concurrent'] == 2
    headers = {'Authorization': 'Bearer secret', 'X-Whisper-Client': 'backfill', 'X-Whisper-Lane': 'secondary'}
    assert client.post('/v1/audio/transcriptions', headers=headers, data={'model': 'auto'}).status_code == 400
    headers['X-Whisper-Client'] = 'penny'
    assert client.post('/v1/audio/transcriptions', headers=headers, data={'model': 'secondary'}).status_code == 400


def test_actual_supervisors_preempt_replaceable_lanes(tmp_path):
    import queue
    from shared_whisper.dual import create
    from shared_whisper.protocol import WhisperPreempted, WhisperResult

    class Worker:
        counter = 1000
        def __init__(self):
            Worker.counter += 1
            self.pid, self.alive, self.requests, self.results = Worker.counter, True, [], queue.Queue()
        def submit(self, request): self.requests.append(request)
        def poll(self, timeout):
            try:
                return self.results.get(timeout=timeout)
            except queue.Empty:
                return None
        def is_alive(self): return self.alive
        def terminate(self): self.alive = False
    class Memory:
        def large_owner_lines(self): return []
        def pressure_high(self): return False
    primary_workers, secondary_workers = [], []
    def start(target):
        worker = Worker()
        target.append(worker)
        return worker
    dual = create(lambda: start(primary_workers), None, lambda: start(secondary_workers), Memory(),
                  receipt(tmp_path), model_id='primary', model_revision='rev', idle_ttl=300)
    dual.primary._grace_seconds = 0
    outcomes = []
    def run(lane):
        try:
            dual.handle_request(ClientKind.ATLAS, audio_path='fake', options={'_lane': lane})
        except Exception as exc:
            outcomes.append(exc)
    threads = [threading.Thread(target=run, args=(lane,)) for lane in ('primary', 'secondary')]
    try:
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 2
        while (not primary_workers or not secondary_workers or not primary_workers[0].requests
               or not secondary_workers[0].requests) and time.monotonic() < deadline:
            time.sleep(.01)
        assert primary_workers and secondary_workers
        result = []
        penny = threading.Thread(target=lambda: result.append(dual.handle_request(
            ClientKind.PENNY, audio_path='fake', options={})))
        penny.start()
        deadline = time.monotonic() + 2
        while len(primary_workers) < 2 and time.monotonic() < deadline:
            time.sleep(.01)
        assert len(primary_workers) == 2
        request_id = primary_workers[-1].requests[0]['request_id']
        primary_workers[-1].results.put(WhisperResult('hi', [{'start': 0, 'end': 1, 'text': 'hi'}],
                                                     'primary', 'rev', request_id))
        penny.join(2)
        for thread in threads:
            thread.join(2)
        assert result and len(outcomes) == 2 and all(isinstance(exc, WhisperPreempted) for exc in outcomes)
    finally:
        dual.close()
