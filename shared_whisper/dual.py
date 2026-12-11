"""Optional two-lane coordinator, gated by a measured C1 memory receipt."""
from __future__ import annotations

import importlib
import json
import math
from pathlib import Path
import threading

from .protocol import ClientKind, WhisperBusy, WhisperProtocolError, WhisperUnavailable
from .supervisor import SharedWhisperSupervisor
from .worker import OWNER_ABSENT, OWNER_PRESENT, OWNER_UNKNOWN

MAX_PEAK_BYTES = 10 * 1024 ** 3
MIN_FREE_PERCENT = 20


def benchmark(path, primary_model):
    """Require evidence from a real combined-load run before enabling lanes."""
    data = json.loads(Path(path).read_text())
    peak, free = data['peak_bytes'], data['minimum_free_percent']
    if (data.get('kind') != 'c1_concurrent_peak' or data.get('verified') is not True
            or data.get('primary_model') != primary_model
            or not isinstance(data.get('secondary_model'), str)
            or not data['secondary_model'] or data['secondary_model'] in {primary_model, 'auto'}
            or not isinstance(data.get('secondary_revision'), str) or not data['secondary_revision']
            or isinstance(peak, bool) or not isinstance(peak, (int, float)) or not math.isfinite(peak)
            or not 0 < peak < MAX_PEAK_BYTES
            or isinstance(free, bool) or not isinstance(free, (int, float)) or not math.isfinite(free)
            or not MIN_FREE_PERCENT <= free <= 100):
        raise ValueError('dual_lane_memory_evidence_invalid')
    return data


class Registry:
    def __init__(self):
        self._lock = threading.Lock()
        self._workers = {}

    def wrap_factory(self, factory):
        def start():
            worker = factory()
            with self._lock:
                self._workers[worker.pid] = worker
            return OwnedWorker(worker, self)
        return start

    def forget(self, worker):
        with self._lock:
            self._workers.pop(worker.pid, None)

    def pids(self):
        with self._lock:
            return {pid for pid, worker in self._workers.items() if worker.is_alive()}


class OwnedWorker:
    def __init__(self, worker, registry):
        self.worker, self.registry = worker, registry

    @property
    def pid(self):
        return self.worker.pid

    def __getattr__(self, name):
        return getattr(self.worker, name)

    def terminate(self):
        # A child that survives termination must be seen as an outside owner.
        self.registry.forget(self.worker)
        self.worker.terminate()


class SharedGuard:
    def __init__(self, guard, registry):
        self.guard, self.registry = guard, registry

    def large_owner_state(self):
        try:
            lines = self.guard.large_owner_lines()
            owned = self.registry.pids()
            for line in lines:
                fields = line.split(maxsplit=1)
                if len(fields) != 2 or not fields[0].isdigit():
                    return OWNER_UNKNOWN
                if int(fields[0]) not in owned:
                    return OWNER_PRESENT
            return OWNER_ABSENT
        except Exception:
            return OWNER_UNKNOWN

    def has_existing_large_owner(self):
        return self.large_owner_state() != OWNER_ABSENT

    def pressure_high(self):
        return self.guard.pressure_high()


class DualLaneSupervisor:
    """Reserve each lane serially; an incoming Penny request preempts both."""
    supports_lanes = True

    def __init__(self, primary, secondary, guard, primary_model, secondary_model):
        self.primary, self.secondary, self.guard = primary, secondary, guard
        self.lane_models = {'primary': primary_model, 'secondary': secondary_model}
        self._admission = threading.Lock()
        self._penny_pending = 0
        self._stop = threading.Event()
        self._watcher = threading.Thread(target=self._watch_pressure, daemon=True)
        self._watcher.start()

    def _watch_pressure(self):
        while not self._stop.wait(1.0):
            if self.guard.pressure_high():
                self.secondary.preempt_non_penny()
                self.primary.preempt_non_penny()

    def close(self):
        self._stop.set()
        self._watcher.join(timeout=2)

    def handle_request(self, client, *, audio_path, options):
        client = ClientKind(client)
        options = dict(options)
        lane = options.pop('_lane', 'primary')
        if lane not in self.lane_models:
            raise WhisperUnavailable('invalid_lane')
        if client is ClientKind.PENNY:
            with self._admission:
                self._penny_pending += 1
                self.secondary.preempt_non_penny()
            try:
                return self.primary.handle_request(client, audio_path=audio_path, options=options)
            finally:
                with self._admission:
                    self._penny_pending -= 1
        selected = self.primary if lane == 'primary' else self.secondary
        with self._admission:
            if self._penny_pending:
                raise WhisperBusy('penny_has_priority')
            if self.guard.pressure_high():
                raise WhisperUnavailable('memory_pressure')
            job = selected._start_job(client, audio_path=audio_path, options=options)
        result = selected._wait_for_job(job)
        if lane == 'secondary' and result.model_id != self.lane_models['secondary']:
            raise WhisperProtocolError('secondary_model_mismatch')
        return result

    def expire_idle(self):
        first = self.primary.expire_idle()
        second = self.secondary.expire_idle()
        return first or second

    def status(self):
        primary, secondary = self.primary.status(), self.secondary.status()
        active = primary.get('active_client') or secondary.get('active_client')
        return {**primary, 'active_client': active, 'max_concurrent': 2,
                'worker_count': primary.get('worker_count', 0) + secondary.get('worker_count', 0),
                'lanes': {'primary': primary, 'secondary': secondary},
                'healthy': primary.get('healthy', True),
                'dual_enabled': True}


class SingleLaneFallback:
    """Keep Penny available when the optional lane cannot be configured."""
    supports_lanes = False

    def __init__(self, primary, reason):
        self.primary, self.reason = primary, reason

    def __getattr__(self, name):
        return getattr(self.primary, name)

    def status(self):
        return {**self.primary.status(), 'dual_enabled': False, 'dual_reason': self.reason}


def create(primary_factory, fallback_factory, secondary_factory, guard, receipt, *,
           model_id, model_revision, idle_ttl, job_deadline=900, start_timeout=180):
    data = benchmark(receipt, model_id)
    registry, start_lock = Registry(), threading.Lock()
    shared_guard = SharedGuard(guard, registry)
    common = {'memory_guard': shared_guard, 'grace_seconds': 30.0,
              'idle_ttl_seconds': idle_ttl, 'start_lock': start_lock,
              'job_deadline_seconds': job_deadline, 'worker_start_timeout_seconds': start_timeout}
    primary = SharedWhisperSupervisor(worker_factory=registry.wrap_factory(primary_factory),
        fallback_worker_factory=registry.wrap_factory(fallback_factory) if fallback_factory else None,
        model_id=model_id, model_revision=model_revision, **common)
    secondary = SharedWhisperSupervisor(worker_factory=registry.wrap_factory(secondary_factory),
        model_id=data['secondary_model'], model_revision=data['secondary_revision'], **common)
    return DualLaneSupervisor(primary, secondary, shared_guard, model_id, data['secondary_model'])


def factory(spec):
    module, separator, name = spec.partition(':')
    if not separator:
        raise ValueError('dual_lane_factory_required')
    return getattr(importlib.import_module(module), name)
