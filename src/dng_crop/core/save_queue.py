from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .cropper import crop_dng
from .models import CropMode, CropRect, CropResult, DngSaveOptions


@dataclass
class SaveJob:
    """Represents a single queued/running/finished lossless DNG crop save task."""

    job_id: int
    input_path: Path
    output_dir: Path
    crop_rect: CropRect
    mode: CropMode
    save_options: DngSaveOptions
    status: str = "queued"  # "queued" | "running" | "done" | "failed"
    result: CropResult | None = None
    error: str | None = None
    suggest_metadata: bool = False
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "filename": self.input_path.name,
            "input_path": str(self.input_path),
            "output_dir": str(self.output_dir),
            "mode": self.mode.value,
            "status": self.status,
            "result": self.result.to_dict() if self.result is not None else None,
            "error": self.error,
            "suggest_metadata": self.suggest_metadata,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
        }


class AsyncSaveQueue:
    """Thread-safe background FIFO queue for non-blocking DNG crop saving."""

    def __init__(
        self,
        on_job_update: Callable[[SaveJob], None] | None = None,
        max_history: int = 40,
    ) -> None:
        self._on_job_update = on_job_update
        self._max_history = max(5, max_history)

        self._lock = threading.Lock()
        self._task_queue: queue.Queue[SaveJob | None] = queue.Queue()
        self._next_id: int = 1
        self._active_job: SaveJob | None = None
        self._queued_jobs: list[SaveJob] = []
        self._completed_jobs: list[SaveJob] = []
        self._total_completed: int = 0
        self._total_failed: int = 0
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._stopped: bool = False

        self._worker = threading.Thread(
            target=self._run_loop,
            name="dng-crop-save-worker",
            daemon=True,
        )
        self._worker.start()

    def enqueue(
        self,
        input_path: Path,
        crop_rect: CropRect,
        output_dir: Path,
        mode: CropMode,
        save_options: DngSaveOptions | None = None,
    ) -> SaveJob:
        """Enqueue a lossless DNG crop save immediately without blocking."""
        opts = save_options if save_options is not None else DngSaveOptions()
        with self._lock:
            if self._stopped:
                raise RuntimeError("Save queue has been shut down.")
            job = SaveJob(
                job_id=self._next_id,
                input_path=Path(input_path).resolve(),
                output_dir=Path(output_dir).resolve(),
                crop_rect=crop_rect,
                mode=mode,
                save_options=opts,
            )
            self._next_id += 1
            self._queued_jobs.append(job)
            self._idle_event.clear()

        self._task_queue.put(job)
        self._notify(job)
        return job

    def pending_count(self) -> int:
        """Return total number of currently running + queued save jobs."""
        with self._lock:
            return len(self._queued_jobs) + (1 if self._active_job is not None else 0)

    def pending_count_for_file(self, input_path: Path) -> int:
        """Return number of pending/running jobs targeting the given input file."""
        target = Path(input_path).resolve()
        with self._lock:
            cnt = sum(1 for j in self._queued_jobs if j.input_path == target)
            if self._active_job is not None and self._active_job.input_path == target:
                cnt += 1
            return cnt

    def is_busy(self) -> bool:
        return self.pending_count() > 0

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Block until all queued and active jobs finish (useful for tests/shutdown)."""
        return self._idle_event.wait(timeout=timeout)

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of queue state."""
        with self._lock:
            active = self._active_job.to_dict() if self._active_job is not None else None
            queued = [j.to_dict() for j in self._queued_jobs]
            recent = [j.to_dict() for j in self._completed_jobs]
            pending = len(self._queued_jobs) + (1 if self._active_job is not None else 0)
            return {
                "pending_count": pending,
                "is_busy": pending > 0,
                "active_job": active,
                "queued_jobs": queued,
                "recent_jobs": recent,
                "total_completed": self._total_completed,
                "total_failed": self._total_failed,
            }

    def shutdown(self, wait: bool = False, timeout: float = 5.0) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        self._task_queue.put(None)
        if wait:
            self._worker.join(timeout=timeout)

    def _notify(self, job: SaveJob) -> None:
        if self._on_job_update is not None:
            try:
                self._on_job_update(job)
            except Exception:
                pass

    def _run_loop(self) -> None:
        while True:
            job = self._task_queue.get()
            if job is None:
                self._task_queue.task_done()
                return

            with self._lock:
                if job in self._queued_jobs:
                    self._queued_jobs.remove(job)
                job.status = "running"
                self._active_job = job

            self._notify(job)

            try:
                result = crop_dng(
                    input_path=job.input_path,
                    crop_rect=job.crop_rect,
                    output_dir=job.output_dir,
                    mode=job.mode,
                    save_options=job.save_options,
                )
                with self._lock:
                    job.result = result
                    job.status = "done"
                    job.finished_at = time.time()
                    self._total_completed += 1
            except RuntimeError as exc:
                with self._lock:
                    job.error = str(exc)
                    job.suggest_metadata = True
                    job.status = "failed"
                    job.finished_at = time.time()
                    self._total_failed += 1
            except Exception as exc:
                with self._lock:
                    job.error = str(exc)
                    job.status = "failed"
                    job.finished_at = time.time()
                    self._total_failed += 1
            finally:
                with self._lock:
                    self._active_job = None
                    self._completed_jobs.append(job)
                    if len(self._completed_jobs) > self._max_history:
                        self._completed_jobs = self._completed_jobs[-self._max_history :]
                self._notify(job)
                with self._lock:
                    if not self._queued_jobs and self._active_job is None:
                        self._idle_event.set()
                self._task_queue.task_done()
